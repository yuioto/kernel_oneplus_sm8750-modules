# SPDX-License-Identifier: GPL-2.0-only
"""Probe failure and teardown coverage for the AP charge PHY and its strategies."""
import unittest

from test_charging import CHARGER, PRELUDE, check
from test_low_current import LCF, UFCS
from test_lpm import functions
from test_vooc_qos import AP

LIB = (CHARGER / "voocphy/chglib/oplus_chglib.c").read_text()

GROUPS = PRELUDE + r"""
#include <stdlib.h>
struct device { int unused; };
struct device_node { char name[64]; struct device_node *child, *next; };
struct oplus_chg_strategy { int live; };
struct oplus_voocphy_manager {
    struct device *dev;
    struct oplus_chg_strategy **svooc_lcf_strategy, *svooc_pcc_strategy, *ccd_strategy;
    int lcf_num, temp_region_cnt;
    bool svooc_pcc_strategy_v2;
};
struct oplus_ufcs {
    struct device *dev;
    struct { const char *curve_strategy_name; } config;
    struct oplus_chg_strategy *third_curve_strategy, *oplus_curve_strategy;
    struct oplus_chg_strategy **oplus_lcf_strategy, **third_lcf_strategy;
    int oplus_lcf_num, third_lcf_num;
};
static struct device dev;
static struct device_node root, children[40];
static int num, fail, step, strategies, refs;
static void *arrays[4];
static int used;
static void (*release)(void *);
static void *context;
#define BITS_PER_TYPE(t) (sizeof(t) * CHAR_BIT)
#define for_each_child_of_node(n,c) for ((c) = (n)->child; (c); (c) = (c)->next)
#define str_has_prefix(s,p) (!strncmp(s,p,strlen(p)) ? strlen(p) : 0)
#define __free(t) __attribute__((cleanup(drop_node)))
static void drop_node(struct device_node **n) { if (*n) assert(refs-- > 0); }
static struct device_node *of_get_child_by_name(struct device_node *n, const char *key) {
    struct device_node *c;
    for_each_child_of_node(n,c)
        if (!strcmp(c->name,key)) { refs++; return c; }
    return NULL;
}
static void add(const char *prefix, int index) {
    struct device_node *c = &children[num++];
    assert(num <= (int)ARRAY_SIZE(children));
    if (index) snprintf(c->name,sizeof(c->name),"%s_%d",prefix,index);
    else snprintf(c->name,sizeof(c->name),"%s",prefix);
    c->next = root.child;
    root.child = c;
}
static int of_property_read_string(struct device_node *n, const char *key, const char **name) {
    assert(n == &root && !strcmp(key,"oplus,pcc_strategy_name"));
    *name = "pcc_strategy_v2";
    return 0;
}
static void *allocate(struct device *d, int count, size_t size) {
    assert(d == &dev && count > 0 && count <= 32 && used < 4);
    if (++step == fail) return NULL;
    return arrays[used++] = calloc(count,size);
}
#define devm_kcalloc(d,n,s,flags) allocate(d,n,s)
static void devm_kfree(struct device *d, void *p) {
    assert(d == &dev && used && arrays[--used] == p);
    free(p);
}
static int devm_add_action_or_reset(struct device *d, void (*fn)(void *), void *p) {
    assert(d == &dev && !release);
    if (++step == fail) { fn(p); return -ENOMEM; }
    release = fn;
    context = p;
    return 0;
}
static struct oplus_chg_strategy *oplus_chg_strategy_alloc_by_node(const char *key, struct device_node *n) {
    assert(key && n);
    if (++step == fail) return NULL;
    struct oplus_chg_strategy *s = calloc(1,sizeof(*s));
    s->live = 1;
    strategies++;
    return s;
}
static void oplus_chg_strategy_set_process_data(struct oplus_chg_strategy *s, const char *key, int n) {
    assert(s->live && !strcmp(key,"temp_region_cnt") && n == 7);
}
static void oplus_chg_strategy_release(struct oplus_chg_strategy *s) {
    assert(s && s->live-- == 1 && strategies-- > 0);
    free(s);
}
static int oplus_ufcs_get_third_max_power(struct oplus_ufcs *chip, struct device_node *node) {
    assert(chip && node);
    return ++step == fail ? -EIO : 0;
}
static void oplus_ufcs_get_temp_region_cnt(struct oplus_ufcs *chip, struct device_node *node) {
    assert(chip && node);
}
static void reset(void) {
    if (release) release(context);
    while (used) devm_kfree(&dev, arrays[used-1]);
    assert(!refs && !strategies);
    step = num = 0;
    root.child = NULL;
    release = NULL;
}
"""

GROUP_CHECK = r"""
int main(void) {
    for (fail = 0; fail <= 9; fail++) {
        struct oplus_voocphy_manager m = {.dev = &dev, .temp_region_cnt = 7};
        add("svooc_lcf_strategy",0);
        add("svooc_lcf_strategy",1);
        add("svooc_pcc_strategy",0);
        int rc = voocphy_parse_strategies(&m,&root);
        if (fail == 1 || fail == 6) assert(rc == -ENOMEM);
        else if (fail == 2 || fail == 3) assert(rc == -EINVAL);
        else {
            assert(!rc && m.lcf_num == 2 && m.svooc_pcc_strategy_v2 == (fail != 4));
            assert(!!m.ccd_strategy == (fail != 5));
        }
        reset();
        struct oplus_ufcs u = {.dev = &dev, .config = {"pps_ufcs_curve_v2"}};
        add("ufcs_charge_third_strategy",0);
        add("ufcs_charge_oplus_strategy",0);
        for (int i = 0; i < 2; i++) {
            add("ufcs_oplus_lcf_strategy",i);
            add("ufcs_third_lcf_strategy",i);
        }
        rc = ufcs_parse_curves(&u,&root);
        if (fail) assert(rc < 0);
        else assert(!rc && u.oplus_lcf_num == 2 && u.third_lcf_num == 2);
        ufcs_release_curves(&u);
        reset();
    }
    fail = 0;
    for (int count = 0; count <= 33; count++) {
        struct oplus_voocphy_manager m = {.dev = &dev, .temp_region_cnt = 7};
        for (int i = 0; i < count; i++) add("svooc_lcf_strategy",i);
        int rc = voocphy_parse_strategies(&m,&root);
        if (count > 32) assert(rc == -EINVAL);
        else assert(!rc && m.lcf_num == count);
        reset();
    }
    struct oplus_voocphy_manager m = {.dev = &dev};
    add("svooc_lcf_strategy",0);
    add("svooc_lcf_strategy",2);
    assert(voocphy_parse_strategies(&m,&root) == -EINVAL && !m.lcf_num);
    reset();
    puts("SVOOC and UFCS strategy groups: allocation failures, missing nodes, 0..33 batteries and teardown passed");
    return 0;
}
"""

LIFETIME = PRELUDE + r"""
#include <stdlib.h>
#define CONFIG_OPLUS_DYNAMIC_CONFIG_CHARGER 0
#define ERR_PTR(v) ((void *)(intptr_t)(v))
#define IS_ERR(p) ((uintptr_t)(p) >= (uintptr_t)-4095)
#define PTR_ERR(p) ((intptr_t)(p))
#define voocphy_info(...) ((void)0)
#define OPLUS_CHG_IC_MANU_NAME_MAX 64
#define OPLUS_CHG_IC_FW_ID_MAX 64
struct device_node { const char *name; };
struct device { struct device_node *of_node; };
struct hw_vphy_info { int unused; };
enum oplus_chg_ic_type { IC_TYPE };
struct oplus_chg_ic_cfg {
    const char *name;
    int index, type, get_func, *virq_data, virq_num;
    char manu_name[64], fw_id[64];
    struct device_node *of_node;
};
struct ic { bool online; };
struct vphy_chip {
    struct device *dev;
    struct hw_vphy_info *vinf;
    struct ic *ic_dev;
    int switching_curr_limit, switching_hw_status;
    int set_spec_current_work, send_adapter_id_work, send_absent_notify_work;
    int check_charger_out_work, err_report_work, i2c_err_report_work;
    int wired_subs, vooc_subs, common_subs, parallel_subs, batt_bal_subs;
    int gauge_topic, main_gauge_topic, sub_gauge_topic, batt_bal_topic;
};
struct oplus_voocphy_manager {
    struct device *dev;
    struct vphy_chip *vchip;
    struct qos { int batt_bal_topic; } *qos;
    int monitor_btimer, voocphy_service_work, notify_fastchg_work;
    int monitor_work, monitor_start_work, check_chg_out_work, voocphy_send_ongoing_notify;
    int recovery_system_work, pcc_work, first_ask_batvol_work, clear_ic_abnormal_status_work;
    int voocphy_fcs_work, set_fcs_icl_work, plc_subs, gauge_topic;
};
static struct oplus_voocphy_manager *g_voocphy_chip;
static struct vphy_chip library;
static struct hw_vphy_info ap_vinf;
static int vphy_get_func, vphy_virq_table[1];
static struct ic ic;
static int step, fail, works, initialized, timers, boost, drops, subs, waits[2];
static struct { void (*fn)(void *); void *p; } actions[3];
static int count;
#define kzalloc(size,flags) calloc(1,size)
#define devm_kzalloc(d,n,f) (++step == fail ? NULL : &library)
#define dev_get_drvdata(d) g_voocphy_chip
#define of_property_read_u32(n,k,v) (++step == fail ? -ENODATA : (*(v) = 0, 0))
#define INIT_WORK(p,f) do { assert(!*(p)); *(p) = 1; initialized++; } while (0)
#define disable_work_sync(p) do { assert((*(p))-- == 1); works--; } while (0)
#define disable_delayed_work_sync(p) do { assert(!(*(p))++); timers--; } while (0)
#define hrtimer_cancel(p) do { assert(!(*(p))++); timers--; } while (0)
#define voocphy_stop_boost(p) assert(boost-- == 1)
#define oplus_mms_put(p) do { assert(p); drops++; } while (0)
#define oplus_mms_unsubscribe(p) do { if (p) subs--; } while (0)
#define oplus_mms_cancel_waits(p) (waits[(void *)(p) == (void *)&library] = 0)
#define cp_track_debugfs_init(p) ((void)0)
static int devm_add_action_or_reset(struct device *d, void (*fn)(void *), void *p) {
    assert(d && p && count < 3);
    if (++step == fail) { fn(p); return -ENOMEM; }
    actions[count].fn = fn;
    actions[count++].p = p;
    return 0;
}
static struct ic *devm_oplus_chg_ic_register(struct device *d, struct oplus_chg_ic_cfg *cfg) {
    assert(d && cfg->of_node && g_voocphy_chip->vchip == &library && initialized == 6);
    if (++step == fail) return NULL;
    works += initialized;
    ic.online = true;
    library.gauge_topic = library.main_gauge_topic = library.sub_gauge_topic = library.batt_bal_topic = 1;
    return &ic;
}
static int wait_topic(const char *name, void *p) {
    assert(name && p);
    if (++step == fail) return -EAGAIN;
    waits[p == &library]++;
    if (p == &library) {
        if (!strcmp(name,"wired")) library.wired_subs = 1;
        if (!strcmp(name,"vooc")) library.vooc_subs = 1;
        if (!strcmp(name,"common")) library.common_subs = 1;
        if (!strcmp(name,"parallel")) library.parallel_subs = 1;
        if (!strcmp(name,"batt_bal")) library.batt_bal_subs = 1;
        subs++;
    } else if (!strcmp(name, "plc")) {
        g_voocphy_chip->plc_subs = 1;
        subs++;
    }
    return 0;
}
#define oplus_mms_wait_topic(name,cb,p) wait_topic(name,p)
static int oplus_voocphy_init(struct oplus_voocphy_manager *m) {
    if (++step == fail) return -EBUSY;
    g_voocphy_chip = m;
    m->qos->batt_bal_topic = m->gauge_topic = 1;
    m->first_ask_batvol_work = 1;
    boost = works = 1;
    timers = 12;
    return 0;
}
"""

LIFETIME_CHECK = r"""
int main(void) {
    struct device_node node = {"sc8517"};
    struct device dev = {&node};
    const int errors[] = {0, -EBUSY, -ENOMEM, -ENODATA, -ENODATA, -ENODEV, -ENOMEM,
                          -EAGAIN,-EAGAIN,-EAGAIN,-EAGAIN,-EAGAIN,-ENOMEM,-EAGAIN,-EAGAIN};
    for (fail = 0; fail < (int)ARRAY_SIZE(errors); fail++) {
        struct qos qos = {0};
        struct oplus_voocphy_manager m = { .dev = &dev, .qos = &qos };
        memset(&library,0,sizeof(library));
        step = drops = initialized = 0;
        assert(oplus_register_voocphy(&m) == errors[fail]);
        while (count) {
            count--;
            if (actions[count].p == &library) {
                assert(!boost && !timers);
                assert(library.set_spec_current_work && library.send_adapter_id_work &&
                       library.send_absent_notify_work && library.check_charger_out_work &&
                       library.err_report_work && library.i2c_err_report_work);
            }
            actions[count].fn(actions[count].p);
        }
        if (g_voocphy_chip) voocphy_clear_owner(&m);
        assert(!g_voocphy_chip && !ic.online && !timers && !boost && !subs && !waits[0] && !waits[1]);
        assert(!works);
        assert(drops == (fail == 1 ? 0 : fail && fail <= 5 ? 2 : 6));
    }
    puts("VOOC manager and chglib: 14 probe failures and normal teardown passed");
    return 0;
}
"""


class ChargeLifetimeTests(unittest.TestCase):
    def test_groups(self):
        check(GROUPS + functions(LCF, "oplus_chg_strategy_alloc_lcf") +
              functions(AP, "voocphy_release_strategies", "voocphy_parse_strategies") +
              functions(UFCS, "ufcs_release_curves", "ufcs_parse_curves") + GROUP_CHECK)

    def test_phy(self):
        check(LIFETIME + functions(LIB, "oplus_chglib_release", "oplus_chglib_register_vphy") +
              functions(AP, "voocphy_clear_owner", "voocphy_stop", "oplus_register_voocphy") + LIFETIME_CHECK)
