# SPDX-License-Identifier: GPL-2.0-only
"""Run the M31 PHY and PMIC eUSB2 helpers on a host with stubbed regulators and regmap."""
import re
import unittest
from pathlib import Path

from test_charging import BASE, check

MODULES = Path(__file__).resolve().parents[2]
USB = Path('qcom-soc/drivers/usb')


def function(source, name):
    found = re.search(r'^static (?:inline )?int ' + name + r'\([^{;]*\{.*?^\}', source, re.MULTILINE | re.DOTALL)
    if not found:
        raise ValueError(name)
    return found[0] + '\n'


STUBS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
#define ARRAY_SIZE(a) (sizeof(a) / sizeof(*(a)))
#define READ_ONCE(x) (x)
#define BIT(x) (1U << (x))
#define PHY_HOST_MODE BIT(0)
#define container_of(p, type, member) ((type *)((char *)(p) - offsetof(type, member)))
#define dev_dbg(...) ((void)0)
#define dev_info(...) ((void)0)
#define dev_err(...) ((void)0)
#define mb() ((void)0)
struct usb_repeater {
    unsigned int flags;
    int (*powerup)(struct usb_repeater *);
    int (*powerdown)(struct usb_repeater *);
    int (*reset)(struct usb_repeater *, bool);
    int (*init)(struct usb_repeater *);
    int (*get_version)(struct usb_repeater *);
};
struct regulator { int votes, load, min_uv; };
struct m31_eusb2_phy {
    struct { unsigned int flags; } phy;
    struct msm_eusb2_supply vdd, vdda12, vdd_refgen;
    int vdd_levels[3];
    bool power_enabled, detect, repeater_powered, repeater_cleanup;
    struct usb_repeater *ur;
};
static int regulator_ops, fail_op, enables, disables, releases, fail_release;
static int reads, sleeps, ready_on, read_errors, reset_error, resets, force_writes;
static int revision_error, tune_writes, seq_count;
static unsigned int seq[8];
static int writes, bad_write, debug_writes;
static u8 clock_values[2], debug_values[12];
static bool failed(void) { return ++regulator_ops == fail_op; }
static int regulator_enable(struct regulator *r)
{
    if (failed()) return -EIO;
    assert(!r->votes && r->load && r->min_uv);
    ++r->votes;
    ++enables;
    return 0;
}
static int regulator_disable(struct regulator *r)
{
    assert(r->votes == 1 && !r->load);
    if (++releases == fail_release) return -EREMOTEIO;
    --r->votes;
    ++disables;
    return 0;
}
static int regulator_set_load(struct regulator *r, int n)
{
    if (!n && ++releases == fail_release) return -EREMOTEIO;
    if (n && failed()) return -EIO;
    r->load = n;
    return 0;
}
static int regulator_set_voltage(struct regulator *r, int n, int max)
{
    assert(n <= max);
    if (!n && ++releases == fail_release) return -EREMOTEIO;
    if (n && failed()) return -EIO;
    r->min_uv = n;
    return 0;
}
static void msm_m31_eusb2_phy_update_eud_detect(struct m31_eusb2_phy *p, bool set)
{
    assert(p->vdd_refgen.reg->votes && p->vdd.reg->votes && p->vdda12.reg->votes);
    p->detect = set;
}
static void usleep_range(int lo, int hi)
{
    assert(lo == 10 && hi == 20);
    ++sleeps;
}
static int regmap_update_bits(struct regmap *map, int reg, u8 mask, u8 value)
{
    (void)map;
    if (reg == EUSB2_EN_CTL1) {
        ++resets;
        assert(mask == EUSB2_RPTR_EN && (value == mask || !value));
        return reset_error;
    }
    if (reg >= 0x50 && reg <= 0x5b) {
        static const u8 masks[] = { 7, 15, 7, 7, 7, 3, 3, 7, 3, 3, 3, 3 };
        assert(mask == masks[reg - 0x50] && value <= mask);
        assert(debug_writes < 12 && reg == 0x50 + debug_writes);
        debug_values[debug_writes++] = value;
    } else {
        assert(force_writes < 2);
        assert(reg == (force_writes ? EUSB2_FORCE_VAL_5 : EUSB2_FORCE_EN_5));
        assert(mask == BIT(6) && (value == mask || !value));
        clock_values[force_writes++] = value;
    }
    return ++writes == bad_write ? -EREMOTEIO : 0;
}
static int regmap_bulk_write(struct regmap *map, int reg, const void *data, size_t n)
{
    (void)map;
    assert(n == 1 && seq_count < 8);
    seq[seq_count++] = ((unsigned int)reg << 8) | *(const u8 *)data;
    ++tune_writes;
    return ++writes == bad_write ? -EREMOTEIO : 0;
}
static int regmap_bulk_read(struct regmap *map, int reg, void *data, size_t n)
{
    (void)map;
    assert(n == 1);
    if (reg == EUSB2_REVISION1) {
        *(u8 *)data = 42;
        return revision_error;
    }
    assert(reg == EUSB2_RPTR_STATUS && reads < 5);
    ++reads;
    /* A failed transfer may leave bytes that look like RPTR_OK. */
    if (read_errors & BIT(reads - 1)) {
        *(u8 *)data = RPTR_OK;
        return -EREMOTEIO;
    }
    *(u8 *)data = reads == ready_on ? RPTR_OK : 0;
    return 0;
}
"""


CASES = r"""
static struct regulator rails[5];
static struct eusb2_repeater er;
static struct m31_eusb2_phy phy;
static u32 dev_tune[] = { 2, 0x54, 5, 0x51 };
static u32 host_tune[] = { 3, 0x52 };

static void clear_io(void)
{
    reads = sleeps = read_errors = reset_error = resets = force_writes = 0;
    revision_error = seq_count = tune_writes = 0;
    writes = bad_write = debug_writes = 0;
    regulator_ops = fail_op = releases = fail_release = 0;
    ready_on = 1;
}

static void start(void)
{
    clear_io();
    enables = disables = 0;
    memset(rails, 0, sizeof(rails));
    memset(&er, 0, sizeof(er));
    memset(&phy, 0, sizeof(phy));
    er.ur.init = eusb2_repeater_init;
    er.ur.reset = eusb2_repeater_reset;
    er.ur.powerup = eusb2_repeater_powerup;
    er.ur.powerdown = eusb2_repeater_powerdown;
    er.ur.get_version = eusb2_repeater_get_version;
    er.vdd18.reg = &rails[3];
    er.vdd3.reg = &rails[4];
    er.usb2_crossover = er.iusb2 = er.res_fsdif = er.hsdisc = UINT8_MAX;
    er.squelch_u = er.usb2_slew = er.usb2_equ = er.usb2_preem = UINT8_MAX;
    er.hs_comp_current = er.eusb_slew = er.eusb_equ = er.eusb_hs_comp_current = UINT8_MAX;
    er.param_override_seq = dev_tune;
    er.param_override_seq_cnt = 4;
    er.host_param_override_seq = host_tune;
    er.host_param_override_seq_cnt = 2;
    phy.vdd_refgen.reg = &rails[0];
    phy.vdd.reg = &rails[1];
    phy.vdda12.reg = &rails[2];
    phy.vdd_levels[1] = 750000;
    phy.vdd_levels[2] = 950000;
    phy.ur = &er.ur;
}
static void released(void)
{
    assert(!phy.power_enabled && !phy.detect && !er.power_enabled);
    for (int i = 0; i < 5; ++i)
        assert(!rails[i].votes && !rails[i].load && !rails[i].min_uv);
    assert(enables == disables);
}
static void power_paths(void)
{
    int leaked = 0;
    for (int i = 1; i <= 9; ++i) {
        start();
        fail_op = i;
        assert(msm_m31_eusb2_phy_power(&phy, true) == -EIO);
        assert(!phy.power_enabled && !phy.detect);
        if (rails[0].votes) ++leaked;
        released();
        clear_io();
        assert(msm_m31_eusb2_phy_power(&phy, true) == 0);
        assert(msm_m31_eusb2_phy_power(&phy, true) == 0);
        assert(phy.detect && phy.power_enabled && regulator_ops == 9);
        assert(msm_m31_eusb2_phy_power(&phy, false) == 0);
        assert(msm_m31_eusb2_phy_power(&phy, false) == 0);
        released();
    }
    assert(leaked == 0);
    start();
    for (int i = 1; i <= 8; ++i) {
        clear_io();
        fail_op = 9;
        assert(msm_m31_eusb2_phy_power(&phy, true) == -EIO);
        assert(rails[0].votes == 0);
        assert(!rails[1].votes && !rails[2].votes);
    }
    printf("VDD_REFGEN references after eight failed attempts: %d\n", rails[0].votes);
    int swallowed = 0;
    for (int i = 1; i <= 6; ++i) {
        start();
        fail_op = i;
        int ret = msm_m31_eusb2_repeater_reset_and_init(&phy);
        if (!ret) ++swallowed;
        assert(ret == -EIO && !resets && !reads && !tune_writes);
        released();
        clear_io();
        assert(!msm_m31_eusb2_repeater_reset_and_init(&phy));
        assert(!usb_repeater_powerdown(&er.ur));
        released();
    }
    assert(swallowed == 0);
    printf("regulator failures: leaked_refgen=%d/9 swallowed_repeater=%d/6\n", leaked, swallowed);
}
static void repeated_init(void)
{
    for (int host = 0; host <= 1; ++host) {
        start();
        phy.phy.flags = host ? PHY_HOST_MODE : 0;
        for (int i = 1; i <= 5; ++i) {
            clear_io();
            ready_on = i;
            assert(msm_m31_eusb2_repeater_reset_and_init(&phy) == 0);
            assert(er.ur.flags == phy.phy.flags && reads == i && sleeps == i - 1);
            assert(resets == 1 && force_writes == 2);
            assert(enables == 2 && !disables && rails[3].votes == 1 && rails[4].votes == 1);
#ifdef OPLUS_FEATURE_CHG_BASIC
            if (host) assert(tune_writes == 1 && seq[0] == 0x5203);
            else assert(tune_writes == 2 && seq[0] == 0x5402 && seq[1] == 0x5105);
#else
            assert(seq[0] == 0x5402 && seq[1] == 0x5105 && tune_writes == 2 + host);
            if (host) assert(seq[2] == 0x5203);
#endif
        }
        clear_io();
        reset_error = -EIO;
        int ret = msm_m31_eusb2_repeater_reset_and_init(&phy);
        assert(ret == -EIO);
        assert(reads == 0 && resets == 1);
        assert(usb_repeater_reset(phy.ur, false) == -EIO);
        assert(enables == 2 && !disables && er.power_enabled);
        clear_io();
        assert(!msm_m31_eusb2_repeater_reset_and_init(&phy));
        assert(!usb_repeater_powerdown(phy.ur));
        assert(!usb_repeater_powerdown(phy.ur));
        released();
    }
#ifdef OPLUS_FEATURE_CHG_BASIC
    start();
    repeater_parameters_seq[0] = 6;
    repeater_parameters_seq[1] = 0x55;
    repeater_parameters_cnt = 2;
    assert(!msm_m31_eusb2_repeater_reset_and_init(&phy));
    assert(tune_writes == 1 && seq[0] == 0x5506);
    assert(!usb_repeater_powerdown(phy.ur));
    repeater_parameters_cnt = 0;
    released();
#endif
    start();
    assert(usb_repeater_get_version(phy.ur) == 42);
    revision_error = -EIO;
    assert(usb_repeater_get_version(phy.ur) == -EIO);
    phy.ur = NULL;
    assert(!msm_m31_eusb2_repeater_reset_and_init(&phy));
    released();
    puts("host/device tuning, repeated init at polls 1..5, reset failure, revision, absent repeater: checked");
}
static void write_errors(void)
{
    static u32 hummer[] = { 14, 0x51, 7, 0x52, 7, 0x53, 4, 0x54, 2, 0x55, 3, 0x57 };
    static const u8 values[] = { 7, 14, 6, 5, 4, 3, 2, 1, 0, 1, 2, 3 };
    int total = 0, incorrect = 0;
    for (int role = 0; role < 3; ++role) {
        start();
        phy.phy.flags = role == 1 ? PHY_HOST_MODE : 0;
        er.param_override_seq = hummer;
        er.param_override_seq_cnt = ARRAY_SIZE(hummer);
        unsigned int expected[] = { 0x510e, 0x5207, 0x5307, 0x5404, 0x5502, 0x5703, 0x5203 };
        int count = 6 + (role == 1);
#ifdef OPLUS_FEATURE_CHG_BASIC
        if (role == 1) {
            count = 1;
            expected[0] = 0x5203;
        } else if (role == 2) {
            repeater_parameters_seq[0] = 1;
            repeater_parameters_seq[1] = 0x55;
            repeater_parameters_cnt = 2;
            count = 1;
            expected[0] = 0x5501;
        }
#else
        if (role == 2)
            count = er.param_override_seq_cnt = 0;
#endif
        for (int debug = 0; debug <= 1; ++debug) {
            if (debug) {
                er.usb2_crossover = 7; er.iusb2 = 14; er.res_fsdif = 6; er.hsdisc = 5;
                er.squelch_u = 4; er.usb2_slew = 3; er.usb2_equ = 2; er.usb2_preem = 1;
                er.hs_comp_current = 0; er.eusb_slew = 1; er.eusb_equ = 2; er.eusb_hs_comp_current = 3;
            }
            int length = count + debug * 12 + 2;
            for (int i = 1; i <= length; ++i) {
                clear_io();
                bad_write = i;
                int ret = msm_m31_eusb2_repeater_reset_and_init(&phy);
                ++total;
                if (ret != -EREMOTEIO || reads || writes != i) ++incorrect;
                clear_io();
                assert(!msm_m31_eusb2_repeater_reset_and_init(&phy));
                assert(enables == 2 && !disables && writes == length && reads == 1);
                assert(seq_count == count && !memcmp(seq, expected, count * sizeof(*seq)));
                assert(debug_writes == 12 * debug);
                if (debug) assert(!memcmp(debug_values, values, sizeof(values)));
                assert(force_writes == 2 && clock_values[0] == clock_values[1]);
                assert(clock_values[0] == (role == 1 ? BIT(6) : 0));
            }
        }
#ifdef OPLUS_FEATURE_CHG_BASIC
        repeater_parameters_cnt = 0;
#endif
        assert(!usb_repeater_powerdown(phy.ur));
        released();
    }
    printf("register write failures: incorrect=%d/%d\n", incorrect, total);
    assert(!incorrect);
}
static void polls(void)
{
    int incorrect = 0;
    start();
    for (int mask = 0; mask < 32; ++mask) {
        for (int ready = 0; ready <= 5; ++ready) {
            clear_io();
            ready_on = ready;
            read_errors = mask;
            bool valid = ready && !(mask & BIT(ready - 1));
            int want = valid ? 0 : ((mask & 16) ? -EREMOTEIO : -ETIMEDOUT);
            int ret = msm_m31_eusb2_repeater_reset_and_init(&phy);
            if (ret != want || reads != (valid ? ready : 5) ||
                sleeps != (valid ? ready - 1 : 5)) ++incorrect;
            assert(enables == 2 && !disables && er.power_enabled);
        }
    }
    assert(!usb_repeater_powerdown(phy.ur));
    released();
    assert(incorrect == 0);
    printf("polling outcomes with injected IO errors: incorrect=%d/192\n", incorrect);
}
int main(void)
{
    power_paths();
    repeated_init();
    write_errors();
    polls();
    return 0;
}
"""


def translation_unit(source, modules):
    phy = (source / USB / 'phy/phy-msm-m31-eusb2.c').read_text()
    repeater = (source / USB / 'repeater/repeater-qti-pmic-eusb2.c').read_text()
    header = (modules / 'qcom-soc/include/linux/usb/repeater.h').read_text()
    definitions = repeater[repeater.index('#define EUSB2_3P0_VOL_MIN'):
                           repeater.index('/* Perform one or more register read */')]
    definitions += re.search(r'^#define INIT_MAX_CNT.*$', repeater, re.MULTILINE)[0] + '\n'
    definitions += '\n'.join(re.findall(r'^#define USB_HSPHY_(?:VDD_HPM|1P2).*$', phy, re.MULTILINE))
    code = STUBS.replace('static int regmap_update_bits', definitions + '\nstatic int regmap_update_bits')
    supplies = (source / USB / 'msm-eusb2-power.h').read_text()
    state = supplies[supplies.index('struct msm_eusb2_supply {'):supplies.index('static inline int')]
    code = code.replace('struct m31_eusb2_phy {', state + 'struct m31_eusb2_phy {')
    for name in ('enable', 'disable'):
        code += function(supplies, 'msm_eusb2_supply_' + name)
    for name in ('powerup', 'powerdown', 'reset', 'init', 'get_version'):
        code += function(header, 'usb_repeater_' + name)
    for name in ('reg_read', 'bulk_reg_write', 'reg_write', 'masked_write', 'update_seq',
                 'get_version', 'power', 'apply_tuning', 'init', 'reset', 'powerup', 'powerdown'):
        code += function(repeater, 'eusb2_repeater_' + name)
    code += function(phy, 'msm_m31_eusb2_phy_power')
    code += function(phy, 'msm_m31_eusb2_repeater_reset_and_init')
    return code + CASES


class Eusb2Test(unittest.TestCase):
    def test_power_and_status(self):
        code = translation_unit(MODULES, BASE)
        for oplus in (False, True):
            with self.subTest(oplus=oplus):
                flags = ["-DOPLUS_FEATURE_CHG_BASIC"] if oplus else []
                result = check(code, *flags)
                self.assertIn("leaked_refgen=0/9 swallowed_repeater=0/6", result)
                self.assertIn(f"register write failures: incorrect=0/{64 if oplus else 74}", result)
                self.assertIn("incorrect=0/192", result)
