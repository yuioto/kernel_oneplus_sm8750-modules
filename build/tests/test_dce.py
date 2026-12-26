#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the actual SDE compression flush routine with a host CTL."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SDE = Path(__file__).resolve().parents[2] / "qcom/opensource/display-drivers/msm/sde"

PRELUDE = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>

enum { MAX_CHANNELS_PER_ENC = 4, DSC_NONE = 0, VDC_NONE = 0 };
enum ctl_hw_flush_type { SDE_HW_FLUSH_DSC, SDE_HW_FLUSH_VDC };
struct sde_hw_ctl {
    struct {
        int (*update_bitmask)(struct sde_hw_ctl *, enum ctl_hw_flush_type,
                              unsigned int, bool);
    } ops;
    unsigned int expected, fail;
};
struct master { struct sde_hw_ctl *hw_ctl; };
struct sde_encoder_virt {
    struct master *cur_master;
    unsigned int dirty_dsc_ids[MAX_CHANNELS_PER_ENC];
    unsigned int dirty_vdc_ids[MAX_CHANNELS_PER_ENC];
};
"""

CHECKS = r"""
static int update(struct sde_hw_ctl *ctl, enum ctl_hw_flush_type type,
                  unsigned int id, bool enable)
{
    assert(enable && ctl->expected);
    unsigned int bit = __builtin_ctz(ctl->expected);
    assert(type == (bit & 1));
    assert(id == (type == SDE_HW_FLUSH_DSC ? 4 - bit / 2 : 1 + bit / 2 % 2));
    ctl->expected &= ~(1u << bit);
    return (ctl->fail & (1u << bit)) ? -(int)(bit + 1) : 0;
}

static void check(unsigned int pending, unsigned int failures)
{
    struct sde_encoder_virt enc = {0};
    struct master master = {0};
    struct sde_hw_ctl ctl = { .expected = pending, .fail = failures };
    unsigned int retry = pending & failures;

    for (unsigned int i = 0; i < MAX_CHANNELS_PER_ENC; i++) {
        if (pending & (1u << (2 * i)))
            enc.dirty_dsc_ids[i] = 4 - i;
        if (pending & (2u << (2 * i)))
            enc.dirty_vdc_ids[i] = 1 + i % 2;
    }
    assert(sde_encoder_dce_flush(&enc) == 0);
    enc.cur_master = &master;
    assert(sde_encoder_dce_flush(&enc) == 0);
    master.hw_ctl = &ctl;
    assert(sde_encoder_dce_flush(&enc) == 0);

    ctl.ops.update_bitmask = update;
    assert(sde_encoder_dce_flush(&enc) == (retry ? -(__builtin_ctz(retry) + 1) : 0));
    assert(!ctl.expected);
    ctl.expected = retry;
    ctl.fail = 0;
    assert(sde_encoder_dce_flush(&enc) == 0 && !ctl.expected);
    assert(sde_encoder_dce_flush(&enc) == 0);
}

int main(void)
{
    assert(sde_encoder_dce_flush(NULL) == -EINVAL);
    for (unsigned int pending = 0; pending < 256; pending++)
        for (unsigned int failures = 0; failures < 256; failures++)
            check(pending, failures);
}
"""


class DceTests(unittest.TestCase):
    def test_flush(self):
        src = (SDE / "sde_encoder_dce.c").read_text()
        start = src.index("int sde_encoder_dce_flush(")
        end = src.index("\n}", start) + 2
        declaration = src[start:src.index("\n{", start)] + ";"
        self.assertIn(declaration, (SDE / "sde_encoder_dce.h").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            test = Path(tmp) / "flush"
            subprocess.run([os.environ.get("HOSTCC", "cc"), "-std=c11", "-O2",
                            "-Wall", "-Wextra", "-Werror", "-x", "c", "-",
                            "-o", test], check=True, text=True,
                           input=PRELUDE + src[start:end] + CHECKS)
            subprocess.run([test], check=True)


if __name__ == "__main__":
    unittest.main()
