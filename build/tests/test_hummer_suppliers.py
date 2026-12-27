# SPDX-License-Identifier: GPL-2.0-only
"""Exercise Hummer's early USB dependencies without host USB access."""
import unittest

from test_charging import BASE, PRELUDE, check, functions

HUMMER = BASE / "build/ramtest/hummer"
SDAM = (BASE / "qcom-soc/drivers/nvmem/qcom-spmi-sdam.c").read_text()


class HummerSuppliers(unittest.TestCase):
    def test_fixed_sdam_bank(self):
        code = PRELUDE + r"""
#include <string.h>
typedef uint32_t u32;
struct device_node {
    struct device_node *parent;
    const char *name;
    u32 reg[2], bits[2];
    int count, refs, disabled;
};
struct sdam_chip {
    unsigned base, size;
    struct { int add_legacy_fixed_of_cells, ncells; void *cells; } sdam_config;
    struct { const char *name; struct device_node *np; unsigned offset,bytes; } ocp;
};
#define SDAM_MEM_START 0x40
#define SDAM_PBS_TRIG_SET 0xe5
#define SDAM_PBS_TRIG_CLR 0xe6
static int CONFIG_OF_DYNAMIC;
static const char *board_model;
static struct device_node dummy,ocp;
#define of_node_name_eq(np,n) (!strcmp((np)->name,n))
#define of_property_read_string(np,key,p) (*(p)=board_model,0)
#define of_get_child_count(np) ((np)->count)
#define of_device_is_available(np) (!(np)->disabled)
#define of_property_present(np,k) ((np)->bits[1]!=0)
#define of_property_count_u32_elems(np,key) ((np)->count)
#define of_property_read_u32_array(np,k,out,n) (memcpy(out,!strcmp(k,"reg")?(np)->reg:(np)->bits,(n)*4),0)
static struct device_node *of_get_child_by_name(struct device_node *np, const char *name) {
    struct device_node *p=!strcmp(name,"ocp-log")?&ocp:&dummy;
    if (!of_node_name_eq(p,name)) return NULL;
    p->refs++;
    return p;
}
static void of_node_put(struct device_node *p) { if(p) assert(p->refs-- > 0); }
""" + functions(SDAM, "sdam_is_valid", "sdam_hummer_legacy_cells") + r"""
int main(void) {
    for(int i=0;i<15;i++) {
        struct sdam_chip c={.base=0x7000,.size=0x40,.sdam_config={.add_legacy_fixed_of_cells=1}};
        struct device_node parent={.name="qcom,pmk8550"}, np={.parent=&parent,.count=2};
        board_model="Qualcomm Technologies, Inc. Sun MTP,hummer";
        dummy=(struct device_node){.name="sm1510_present",.reg={0x5d,1},.bits={5,5},.count=2};
        ocp=(struct device_node){.name="ocp-log",.reg={0x76,6},.count=2};
        CONFIG_OF_DYNAMIC=0;
        switch(i) {
        case 1: dummy.name="other"; break;
        case 2: dummy.bits[1]=1; break;
        case 3: dummy.reg[0]++; break;
        case 4: np.count=1; break;
        case 5: np.count=3; break;
        case 6: board_model="other"; break;
        case 7: c.base=0x7100; break;
        case 8: ocp.reg[1]++; break;
        case 9: ocp.bits[1]=1; break;
        case 10: ocp.disabled=1; break;
        case 11: CONFIG_OF_DYNAMIC=1; break;
        case 12: c.size=0x20; break;
        case 13: ocp.count=1; break;
        case 14: parent.name="other"; break;
        }
        sdam_hummer_legacy_cells(&c,&np);
        assert(!ocp.refs && !dummy.refs);
        if (i) assert(c.sdam_config.add_legacy_fixed_of_cells && !c.sdam_config.cells);
        else {
            assert(!c.sdam_config.add_legacy_fixed_of_cells && c.sdam_config.ncells==1);
            assert(c.sdam_config.cells==&c.ocp && c.ocp.np==&ocp && c.ocp.offset==0x76 && c.ocp.bytes==6);
        }
    }
    puts("SDAM matches=1 fallbacks=14");
}
"""
        self.assertIn("fallbacks=14", check(code, "-Wno-unused-parameter"))

    def test_wcd_adapter_and_links(self):
        source = (HUMMER / "smoke_init.c").read_text()
        code = PRELUDE + r"""
#include <dirent.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <stdlib.h>
#include <unistd.h>
#define DEVICES "./"
static int kmsg = 1;
""" + functions(source, "read_text", "wcd_state", "log_suppliers") + r"""
int main(void) {
    char temp[]="/tmp/hummer-test-XXXXXX";
    assert(mkdtemp(temp) && !chdir(temp));
    assert(!strcmp(wcd_state(), "WCD missing"));
    assert(!mkdir("a8c000.i2c",0700) && !chdir("a8c000.i2c"));
    const char *paths[]={"i2c-9","i2c-9/19-000e","i2c-9/19-000e/driver",
        "i2c-x","i2c-x/x-000e","i2c-x/x-000e/driver",
        "supplier:platform:crm","supplier:platform:camcc",
        "i2c-14","i2c-14/14-000e","i2c-14/14-000e/driver"};
    for(unsigned i=0;i<ARRAY_SIZE(paths);i++) {
        assert(!mkdir(paths[i],0700) && !chdir(".."));
        const char *expected = i==ARRAY_SIZE(paths)-1 ? "WCD bound" :
            i==ARRAY_SIZE(paths)-2 ? "WCD unbound" : "WCD missing";
        assert(!strcmp(wcd_state(), expected));
        assert(!chdir("a8c000.i2c"));
    }
    assert(!mkdir("i2c-9/9-000e",0700) && !chdir(".."));
    assert(!strcmp(wcd_state(), "WCD bound"));
    assert(!chdir("a8c000.i2c") && !rmdir("i2c-9/9-000e"));
    for(int i=6;i<=7;i++) {
        assert(!chdir(paths[i]));
        FILE *f=fopen("status","w");
        assert(f && fputs(i==6?"dormant\n":"active\n",f)>=0 && !fclose(f));
        assert(!chdir(".."));
    }
    assert(!chdir(".."));
    log_suppliers("a8c000.i2c");
    assert(!chdir("a8c000.i2c"));
    for(int i=ARRAY_SIZE(paths)-1;i>=0;i--) {
        if (i==6 || i==7) assert(!chdir(paths[i]) && !unlink("status") && !chdir(".."));
        assert(!rmdir(paths[i]));
    }
    assert(!chdir("..") && !rmdir("a8c000.i2c") && !chdir("/") && !rmdir(temp));
}
"""
        self.assertEqual(check(code), "<5>HUMMER-SMOKE a8c000.i2c supplier:platform:crm dormant")

    def test_early_clocks(self):
        modules = (HUMMER / "smoke.list").read_text().splitlines()
        for clock in ("camcc-sun.ko", "dispcc-sun.ko"):
            self.assertLess(modules.index(clock), modules.index("qnoc-sun.ko"))
