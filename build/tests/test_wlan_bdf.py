# SPDX-License-Identifier: GPL-2.0-only
"""Replay the Hummer RF selection and the CNSS PCI firmware path."""
import os
from pathlib import Path
import re
import unittest

from test_trikey import check, functions

ROOT = Path(__file__).resolve().parents[2]
CNSS = ROOT / "qcom/opensource/wlan/platform/cnss2"
FEATURE = "CONFIG_CNSS2_HUMMER_RFID_BDF"
STUBS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint32_t u32;
enum { CNSS_BDF_ELF, CNSS_BDF_BIN, CNSS_BDF_REGDB, CNSS_BDF_HDS };
enum {
    QCN7605_DEVICE_ID, QCA6390_DEVICE_ID, QCA6490_DEVICE_ID, KIWI_DEVICE_ID,
    MANGO_DEVICE_ID, PEACH_DEVICE_ID, COLOGNE_DEVICE_ID, FIG_DEVICE_ID
};
enum { CNSS_BUS_PCI };
#define scnprintf snprintf
#define cnss_pr_dbg(...) ((void)0)
#define cnss_pr_err(...) ((void)0)
struct device_node {
    const char *name, *project_type, *bdf_name;
    bool disabled;
    int refs;
    struct device_node *children[4];
};
struct platform_device {struct {struct device_node *of_node;} dev;};
struct cnss_plat_data {
    int device_id;
    struct platform_device *plat_dev;
    struct {u32 board_id;} board_info;
    struct {u32 chip_id;} chip_info;
    char bdfname_dt[MAX_FIRMWARE_NAME_LEN];
    bool use_fw_path_with_prefix;
    int bus_type;
    struct cnss_pci_data *bus_priv;
};
struct cnss_pci_data {
    int device_id;
    struct cnss_plat_data *plat_priv;
};
static int project, rf;
#ifdef CONFIG_CNSS2_HUMMER_RFID_BDF
static int get_Modem_Version(void) {return rf;}
static int is_project(int key) {return project == key;}
static struct device_node *of_get_available_child_by_name(const struct device_node *parent, const char *key)
{
    if (!parent) return NULL;
    for (unsigned i = 0; i < 4 && parent->children[i]; ++i) {
        struct device_node *p = parent->children[i];
        if (!p->disabled && strcmp(p->name, key) == 0) {
            p->refs++;
            return p;
        }
    }
    return NULL;
}
static void put_node(struct device_node **n)
{
    if (*n) assert(--(*n)->refs == 0);
}
#define __free(kind) __attribute__((cleanup(put_node)))
static int of_property_match_string(struct device_node *p, const char *key, const char *s)
{
    assert(p && p->refs && strcmp(key, "project_type") == 0);
    return p->project_type && !strcmp(p->project_type, s) ? 0 : -EINVAL;
}
static int of_property_read_string(struct device_node *p, const char *key, const char **out)
{
    assert(p && p->refs && strcmp(key, "bdf_name") == 0);
    if (!p->bdf_name) return -EINVAL;
    *out = p->bdf_name;
    return 0;
}
static int strscpy(char *out, const char *in, size_t size)
{
    assert(strlen(in) < size);
    strcpy(out, in);
    return strlen(in);
}
#endif

static bool of_property_read_bool(struct device_node *np, const char *key)
{
    return np && !strcmp(key, "qcom,same-dt-multi-dev");
}
"""
CASES = r"""
static struct device_node six = {.name="rfid_6", .bdf_name="bdwlan1.elf"};
static struct device_node twelve = {.name="rfid_12", .bdf_name="bdwlan1.elf"};
static struct device_node bdf = {.name="oplus_bdf", .project_type="rfid", .bdf_name="bdwlan.elf", .children={&six, &twelve}};
static struct device_node wlan = {.name="wlan", .children={&bdf}};
static struct platform_device pdev = {.dev.of_node=&wlan};
static struct cnss_plat_data priv = {.device_id=PEACH_DEVICE_ID, .plat_dev=&pdev, .board_info.board_id=0xff};
static int cases;
static void check(int type, const char *off, const char *on)
{
    char result[MAX_FIRMWARE_NAME_LEN] = {0};
#ifdef CONFIG_CNSS2_HUMMER_RFID_BDF
    const char *expect = on;
    (void)off;
#else
    const char *expect = off;
    (void)on;
#endif
    assert(cnss_get_bdf_file_name(&priv, type, result, sizeof(result)) == 0);
    if (strcmp(result, expect)) fprintf(stderr, "case %d expected %s, got %s\n", cases+1, expect, result);
    assert(strcmp(result, expect) == 0);
    assert(!six.refs && !twelve.refs && !bdf.refs && !wlan.refs);
    cases++;
}

int main(void)
{
    const char *def = "peach/bdwlan.elf", *alt = "peach/bdwlan1.elf", *gf = "peach/bdwlang.elf";
    struct cnss_pci_data pci = {.device_id=PEACH_DEVICE_ID, .plat_priv=&priv};
    priv.bus_priv = &pci;
    priv.bus_type = CNSS_BUS_PCI;
    priv.use_fw_path_with_prefix = cnss_use_fw_path_with_prefix(&priv);
    assert(priv.use_fw_path_with_prefix);
    project = 24811;
    rf = 6;
    check(CNSS_BDF_ELF, def, alt);
    rf = 12;
    check(CNSS_BDF_ELF, def, alt);
    rf = 8;
    check(CNSS_BDF_ELF, def, def);
    rf = -EINVAL;
    check(CNSS_BDF_ELF, def, def);
    rf = INT32_MAX;
    check(CNSS_BDF_ELF, def, def);
    rf = 6;
    strcpy(priv.bdfname_dt, "fixed.elf");
    check(CNSS_BDF_ELF, "peach/fixed.elf", "peach/fixed.elf");
    priv.bdfname_dt[0] = 0;
    priv.board_info.board_id = 3;
    check(CNSS_BDF_ELF, "peach/bdwlan.e03", "peach/bdwlan.e03");
    priv.board_info.board_id = 0x1234;
    check(CNSS_BDF_ELF, "peach/bdwlan12.e34", "peach/bdwlan12.e34");
    priv.board_info.board_id = 0xff;
    check(CNSS_BDF_BIN, "peach/bdwlan.bin", "peach/bdwlan.bin");
    check(CNSS_BDF_REGDB, "peach/regdb.bin", "peach/regdb.bin");
    check(CNSS_BDF_HDS, "peach/hds.bin", "peach/hds.bin");
    priv.chip_info.chip_id = CHIP_ID_GF_MASK;
    check(CNSS_BDF_ELF, gf, alt);
    project = 0;
    check(CNSS_BDF_ELF, gf, gf);
    project = 24810;
    check(CNSS_BDF_ELF, gf, gf);
    project = 24811;
    priv.device_id = 2;
    check(CNSS_BDF_ELF, gf, gf);
    priv.device_id = PEACH_DEVICE_ID;
    bdf.disabled = true;
    check(CNSS_BDF_ELF, gf, gf);
    bdf.disabled = false;
    bdf.project_type = "operator";
    check(CNSS_BDF_ELF, gf, gf);
    bdf.project_type = "rfid";
    six.disabled = true;
    check(CNSS_BDF_ELF, gf, def);
    six.disabled = false;
    six.bdf_name = "";
    check(CNSS_BDF_ELF, gf, def);
    six.bdf_name = NULL;
    check(CNSS_BDF_ELF, gf, def);
    six.bdf_name = "subpath/file";
    check(CNSS_BDF_ELF, gf, def);
    six.bdf_name = "1234567890123456789012345678901234";
    check(CNSS_BDF_ELF, gf, def);
    six.bdf_name = "123456789012345678901234567890123";
    check(CNSS_BDF_ELF, gf, "peach/123456789012345678901234567890123");
    six.bdf_name = NULL;
    bdf.bdf_name = NULL;
    check(CNSS_BDF_ELF, gf, gf);
    pdev.dev.of_node = NULL;
    check(CNSS_BDF_ELF, gf, gf);
    pdev.dev.of_node = &wlan;
    six.bdf_name = "bdwlan1.elf";
    priv.use_fw_path_with_prefix = false;
    priv.chip_info.chip_id = 0;
    check(CNSS_BDF_ELF, "bdwlan.elf", "bdwlan1.elf");
    printf("%d filename cases passed, all node references released\n", cases);
    return 0;
}
"""


def program():
    qmi = (CNSS / "qmi.c").read_text()
    pci = (CNSS / "pci.c").read_text()
    main = (CNSS / "main.h").read_text()
    defs = re.findall(
        r"^#define (?:[A-Z_]*BDF_FILE_NAME[A-Z_]*|REGDB_FILE_NAME|HDS_FILE_NAME|"
        r"CHIP_ID_GF_MASK|MAX_FIRMWARE_NAME_LEN|[A-Z0-9_]+_PATH_PREFIX)\s+.*$",
        "\n".join((qmi, pci, main)), re.M)
    start = qmi.rindex("#if defined(" + FEATURE, 0, qmi.index("static bool cnss_copy_peach_bdf"))
    end = qmi.index("\n#ifdef CONFIG_CNSS2_BDF_RETRY", start)
    return ("\n".join(defs) + STUBS +
            functions((CNSS / "main.c").read_text(), "cnss_use_fw_path_with_prefix") +
            functions(pci, "__cnss_pci_add_fw_prefix_name", "cnss_pci_add_fw_prefix_name") +
            functions((CNSS / "bus.c").read_text(), "cnss_bus_add_fw_prefix_name") +
            qmi[start:end] + CASES)


class WlanBdfTest(unittest.TestCase):
    def test_hummer(self):
        check(program(), "-D" + FEATURE)

    def test_generic(self):
        check(program())

    def test_build(self):
        script = (ROOT / "build/build_modules.sh").read_text()
        stage = script.split("run_kbuild 22 ", 1)[1].split("run_kbuild 23 ", 1)[0]
        self.assertIn(FEATURE + "=y", stage.split())
        self.assertIn("$MOUT/oplus/Module.symvers", stage)
        self.assertIn("CFLAGS_qmi.o += -D" + FEATURE, (CNSS / "Makefile").read_text())

    @unittest.skipUnless(os.getenv("TEST_DIST"), "requires kernel dist")
    def test_project_provider(self):
        dist = Path(os.environ["TEST_DIST"])
        early = dist / "vendor_boot/lib/modules"
        late = dist / "vendor_dlkm/lib/modules"
        self.assertIn("oplus_project.ko", (early / "modules.load").read_text().splitlines())
        self.assertIn("cnss2.ko", (late / "modules.load").read_text().splitlines())
        obj = (late / "cnss2.ko").read_bytes()
        dependencies, = re.findall(rb"\x00depends=([^\x00]*)\x00", obj)
        self.assertIn(b"oplus_project", dependencies.split(b","))
        for token in (b"get_Modem_Version", b"is_project", b"oplus_bdf", b"rfid_%d"):
            self.assertTrue(token + b"\0" in obj, token.decode())


if __name__ == "__main__":
    unittest.main()
