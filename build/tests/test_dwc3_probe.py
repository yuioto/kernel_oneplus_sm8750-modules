# SPDX-License-Identifier: GPL-2.0-only
"""Reproduce DWC3 probe deferrals and clock rate selection without hardware."""
import unittest

from test_charging import check
from test_dwc3_power import DWC
from test_lpm import functions

SETUP = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef uint32_t u32;
#define EPROBE_DEFER 517
#define IS_ERR(p) ((uintptr_t)(p) >= (uintptr_t)-4095)
#define PTR_ERR(p) ((long)(p))
#define ERR_PTR(e) ((void *)(long)(e))
#define dev_err(...) ((void)0)
#define dev_dbg(...) ((void)0)
struct device { int of_node; };
struct clk { long rate; };
struct dwc3_msm {
    struct device *dev;
    bool fw_managed_pwr;
    long core_clk_rate, core_clk_rate_hs, core_clk_rate_disconnected;
    unsigned utmi_clk_rate;
    void *dwc3_gdsc, *core_reset;
    struct clk *xo_clk, *iface_clk, *core_clk, *utmi_clk, *sleep_clk;
    struct clk *bus_aggr_clk, *noc_aggr_clk, *cfg_ahb_clk;
};
enum { XO, IFACE, CORE, SLEEP, UTMI, BUS, NOC, CFG, COUNT };
enum { REG = COUNT, RESET, ROUND, RATE };
static const char *names[] = { "xo", "iface_clk", "core_clk", "sleep_clk", "utmi_clk",
                               "bus_aggr_clk", "noc_aggr_clk", "cfg_ahb_clk" };
static int mask, fail, err, calls, missing;
static struct clk c[COUNT];
static int index_of(const char *name) {
    for (int i = 0; i < COUNT; ++i) if (!strcmp(names[i], name)) return i;
    assert(0);
}
static int of_property_match_string(int node, const char *key, const char *name) {
    assert(node == 1 && !strcmp(key, "clock-names"));
    int id = index_of(name);
    return (mask & (1 << id)) ? id : -EINVAL;
}
static struct clk *devm_clk_get(struct device *dev, const char *name) {
    int index = index_of(name);
    calls++;
    if (of_property_match_string(dev->of_node, "clock-names", name) < 0) return ERR_PTR(-ENOENT);
    if (fail == index) return ERR_PTR(err);
    return &c[index];
}
static int of_property_read_u32(int node, const char *key, u32 *v) {
    assert(node == 1);
    if (!strcmp(key, "qcom,core-clk-rate")) *v = 200000000;
    else if (missing) return -EINVAL;
    else if (!strcmp(key, "qcom,core-clk-rate-hs")) *v = 66666667;
    else { assert(!strcmp(key, "qcom,core-clk-rate-disconnected")); *v = 133333333; }
    return 0;
}
static long clk_round_rate(struct clk *clk, long rate) {
    assert(clk == &c[CORE] && rate == 200000000);
    return fail == ROUND ? err : rate;
}
static int clk_set_rate(struct clk *clk, long rate) {
    if (clk) {
        if (fail == RATE && clk == &c[CORE]) return err;
        clk->rate = rate;
    }
    return 0;
}
#define devm_regulator_get(dev,key) (fail == REG ? ERR_PTR(err) : (void *)1)
#define devm_reset_control_get(dev,key) (fail == RESET ? ERR_PTR(err) : (void *)1)
"""

CASES = r"""
int main(void) {
    struct device dev = { 1 };
    int bad = 0, rejected = 0, defaults = 0;
    for (int j = 0; j < 16; j++) {
        mask = (1 << IFACE) | (1 << CORE) | (1 << SLEEP) | (1 << UTMI);
        if (j & 1) mask |= 1 << XO;
        if (j & 2) mask |= 1 << BUS;
        if (j & 4) mask |= 1 << NOC;
        if (j & 8) mask |= 1 << CFG;
        for (int e = 0; e < 2; e++) {
            err = e ? -EPROBE_DEFER : -EIO;
            for (fail = 0; fail <= RATE; fail++) {
                struct dwc3_msm m = { .dev = &dev };
                if (fail < COUNT && !(mask & (1 << fail))) continue;
                int ret = dwc3_msm_get_clk_gdsc(&m);
                if (ret == err) rejected++;
                else bad++;
            }
        }
        fail = -1;
        for (missing = 0; missing <= 1; missing++) {
            struct dwc3_msm m = { .dev = &dev };
            assert(!dwc3_msm_get_clk_gdsc(&m));
            assert(m.core_clk_rate == 200000000 && m.core_clk_rate_hs == (missing ? 200000000 : 66666667));
            assert(m.core_clk_rate_disconnected == (missing ? 200000000 : 133333333));
            assert(c[CORE].rate == m.core_clk_rate_disconnected);
            assert(!!m.xo_clk == !!(j & 1) && !!m.bus_aggr_clk == !!(j & 2));
            assert(!!m.noc_aggr_clk == !!(j & 4) && !!m.cfg_ahb_clk == !!(j & 8));
            defaults++;
        }
        missing = calls = 0;
        struct dwc3_msm fw = { .dev = &dev, .fw_managed_pwr = true };
        assert(!dwc3_msm_get_clk_gdsc(&fw) && !calls);
    }
    printf("clock probe rejected=%d bad=%d successes=%d\n", rejected, bad, defaults);
    return 0;
}
"""


def probe_code(source):
    names = ['dwc3_msm_get_clk_gdsc']
    if 'dwc3_msm_get_optional_clk(' in source:
        names.insert(0, 'dwc3_msm_get_optional_clk')
    return '\n'.join([SETUP, functions(source, *names), CASES])


class ControllerProbe(unittest.TestCase):
    def test_probe(self):
        self.assertIn('rejected=320 bad=0 successes=32', check(probe_code(DWC.read_text())))
