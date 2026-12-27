# SPDX-License-Identifier: GPL-2.0-only
"""Exercise optional Hummer charging configuration with real driver callbacks."""
import unittest

from test_charging import CHARGER, PRELUDE, check
from test_lpm import functions
from test_vooc_qos import AP

CFG = CHARGER / "config/dynamic_cfg"
SVOOC = (CFG / "oplus_voocphy_cfg.h").read_text()
UFCS = (CFG / "oplus_ufcs_cfg.h").read_text()

GROUPS = PRELUDE + r"""
#include <stdlib.h>
#define IS_ERR_OR_NULL(p) (!(p))
struct oplus_param_head { int fail; };
struct oplus_chg_strategy { int id; };
struct oplus_voocphy_manager {
    int lcf_num;
    struct oplus_chg_strategy **svooc_lcf_strategy;
};
struct oplus_ufcs {
    int oplus_lcf_num, third_lcf_num;
    struct oplus_chg_strategy **oplus_lcf_strategy, **third_lcf_strategy;
};
static struct oplus_chg_strategy old[3], fresh[3];
static int attempts, drops;
static struct oplus_chg_strategy *oplus_chg_strategy_alloc_by_param_head(
        const char *type, const char *name, struct oplus_param_head *h) {
    const char *names[] = {"svooc_lcf_strategy", "ufcs_oplus_lcf_strategy", "ufcs_third_lcf_strategy"};
    assert(!strcmp(type, "low_curr_full_strategy"));
    for (int i = 0; i < 3; ++i) {
        if (strcmp(names[i], name)) continue;
        assert(!(attempts & (1 << i)));
        attempts |= 1 << i;
        return h->fail ? NULL : &fresh[i];
    }
    abort();
}
static void oplus_chg_strategy_release(struct oplus_chg_strategy *s) {
    assert(s >= old && s < old + 3);
    drops |= 1 << (s - old);
}
"""

CASES = r"""
int main(void) {
    for (int mask = 0; mask < 128; ++mask) {
        struct oplus_chg_strategy *p[] = {old, old + 1, old + 2};
        struct oplus_voocphy_manager v = {!!(mask & 1), mask & 8 ? p : NULL};
        struct oplus_ufcs u = {!!(mask & 2), !!(mask & 4), mask & 16 ? p + 1 : NULL,
                               mask & 32 ? p + 2 : NULL};
        struct oplus_param_head h = {mask & 64};
        attempts = drops = 0;
        oplus_voocphy_update_lcf_curves_strategy_config(&h, &v);
        oplus_ufcs_update_new_low_curr_full_curves_config(&h, &u);
        assert(attempts == (mask & (mask >> 3) & 7));
        assert(drops == (h.fail ? 0 : attempts));
        for (int i = 0; i < 3; ++i)
            assert(p[i] == ((drops & (1 << i)) ? fresh + i : old + i));
    }
    puts("128 independent SVOOC/UFCS presence, count and allocation cases");
}
"""

REGISTRATION = PRELUDE + r"""
#include <stdlib.h>
#define CONFIG_OPLUS_DYNAMIC_CONFIG_CHARGER 1
#define ERR_PTR(n) ((void *)(intptr_t)(n))
#define PTR_ERR(p) ((intptr_t)(p))
#define IS_ERR(p) ((uintptr_t)(p) >= (uintptr_t)-4095)
#define voocphy_info(...) ((void)0)
#define OPLUS_CHG_VOOCPHY_PARAM 2
struct device { int id; };
struct oplus_cfg { int type, update; void *priv_data; };
struct oplus_voocphy_manager { struct device *dev; struct oplus_cfg debug_cfg; };
struct vphy_chip { int id; };
static int fault, live, released, ap_vinf, oplus_voocphy_update_config = 1;
static struct vphy_chip bridge;
static void (*release_cfg)(void *);
static int oplus_cfg_register(struct oplus_cfg *cfg) {
    assert(cfg->type == 2 && cfg->update == 1 && cfg->priv_data && !live);
    if (fault == 1) return -EINVAL;
    ++live;
    return 0;
}
static void oplus_cfg_unregister(struct oplus_cfg *cfg) {
    assert(cfg->priv_data && live-- == 1);
    ++released;
}
#define oplus_voocphy_init(m) 0
#define oplus_chglib_register_vphy(dev,ops) (assert((ops) == &ap_vinf), &bridge)
static void voocphy_stop(void *p) { (void)p; abort(); }
static int devm_add_action_or_reset(struct device *dev, void (*fn)(void *), void *p) {
    assert(dev && p && fn);
    if (!live) return 0;
    if (fault == 2) { fn(p); return -ENOMEM; }
    release_cfg = fn;
    return 0;
}
#define oplus_mms_wait_topic(name,cb,m) (fault == (!strcmp(name, "plc") ? 3 : 4) ? -EAGAIN : 0)
"""

REG_CASES = r"""
int main(void) {
    struct device d = {};
    struct oplus_voocphy_manager m = { .dev = &d };
    for (fault = 0; fault < 5; ++fault) {
        released = 0;
        release_cfg = NULL;
        assert(oplus_register_voocphy(&m) == (fault == 2 ? -ENOMEM : fault > 2 ? -EAGAIN : 0));
        if (release_cfg) release_cfg(&m);
        assert(!live && released == (fault != 1));
    }
    puts("dynamic configuration successful, duplicate, devres reset and both wait failures");
}
"""


class DynamicCharge(unittest.TestCase):
    def test_curves(self):
        check(GROUPS +
              functions(SVOOC, "oplus_voocphy_update_lcf_curves_strategy_config") +
              functions(UFCS, "oplus_ufcs_update_lcf_group",
                        "oplus_ufcs_update_new_low_curr_full_curves_config") + CASES)

    def test_registration(self):
        check(REGISTRATION + functions(SVOOC, "oplus_voocphy_reg_debug_config",
                                       "oplus_voocphy_unreg_debug_config") +
              functions(AP, "oplus_register_voocphy") + REG_CASES)
