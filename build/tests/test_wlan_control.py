# SPDX-License-Identifier: GPL-2.0-only
"""Match the Peach v2 control path to the AOSP driver-state writes."""
import os
from pathlib import Path
import re
import unittest

from test_trikey import check, functions

ROOT = Path(__file__).resolve().parents[2]
WLAN = ROOT / "qcom/opensource/wlan/qcacld-3.0"
HDD = WLAN / "core/hdd"
DRIVER = (HDD / "src/wlan_hdd_main.c").read_text()

STUBS = r"""
#include <assert.h>
#include <stdbool.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <sys/types.h>
#define __user
#define ARRAY_SIZE(a) (sizeof(a)/sizeof((a)[0]))
#define min(a,b) ((a)<(b)?(a):(b))
#define qdf_str_ncmp strncmp
#define pr_err(...) ((void)0)
#define pr_info(...) ((void)0)
#define hdd_info(...) ((void)0)
#define hdd_nofl_debug(...) ((void)0)
#define hdd_err_rl(...) ((void)0)
#define hdd_err(...) ((void)0)
#define hdd_enter() ((void)0)
#define hdd_exit() ((void)0)
struct file;
struct hdd_context { bool is_wlan_disabled; };
static struct hdd_context ctx;
static size_t sent,received;
static int on,off,stops,waits,disable,unload;
static bool ready=true, recovering, timed_out;
static int copy_from_user(char *dst,const char *src,size_t n) {
    received=n;
    if (n>sent) return 1;
    memcpy(dst,src,n);
    return 0;
}
#define hdd_inform_wifi_off() off++
#define hdd_inform_wifi_on() on++
#define hdd_wlan_soft_driver_load() true
#define hdd_wlan_soft_driver_unload() unload++
#define hdd_get_wlan_driver_status() false
#define cds_is_driver_loaded() (ready)
#define cds_is_driver_recovering() (recovering)
#define cds_get_context(x) (&ctx)
#define wait_for_completion_timeout(c,t) (waits++, !timed_out)
#define hdd_psoc_idle_timer_stop(ctx) stops++
#define hdd_disable_wifi(ctx) (disable++,0)
"""

CASES = r"""
static ssize_t send_state(const char *s,size_t n) {
    sent=n;
    received=0;
    ssize_t rc=wlan_hdd_state_ctrl_param_write(NULL,s,n,NULL);
    assert(received<=sent);
    return rc;
}
int main(void) {
    static const char a[15]="ON", b[15]="OFF";
    for (int i=0;i<128;i++) {
        assert(send_state(a,3)==3 && received==3);
        assert(send_state(b,4)==4 && received==4);
        assert(on==i+1 && off==i+1 && stops==on && !waits);
    }
    assert(send_state(a,2)==2 && send_state(b,3)==3);
    assert(send_state(a,15)==15 && send_state(b,15)==15);
    assert(send_state("ON\n",3)==3 && send_state("OFF\n",4)==4);
    assert(on==131 && off==131 && stops==on);
    ready=false; timed_out=true;
    assert(send_state(a,3)==-EINVAL && on==131 && waits==1);
    assert(send_state(b,4)==4 && off==132 && waits==1);
    timed_out=false;
    assert(send_state("WAIT_FOR_READY",15)==15 && waits==2 && stops==131);
    ready=true; recovering=true;
    assert(send_state(a,3)==3 && waits==3 && on==132);
    recovering=false;
    ctx.is_wlan_disabled=true;
    assert(send_state("ENABLE",7)==7 && !ctx.is_wlan_disabled);
    assert(send_state("DISABLE",8)==8 && disable==1);
    assert(send_state("FORCE_DISABLE",14)==14 && unload==1);
    assert(send_state("ON",1)==-EINVAL && on==132);
    assert(send_state("OFF",2)==-EINVAL && off==132);
    puts("128 AOSP ON/OFF pairs, fixed-size and newline writes, load, recovery and vendor states OK");
    return 0;
}
"""


def callbacks(source):
    header = (HDD / "inc/wlan_hdd_main.h").read_text()
    i = header.index("enum wlan_state_ctrl_str_id {")
    ids = header[i:header.index("\n};", i) + 3]
    return STUBS + ids + "\n" + functions(
        source, "hdd_validate_wlan_string", "wlan_hdd_state_ctrl_param_write")


class WlanControl(unittest.TestCase):
    def test_android_state(self):
        check(callbacks(DRIVER) + CASES)

    def test_build_name(self):
        config = (WLAN / "configs/sun_gki_peach-v2_defconfig").read_text()
        name, = re.findall(r'^CONFIG_WLAN_CTRL_NAME="(\w+)"$', config, re.M)
        script = (ROOT / "build/build_modules.sh").read_text()
        stage = script.split("run_kbuild 23 ", 1)[1].split("run_kbuild 24 ", 1)[0]
        self.assertIn("WLAN_PROFILE=sun_gki_peach-v2", stage)
        self.assertIn("WLAN_CTRL_NAME=" + name, stage.split())
        self.assertEqual(name, "wlan")

    @unittest.skipUnless(os.environ.get("TEST_DIST"), "requires kernel dist")
    def test_driver(self):
        path = Path(os.environ["TEST_DIST"]) / "vendor_dlkm/lib/modules"
        driver = "qca_cld3_peach_v2.ko"
        order = (path / "modules.load").read_text().splitlines()
        self.assertLess(order.index("cnss2.ko"), order.index(driver))
        elf = (path / driver).read_bytes()
        for token in (b"qcwlanstate\0", b"wlan_hdd_state_fops", b"wlan_hdd_state_ctrl_param_write"):
            self.assertTrue(token in elf, token.decode())


if __name__ == "__main__":
    unittest.main()
