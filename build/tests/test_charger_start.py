# SPDX-License-Identifier: GPL-2.0-only
"""Replay delayed ADSP registration in the Hummer buck and battery workers."""
import re
import unittest

from test_charging import CHARGER, PRELUDE, check
from test_lpm import functions

WIRED = (CHARGER / "mms/oplus_mms_wired.c").read_text()
GAUGE = (CHARGER / "mms/oplus_mms_gauge.c").read_text()
CONSTANTS = "\n".join(re.findall(r"^#define OPLUS_CHG_IC_INIT_RETRY_\w+.*",
                                 (CHARGER / "include/oplus_chg_ic.h").read_text(), re.M))

STUBS = r"""
#include <stddef.h>
#include <stdlib.h>
#undef chg_err
#define chg_err(...) (++errors)
#define chg_debug(...) ((void)0)
#define KERNEL_VERSION(a,b,c) ((a)*65536+(b)*256+(c))
#define LINUX_VERSION_CODE KERNEL_VERSION(7,3,2)
#define container_of(p,t,m) ((t *)((char *)(p) - offsetof(t,m)))
#define to_delayed_work(w) container_of(w,struct delayed_work,work)
#define msecs_to_jiffies(d) (d)
#define __ffs(v) __builtin_ctz(v)
#define BIT(i) (1U << (i))
#define GAUGE_IC_NUM_MAX 2
#define GAUGE_PARALLEL_IC_NUM_MIN 2
#define CC_DETECT_NULL 0
#define BATT_SUB_BTB_ABNORMAL_MAX_CURR 50
#define OPLUS_IC_FUNC_INIT 1
#define OPLUS_IC_FUNC_GAUGE_GET_DEVICE_TYPE 2
#define OPLUS_IC_FUNC_GAUGE_GET_DEVICE_TYPE_FOR_VOOC 3
#define oplus_chg_ic_func(ic,k,...) invoke(ic,k)
#define oplus_get_node_by_child_gauge(n) (n)
#define of_property_read_bool(n,k) false
#define of_property_read_u32_index(n,k,i,v) (*(v)=50,0)
#define devm_kzalloc(d,s,f) calloc(1,s)
#define devm_kfree(d,p) free(p)
#define oplus_mms_gauge_get_batt_hmac(c) true
#define oplus_mms_gauge_get_sn_match(c) true
#define oplus_gauge_parse_deep_spec(c) ((void)0)
#define oplus_gauge_fcl_curves_init(c) ((void)0)
#define oplus_gauge_compensate_parse_dt(c) ((void)0)
#define oplus_mms_gauge_virq_register(c) ((void)0)
#define oplus_mms_gauge_topic_init(c) ((c)->published++)
#define oplus_mms_wired_topic_init(c) ((c)->published++)
#define mutex_init(l) ((void)0)
#define oplus_mms_wired_virq_register(c) ((void)0)
#define oplus_chg_get_boot_reset_adapter_support_flags() 0
#define oplus_chg_get_fcs_support_flags() 0
#define oplus_wired_input_enable(v) ((void)0)
#define oplus_wired_output_enable(v) ((void)0)
#define oplus_wired_get_hw_detect() CC_DETECT_NULL
#define oplus_usbtemp_check_is_support(c) false
#define oplus_usbtemp_thread_init(c) ((void)0)
#define oplus_mms_wait_topic(...) ((void)0)
#define oplus_chg_ic_virq_trigger(...) ((void)0)
#define oplus_wired_is_present() false
typedef uint32_t u32;
struct device_node { int present, init_rc, count, primary, shift, refs; };
struct device { struct device_node *of_node; };
struct work_struct { int pending; };
struct delayed_work { struct work_struct work; };
struct oplus_chg_ic_dev { struct device_node *node; };
struct oplus_virtual_gauge_child { struct oplus_chg_ic_dev *ic_dev; int capacity_ratio; };
struct oplus_mms_wired {
    struct device *dev;
    struct delayed_work mms_wired_init_work;
    struct oplus_chg_ic_dev *buck_ic;
    int init_retries, published, cc_detect_support;
};
struct oplus_mms_gauge {
    struct device *dev;
    struct delayed_work hal_gauge_init_work;
    struct oplus_chg_ic_dev *gauge_ic, *gauge_ic_comb[2], *level_shift_ic;
    struct oplus_virtual_gauge_child *child_list;
    int init_retries, published, main_gauge, connect_type, child_num, sub_gauge;
    int device_type, device_type_for_vooc, hmac, sn_match, parallel_hamc;
    int sub_btb_curr_limit, support_subboard_ntc, check_subboard_ntc_err;
};
static struct oplus_mms_gauge *g_mms_gauge;
static struct oplus_mms_wired *g_mms_wired;
static int errors;
static void schedule_delayed_work(struct delayed_work *d,int ms) {
    assert(!d->work.pending && ms == 100);
    d->work.pending = 1;
}
static int of_property_read_u32(struct device_node *n,const char *key,int *v) {
    *v = !strcmp(key,"oplus,main_gauge") ? n->primary : 0;
    return 0;
}
#define of_property_count_elems_of_size(n,k,s) ((n)->count)
static struct device_node *of_parse_phandle(struct device_node *n,const char *k,int index) {
    assert(!strcmp(k,"oplus,level_shift_ic") && !index);
    if (!n->shift) return NULL;
    n->refs++;
    return n;
}
#define of_node_put(n) ((n)->refs--)
static struct oplus_chg_ic_dev *of_get_oplus_chg_ic(struct device_node *n,const char *key,int i) {
    static struct oplus_chg_ic_dev ic[2];
    assert(i>=0 && i<2 && key);
    ic[i].node=n;
    return n->present ? &ic[i] : NULL;
}
static int invoke(struct oplus_chg_ic_dev *ic,int op) {
    return op==OPLUS_IC_FUNC_INIT ? ic->node->init_rc : 0;
}
"""

TEST = r"""
#define MAX_RETRIES OPLUS_CHG_IC_INIT_RETRY_MAX
struct board {
    struct device_node node;
    struct device dev;
    struct oplus_mms_gauge gauge;
    struct oplus_mms_wired wired;
};
static void start(struct board *b) {
    memset(b,0,sizeof(*b));
    b->dev.of_node = &b->node;
    b->node = (struct device_node){.present=1,.count=1,.init_rc=-EAGAIN};
    b->wired.dev=b->gauge.dev=&b->dev;
    b->wired.init_retries=b->gauge.init_retries=MAX_RETRIES;
}
static void step(struct board *b) {
    b->wired.mms_wired_init_work.work.pending=b->gauge.hal_gauge_init_work.work.pending=0;
    oplus_mms_wired_init_work(&b->wired.mms_wired_init_work.work);
    oplus_mms_gauge_init_work(&b->gauge.hal_gauge_init_work.work);
}
static int pending(struct board *b) {
    return b->wired.mms_wired_init_work.work.pending + b->gauge.hal_gauge_init_work.work.pending;
}
static void ready(struct board *b) {
    b->node.present=1;
    b->node.init_rc=0;
    step(b);
    assert(!pending(b) && b->gauge.published==1 && b->wired.published==1);
    assert(g_mms_gauge==&b->gauge && g_mms_wired==&b->wired);
    free(b->gauge.child_list);
}
int main(void) {
    struct board a,b;
    start(&a); start(&b);
    for (int i=0;i<953;i++) {
        step(&a);
        assert(pending(&a)==2);
    }
    int transient=errors;
    ready(&a);
    step(&b);
    printf("953 deferrals errors=%d next-board pending=%d\n",transient,pending(&b));
    assert(!transient && pending(&b)==2 && !b.gauge.child_list);
    start(&a);
    a.node.present=0;
    b.node.shift=1;
    for (int i=0;i<MAX_RETRIES;i++) {
        step(&a);
        assert(pending(&a)==2 && !a.gauge.child_list);
        if (i<MAX_RETRIES-1) {
            step(&b);
            assert(pending(&b)==2 && !b.node.refs && !b.gauge.child_list);
        }
    }
    assert(!errors);
    step(&a);
    assert(!pending(&a) && errors==2 && !a.gauge.child_list);
    ready(&b);
    assert(!b.node.refs);
    start(&a);
    a.node.init_rc=-EIO;
    step(&a);
    assert(!pending(&a) && errors==4 && !a.wired.published && !a.gauge.published);
    for (int i=0;i<2;i++) {
        start(&a);
        a.node.count=2;
        a.node.primary=i;
        ready(&a);
        assert(a.gauge.main_gauge==i && a.gauge.sub_gauge==(1<<(1-i)));
    }
    int invalid[][2]={{0,0},{3,0},{1,1},{2,-1},{2,2}};
    for (unsigned i=0;i<ARRAY_SIZE(invalid);i++) {
        start(&a);
        a.node.count=invalid[i][0];
        a.node.primary=invalid[i][1];
        a.node.init_rc=0;
        int previous=errors;
        step(&a);
        assert(!pending(&a) && errors==previous+1 && !a.gauge.published && !a.gauge.child_list);
    }
    puts("3000 retries at 100 ms, late provider, timeout, hard errors, both gauges and 5 invalid layouts OK");
    return 0;
}
"""


class ChargerStart(unittest.TestCase):
    def test_delayed_providers(self):
        result = check(PRELUDE + CONSTANTS + "\n" + STUBS +
                       functions(WIRED, "oplus_mms_wired_init_work") +
                       functions(GAUGE, "oplus_mms_gauge_init_work") + TEST)
        self.assertIn("953 deferrals errors=0 next-board pending=2", result)

    def test_cancel_before_teardown(self):
        for kind, source, work in (("wired", WIRED, "mms_wired_init_work"),
                                   ("gauge", GAUGE, "hal_gauge_init_work")):
            with self.subTest(kind=kind):
                remove = source.split(f"static void oplus_mms_{kind}_remove(", 1)[1].split("\n}", 1)[0]
                self.assertLess(remove.index(f"cancel_delayed_work_sync(&chip->{work})"),
                                remove.index("oplus_mms_unsubscribe"))
                init = source.index("chip->init_retries = OPLUS_CHG_IC_INIT_RETRY_MAX;")
                self.assertLess(init, source.index(f"schedule_delayed_work(&chip->{work}, 0)"))


if __name__ == "__main__":
    unittest.main()
