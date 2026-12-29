# SPDX-License-Identifier: GPL-2.0-only
"""Run the DWC3 MSM controller power helpers with counted supplier requests."""
import unittest
from pathlib import Path

from test_charging import check
from test_lpm import functions

DWC = Path(__file__).resolve().parents[2] / 'qcom-soc/drivers/usb/dwc3/dwc3-msm-core.c'

MODEL = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define dev_err(...) ((void)0)
#define dev_dbg(...) ((void)0)
#define IS_ERR_OR_NULL(p) (!(p))
#define MDWC3_POWER_COLLAPSE 4
#define USB_SPEED_HIGH 3
#define BUS_VOTE_SVS 1
#define BUS_VOTE_NONE 0
#define CLKFLAG_RETAIN_MEM 1
#define CLKFLAG_NORETAIN_MEM 0
#define ARRAY_SIZE(a) (sizeof(a) / sizeof(*(a)))
#define usleep_range(a,b) ((void)0)
#define dwc3_msm_update_bus_bw(m,b) ((m)->bw = (b))
#define dwc3_msm_modeled_d0_to_d3(m) (-EINVAL)
#define dwc3_msm_modeled_d0_to_d1(m) (-EINVAL)
#define dwc3_msm_modeled_d1_to_d0(m) (-EINVAL)
#define dwc3_msm_modeled_d3_to_d0(m) (-EINVAL)
enum { XO, SLEEP, IFACE, NOC, CORE, UTMI, BUS, NCLK };
struct clk { int refs; };
struct regulator { int refs; };
struct dwc3_msm {
    bool fw_managed_pwr, gdsc_enabled, in_host_mode, sleep_clk_bcr;
    int lpm_flags, max_rh_port_speed, default_bus_vote, bw;
    struct regulator *dwc3_gdsc;
    struct clk *xo_clk, *sleep_clk, *iface_clk, *noc_aggr_clk;
    struct clk *core_clk, *utmi_clk, *bus_aggr_clk;
    long core_clk_rate, core_clk_rate_hs, core_clk_rate_disconnected;
};
static struct clk clocks[NCLK];
static struct regulator rail;
static int first, second, reset_fault, enable_error, disable_errors;
static int clk_fail, fail_rate, retain, votes, unvotes, clock_calls;
static long requested;
static int regulator_enable(struct regulator *r) {
    votes++;
    if (enable_error) { enable_error = 0; return -EPERM; }
    r->refs++;
    return 0;
}
static int regulator_disable(struct regulator *r) {
    unvotes++;
    assert(r->refs > 0);
    if (disable_errors) { disable_errors--; return -EBUSY; }
    r->refs--;
    return 0;
}
#define qcom_clk_set_flags(clk,flag) (retain = (flag))
#define reset_control_assert(r) (++first, reset_fault == 1 ? -EIO : 0)
#define reset_control_deassert(r) (++second, reset_fault == 2 ? -EINTR : 0)
static int clk_prepare_enable(struct clk *c) {
    if (!c) return 0;
    clock_calls++;
    if (c == clocks + clk_fail) return -ENOLINK;
    c->refs++;
    return 0;
}
static void clk_disable_unprepare(struct clk *c) {
    if (c) { assert(c->refs > 0); c->refs--; }
}
static int clk_set_rate(struct clk *c, long rate) {
    assert(c == &clocks[CORE]);
    if (fail_rate && rate != 19200000) return -ERANGE;
    requested = rate;
    return 0;
}
static struct dwc3_msm setup(int extras, bool collapse, bool host) {
    struct dwc3_msm m = {
        .dwc3_gdsc = &rail, .default_bus_vote = 2, .in_host_mode = host,
        .max_rh_port_speed = USB_SPEED_HIGH,
        .lpm_flags = collapse ? MDWC3_POWER_COLLAPSE : 0,
        .core_clk_rate = 200000000, .core_clk_rate_hs = 66666667,
        .core_clk_rate_disconnected = 133333333,
        .xo_clk = extras & 1 ? clocks + XO : NULL, .sleep_clk = clocks + SLEEP,
        .iface_clk = clocks + IFACE, .noc_aggr_clk = extras & 2 ? clocks + NOC : NULL,
        .core_clk = clocks + CORE, .utmi_clk = clocks + UTMI,
        .bus_aggr_clk = extras & 4 ? clocks + BUS : NULL,
    };
    memset(clocks, 0, sizeof(clocks));
    rail.refs = retain = m.gdsc_enabled = !collapse;
    clocks[SLEEP].refs = !collapse;
    clk_fail = NCLK;
    first = second = reset_fault = enable_error = disable_errors = 0;
    fail_rate = votes = unvotes = clock_calls = requested = 0;
    return m;
}
static int present(int extra, int id) {
    if (id == XO) return extra & 1;
    if (id == NOC) return !!(extra & 2);
    if (id == BUS) return !!(extra & 4);
    return 1;
}
static void check_clocks(int extra, bool collapse, bool active) {
    for (int i = 0; i < NCLK; i++)
        assert(clocks[i].refs == ((active && present(extra, i)) || (!collapse && i == SLEEP)));
}
"""

CASES = r"""
static void verify_retry(struct dwc3_msm *m, int extra, int collapse) {
    clk_fail = NCLK;
    fail_rate = reset_fault = 0;
    assert(!__dwc3_msm_resume(m));
    assert(rail.refs == 1 && retain);
    check_clocks(extra, collapse, true);
    assert(requested == (m->in_host_mode ? 66666667 : collapse ? 133333333 : 200000000));
    assert(!__dwc3_msm_suspend(m));
    assert(rail.refs == !collapse && retain == !collapse);
    check_clocks(extra, collapse, false);
}
int main(void) {
    struct dwc3_msm m;
    int resets = 0, rates = 0, clock_errors = 0, leaks = 0, skipped = 0;
    for (int extra = 0; extra < 8; extra++) {
        for (int host = 0; host <= 1; host++) {
            for (int i = 1; i <= 2; i++) {
                m = setup(extra, 1, host);
                reset_fault = i;
                int ret = __dwc3_msm_resume(&m);
                if (!ret) {
                    resets++;
                    assert(!__dwc3_msm_suspend(&m));
                } else {
                    assert(ret == (i == 1 ? -EIO : -EINTR));
                    assert(first == 1 && second == i - 1 && !clock_calls);
                }
                assert(!rail.refs && !retain);
                check_clocks(extra, 1, false);
                verify_retry(&m, extra, 1);
            }
            m = setup(extra, 1, host);
            enable_error = 1;
            assert(__dwc3_msm_resume(&m) == -EPERM);
            assert(!unvotes && !rail.refs && !first && !clock_calls);
            verify_retry(&m, extra, 1);
            for (int collapse = 0; collapse <= 1; collapse++) {
                m = setup(extra, collapse, host);
                fail_rate = 1;
                int ret = __dwc3_msm_resume(&m);
                if (!ret) {
                    rates++;
                    assert(!__dwc3_msm_suspend(&m));
                } else {
                    assert(ret == -ERANGE);
                }
                check_clocks(extra, collapse, false);
                assert(rail.refs == !collapse);
                verify_retry(&m, extra, collapse);
                for (int i = 0; i < NCLK; i++) {
                    if (!present(extra, i) || (!collapse && i == SLEEP))
                        continue;
                    m = setup(extra, collapse, host);
                    clk_fail = i;
                    assert(__dwc3_msm_resume(&m) == -ENOLINK);
                    check_clocks(extra, collapse, false);
                    assert(rail.refs == !collapse && retain == !collapse);
                    clock_errors++;
                    verify_retry(&m, extra, collapse);
                }
            }
            for (int repeat = 1; repeat <= 3; repeat++) {
                m = setup(extra, 1, host);
                clk_fail = CORE;
                disable_errors = repeat;
                assert(__dwc3_msm_resume(&m) == -ENOLINK);
                assert(rail.refs == 1 && votes == 1);
                check_clocks(extra, 1, false);
                clk_fail = NCLK;
                for (int j = 1; j < repeat; j++) {
                    first = second = clock_calls = 0;
                    int ret = __dwc3_msm_resume(&m);
                    if (!ret) {
                        skipped++;
                        assert(!__dwc3_msm_suspend(&m));
                    } else {
                        assert(ret == -EBUSY && !first && !second && !clock_calls && votes == 1);
                    }
                }
                assert(!__dwc3_msm_resume(&m) && retain);
                assert(!__dwc3_msm_suspend(&m));
                check_clocks(extra, 1, false);
                if (rail.refs) leaks++;
            }
        }
    }
    printf("DWC3 accepted reset=%d/32 rate=%d/32 clocks=%d residual=%d/48 early=%d/48\n",
           resets, rates, clock_errors, leaks, skipped);
    return 0;
}
"""


def power_code(source):
    names = ('dwc3_msm_config_gdsc', 'dwc3_clk_enable_disable',
             '__dwc3_msm_suspend', '__dwc3_msm_resume')
    return '\n'.join([MODEL, functions(source, *names), CASES])


class ControllerPower(unittest.TestCase):
    def test_resume(self):
        out = check(power_code(DWC.read_text()))
        self.assertIn('reset=0/32 rate=0/32 clocks=160 residual=0/48 early=0/48', out)
