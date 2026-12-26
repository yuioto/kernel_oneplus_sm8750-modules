# SPDX-License-Identifier: GPL-2.0-only
"""Host regression tests for the Hummer power-supply reporting path."""
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_lpm import functions

BASE = Path(__file__).resolve().parents[2]
CHARGER = Path(os.environ.get("HUMMER_CHARGER_SRC", BASE / "oplus/kernel/charger/v2"))
GKI = (CHARGER / "oplus_chg_gki.c").read_text()
GAUGE = (CHARGER / "gauge_ic/oplus_hal_bq27541.c").read_text()


def declaration(source, text):
    pos = source.index(text + " {")
    return source[pos:source.index("\n};", pos) + 3]


def check(code, *flags):
    with tempfile.TemporaryDirectory() as path:
        exe = Path(path) / "test"
        subprocess.run([os.environ.get("HOSTCC", "cc"), "-std=gnu11", "-Wall", "-Wextra", "-Werror",
                        "-O1", "-g", "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                        "-fno-sanitize-recover=all", "-no-pie", *flags, "-x", "c", "-", "-o", exe],
                       text=True, input=code, check=True)
        result = subprocess.run([exe], stdout=subprocess.PIPE, text=True, check=True, timeout=20)
        print(result.stdout.strip())
        return result.stdout.strip()


PRELUDE = r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdbool.h>
#include <limits.h>
#include <stdio.h>
#include <string.h>
#define ARRAY_SIZE(x) (sizeof(x) / sizeof((x)[0]))
#define IS_ENABLED(v) (v)
#define chg_err(...) ((void)0)
#define chg_info(...) ((void)0)
#define dev_err(...) ((void)0)
"""


def gauge_source():
    constants = "\n".join(re.findall(r"^#define (?:CURR_MIN|CURR_MAX|RETRY_CNT)\b.*", GAUGE, re.MULTILINE))
    return PRELUDE + constants + r"""
struct chip_bq27541 { int locked, current_pre; bool suspended; };
static int raw, reads, fail;
static int __bq27541_get_average_current(struct chip_bq27541 *chip, int *out) {
    if (++reads == fail) {
        if (fail == 2) chip->suspended = true;
        return -EIO;
    }
    *out = raw;
    return 0;
}
#define atomic_read(ptr) (*(ptr))
#define is_return_pre_value(chip) ((chip)->suspended)
#define usleep_range(...) ((void)0)
""" + functions(GAUGE, "normal_range_judge", "bq27541_get_average_current") + r"""
int main(void) {
    unsigned bad = 0;
    for (int sample = INT16_MIN; sample <= INT16_MAX; ++sample) {
        struct chip_bq27541 chip = {};
        raw = (uint16_t)sample;
        reads = fail = 0;
        assert(bq27541_get_average_current(&chip) == -sample);
        assert(chip.current_pre == sample);
        chip.locked = 1;
        assert(bq27541_get_average_current(&chip) == -sample);
        chip.locked = 0;
        for (fail = 1; fail <= 2; ++fail) {
            reads = 0;
            raw = 32767;
            bad += bq27541_get_average_current(&chip) != -sample;
            assert(reads == fail && chip.current_pre == sample);
        }
        assert(chip.suspended && bq27541_get_average_current(&chip) == -sample);
    }
    printf("gauge 65536 samples, 131072 read errors, sign failures=%u\n", bad);
}
"""


def ack_file(suffix):
    roots = [BASE.parent / BASE.name.removesuffix("-modules"), BASE.parent / "kernel_oneplus_sm8750"]
    if "KSRC" in os.environ:
        roots = [Path(os.environ["KSRC"])]
    for root in roots:
        if (root / suffix).is_file():
            return root / suffix
    raise unittest.SkipTest(f"set KSRC to an ACK tree containing {suffix}")


def usb_source():
    header = ack_file("include/linux/power_supply.h")
    enums = header.read_text()
    types = declaration(enums, "enum power_supply_type") + "\n" + declaration(enums, "enum power_supply_usb_type")
    ids = declaration((CHARGER / "include/oplus_chg.h").read_text(), "enum oplus_chg_usb_type")
    start = GKI.index("struct oplus_supply_type {")
    tables = GKI[start:GKI.index("static int usb_psy_get_prop", start)]
    start = GKI.index("case POWER_SUPPLY_PROP_USB_TYPE:", start)
    case = GKI[start:GKI.index("case POWER_SUPPLY_PROP_TEMP:", start)]
    return PRELUDE + types + "\n" + ids + "\n" + tables + r"""
struct state {
    int wired_type, last_wired_type;
    bool keep_topic, retention_state;
    struct { int wired_type; } keep;
};
static int reported(struct state *chip) {
    struct { int intval; } value, *pval = &value, data = {};
    int wired_type;
    enum { POWER_SUPPLY_PROP_USB_TYPE };
    #define oplus_mms_get_item_data(...) ((void)0)
    switch (POWER_SUPPLY_PROP_USB_TYPE) {
""" + case + r"""
    }
    return pval->intval;
}
int main(void) {
    const int expected[] = {
        POWER_SUPPLY_USB_TYPE_UNKNOWN, POWER_SUPPLY_USB_TYPE_SDP, POWER_SUPPLY_USB_TYPE_DCP,
        POWER_SUPPLY_USB_TYPE_CDP, POWER_SUPPLY_USB_TYPE_ACA, POWER_SUPPLY_USB_TYPE_C,
        POWER_SUPPLY_USB_TYPE_PD, POWER_SUPPLY_USB_TYPE_PD_DRP, POWER_SUPPLY_USB_TYPE_PD_PPS,
        POWER_SUPPLY_USB_TYPE_SDP, POWER_SUPPLY_USB_TYPE_APPLE_BRICK_ID, POWER_SUPPLY_USB_TYPE_DCP,
        POWER_SUPPLY_USB_TYPE_DCP, POWER_SUPPLY_USB_TYPE_DCP, POWER_SUPPLY_USB_TYPE_DCP,
        POWER_SUPPLY_USB_TYPE_DCP,
    };
    _Static_assert(ARRAY_SIZE(expected) == OPLUS_CHG_USB_TYPE_MAX, "review Oplus USB types");
    unsigned total = 0, bad = 0;
    struct state state;
    for (int a = 0; a < OPLUS_CHG_USB_TYPE_MAX; ++a)
    for (int b = 0; b < OPLUS_CHG_USB_TYPE_MAX; ++b)
    for (int c = 0; c < OPLUS_CHG_USB_TYPE_MAX; ++c)
    for (int bits = 0; bits < 4; ++bits) {
        state = (struct state){a, c, bits & 1, bits & 2, {b}};
        int type = (bits & 2) ? c : (CONFIG_OPLUS_CHG_STATE_KEEP && (bits & 1)) ? b : a;
        bad += reported(&state) != expected[type];
        ++total;
    }
    int unknown[] = {-1, INT_MIN, OPLUS_CHG_USB_TYPE_MAX, INT_MAX};
    for (size_t n = 0; n < ARRAY_SIZE(unknown); ++n) {
        assert(oplus_gki_supply_type(unknown[n]).supply == POWER_SUPPLY_TYPE_UNKNOWN);
        assert(oplus_gki_supply_type(unknown[n]).usb == POWER_SUPPLY_USB_TYPE_UNKNOWN);
    }
    assert(oplus_gki_supply_type(OPLUS_CHG_USB_TYPE_UFCS).supply == POWER_SUPPLY_TYPE_USB_DCP);
    printf("keep=%d USB reports=%u wrong=%u\n", CONFIG_OPLUS_CHG_STATE_KEEP, total, bad);
}
"""


class PowerSupplyTest(unittest.TestCase):
    def test_gauge(self):
        self.assertTrue(check(gauge_source()).endswith("sign failures=0"))

    def test_usb_types(self):
        for keep in (0, 1):
            report = check(usb_source(), f"-DCONFIG_OPLUS_CHG_STATE_KEEP={keep}")
            self.assertTrue(report.endswith("USB reports=16384 wrong=0"))
