# SPDX-License-Identifier: GPL-2.0-only
"""Exercise VIDC firmware resource ownership with host-only providers."""
from pathlib import Path
import unittest

from test_trikey import check, functions

ROOT = Path(__file__).resolve().parents[2]
FW = (ROOT / "qcom/opensource/video-driver/driver/vidc/src/firmware.c").read_text()
STUBS = r"""
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <sys/types.h>
#define d_vpr_e(...) ((void)0)
#define ARRAY_SIZE(a) (sizeof(a) / sizeof(*(a)))
#define MAX_FIRMWARE_NAME_SIZE 128
#define MEMREMAP_WC 1
#define scnprintf snprintf
typedef unsigned long phys_addr_t;
struct firmware { int tag; };
struct resource { size_t start, size; };
struct device_node { int tag; };
struct device { struct device_node *of_node; struct device *parent; };
struct platform_device { struct device dev; };
struct platform { struct { int pas_id; } data; };
struct msm_vidc_core { struct platform *platform; };
static struct platform platform;
static struct msm_vidc_core core = {.platform = &platform};
static struct device_node region;
static struct firmware image;
static char mapped;
enum scenario { NO_REGION, NO_RESOURCE, NO_FILE, INVALID_SIZE, TOO_LARGE, NO_MAPPING, LOAD_ERROR, START_ERROR, MAPPED };
static enum scenario test;
static unsigned int node_refs, fw_refs, mappings, awake, loaded, started;

static struct msm_vidc_core *dev_get_drvdata(struct device *dev)
{
    assert(dev);
    return &core;
}
static struct device_node *of_parse_phandle(struct device_node *np, const char *name, int index)
{
    assert(np && !strcmp(name, "memory-region") && index == 0);
    if (test == NO_REGION)
        return NULL;
    ++node_refs;
    return &region;
}
static inline __attribute__((unused)) void of_node_put(struct device_node *np)
{
    assert(np == &region && node_refs == 1);
    --node_refs;
}
static int of_address_to_resource(struct device_node *np, int index, struct resource *res)
{
    assert(np == &region && node_refs == 1 && index == 0);
    *res = (struct resource){0x9c300000, 0x800000};
    return test == NO_RESOURCE ? -ENXIO : 0;
}
static size_t resource_size(struct resource *res)
{
    return res->size;
}
static int request_firmware(const struct firmware **fw, const char *name, struct device *dev)
{
    assert(dev && !strcmp(name, "vpu35_4v.mbn"));
    if (test == NO_FILE)
        return -ENOENT;
    ++fw_refs;
    *fw = &image;
    return 0;
}
static ssize_t qcom_mdt_get_size(const struct firmware *fw)
{
    assert(fw == &image && fw_refs == 1);
    return test == INVALID_SIZE ? -EINVAL : test == TOO_LARGE ? 0x801000 : 0x800000;
}
static void release_firmware(const struct firmware *fw)
{
    assert(fw == &image && fw_refs == 1);
    --fw_refs;
}
static void *memremap(phys_addr_t base, size_t len, int mode)
{
    assert(base == 0x9c300000 && len == 0x800000 && mode == MEMREMAP_WC);
    if (test == NO_MAPPING)
        return NULL;
    ++mappings;
    return &mapped;
}
static void memunmap(void *address)
{
    assert(address == &mapped && mappings == 1);
    --mappings;
}
#define d_vpr_h(...) ((void)0)
static void pm_stay_awake(struct device *parent)
{
    assert(parent && !awake && mappings == 1);
    awake++;
}
static void pm_relax(struct device *parent)
{
    assert(parent && awake == 1);
    awake--;
}
static int qcom_mdt_load(struct device *dev, const struct firmware *fw, const char *name,
                         int pas, void *ptr, phys_addr_t base, size_t size, void *unused)
{
    assert(dev && fw == &image && fw_refs == 1 && !strcmp(name, "vpu35_4v.mbn"));
    assert(pas == 9 && ptr == &mapped && mappings == 1 && awake == 1);
    assert(base == 0x9c300000 && size == 0x800000);
    loaded++;
    return test == LOAD_ERROR ? -EIO : 0;
}
static int qcom_scm_pas_auth_and_reset(int pas)
{
    assert(pas == 9 && !awake && loaded == 1);
    started++;
    return test == START_ERROR ? -ETIMEDOUT : 0;
}
"""
TEST = r"""
int main(void)
{
    struct device_node devnode;
    struct device parent;
    struct platform_device dev = { .dev = { .of_node = &devnode, .parent = &parent } };
    const int expected[] = {-EINVAL, -ENXIO, -ENOENT, -EINVAL, -EINVAL, -ENOMEM,
                            -EIO, -ETIMEDOUT, 9};
    platform.data.pas_id = 9;
    for (int pass = 0; pass < 128; pass++) {
        for (test = NO_REGION; test <= MAPPED; ++test) {
            loaded = started = 0;
            assert(__load_fw_to_memory(&dev, "vpu35_4v") == expected[test]);
            assert(loaded == (test >= LOAD_ERROR));
            assert(started == (test >= START_ERROR));
            assert(!mappings && !awake && !fw_refs && !node_refs);
        }
        for (test = NO_REGION; test <= NO_FILE; ++test) {
            lookup_only(&dev);
            assert(!node_refs);
        }
    }
    puts("VIDC: 1152 load attempts and 384 dump region lookups balanced");
}
"""


class VidcFirmware(unittest.TestCase):
    def test_region_lifetime(self):
        dump = functions(FW, "fw_coredump")
        lookup = dump[dump.index("node = of_parse_phandle"):dump.index("mem_phys = res.start;")]
        check(STUBS + functions(FW, "__load_fw_to_memory") +
              "static void lookup_only(struct platform_device *pdev) {\n"
              "struct device_node *node; struct resource res; int rc;\n" + lookup + "}\n" + TEST)


if __name__ == "__main__":
    unittest.main()
