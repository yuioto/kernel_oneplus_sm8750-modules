# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the M31 PHY override table and register updates on synthetic MMIO."""
import unittest

from test_charging import check
from test_eusb2 import MODULES, USB
from test_lpm import functions

STUBS = r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef uint8_t u8;
typedef uint32_t u32;
#define BIT(i) (1U << (i))
#define GENMASK(hi, lo) ((BIT((hi) + 1) - 1) & ~(BIT(lo) - 1))
#define ARRAY_SIZE(a) (sizeof(a) / sizeof(*(a)))
#define U8_MAX UINT8_MAX
#define __iomem
#define __ffs(mask) __builtin_ctz(mask)
#define dev_dbg(...) ((void)0)
#define pr_err(...) (++errors)
#define READ_ONCE(x) (x)
static u32 regs[0x29c / 4];
static int writes, errors;
static u32 readl_relaxed(void *addr)
{
    u32 *p = addr;
    assert(p >= regs && p < regs + ARRAY_SIZE(regs));
    return *p;
}
static void writel_relaxed(u32 val, void *addr)
{
    u32 *p = addr;
    assert(p >= regs && p < regs + ARRAY_SIZE(regs));
    *p = val;
    ++writes;
}
struct m31_eusb2_phy {
    void *base;
    const struct eusb_phy_cfg *cfg;
    u32 *param_override_seq;
    int param_override_seq_cnt;
    u8 xcfgi_39_32, xcfgi_71_64, xcfgi_31_24, xcfgi_7_0;
};
"""

CASES = r"""
int main(void)
{
    const unsigned int offsets[] = { 0x16c, 0x17c, 0x168, 0x15c };
    const u32 masks[] = { 0xc, 0xf, 7, 3 };
    const int shifts[] = { 2, 0, 0, 0 };
    u32 dt[] = { 0xa1, 0x16c, 0x92, 0x17c, 0xb3, 0x168, 0x7c, 0x15c };
    const struct eusb_phy_cfg *cfg = &m31_eusb_phy_cfg;
    struct m31_eusb2_phy phy = {
        .base = regs, .cfg = cfg, .param_override_seq = dt,
        .param_override_seq_cnt = ARRAY_SIZE(dt),
        .xcfgi_39_32 = U8_MAX, .xcfgi_71_64 = U8_MAX,
        .xcfgi_31_24 = U8_MAX, .xcfgi_7_0 = U8_MAX,
    };
    u8 *fields[] = { &phy.xcfgi_39_32, &phy.xcfgi_71_64, &phy.xcfgi_31_24, &phy.xcfgi_7_0 };
    int bad = 0, timeout = 0, wrong_valid = 0;
    for (int f = 0; f < 4; ++f) {
        for (unsigned int val = 0; val <= U8_MAX; ++val) {
            memset(regs, 0x24, sizeof(regs));
            assert(!msm_m31_eusb2_phy_write_configs(&phy, cfg->override_seq, cfg->override_seq_num));
            assert(regs[0x1a8 / 4] == 0x242424a4);
            assert(regs[0x16c / 4] == 0x24242420 && regs[0x17c / 4] == 0x24242427);
            assert(regs[0x168 / 4] == 0x24242420 && regs[0x15c / 4] == 0x24242424);
            u32 want[ARRAY_SIZE(regs)];
            memcpy(want, regs, sizeof(want));
            for (int i = 0; i < 4; ++i) want[offsets[i] / 4] = dt[2*i];
            unsigned int pos = offsets[f] / 4;
            int valid = val <= (masks[f] >> shifts[f]);
            if (valid) want[pos] = (want[pos] & ~masks[f]) | (val << shifts[f]);
            writes = errors = 0;
            *fields[f] = val;
            assert(!msm_m31_eusb2_parameter_override(&phy));
            *fields[f] = U8_MAX;
            if (regs[0x1a8 / 4] != 0x242424a4) ++timeout;
            if (errors || writes != 4 + valid || memcmp(want, regs, sizeof(want))) {
                ++bad;
                if (valid) ++wrong_valid;
            }
        }
    }
    printf("M31 debug overrides: wrong=%d/1024 valid=%d/32 SE0_changed=%d\n", bad, wrong_valid, timeout);
    assert(!bad && !timeout);
    return 0;
}
"""


def tuning(modules):
    src = (modules / USB / 'phy/phy-msm-m31-eusb2.c').read_text()
    tables = src[src.index('#define USB_PHY_UTMI_CTRL0'):src.index('struct m31_eusb2_phy {')]
    helpers = ['msm_m31_eusb2_write_readback', 'msm_m31_eusb2_phy_write_configs', 'eusb2_phy_write_seq',
               'msm_m31_eusb2_tune_field', 'msm_m31_eusb2_parameter_override']
    return '\n'.join([STUBS, tables, functions(src, *helpers), CASES])


class M31Tuning(unittest.TestCase):
    def test_override_fields(self):
        result = check(tuning(MODULES))
        self.assertIn("wrong=0/1024 valid=0/32 SE0_changed=0", result)
