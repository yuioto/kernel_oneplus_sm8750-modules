# SPDX-License-Identifier: GPL-2.0-only
"""Replay virtual charger discovery against the PM8550 and two Hummer gauges."""
import unittest

from test_charging import CHARGER, PRELUDE, check, declaration
from test_lpm import functions

BUCK = (CHARGER / "hal/oplus_virtual_buck.c").read_text()
GAUGE = (CHARGER / "hal/oplus_virtual_gauge.c").read_text()
IC = (CHARGER / "hal/oplus_chg_ic.c").read_text()
STUBS = r"""
#include <stdlib.h>
#undef chg_err
#define chg_err(...) (++errors)
#define chg_debug(...) ((void)0)
#define min(a,b) ((a) < (b) ? (a) : (b))
#define __free(type) __attribute__((cleanup(release_node)))
#define devm_kzalloc(d,size,f) allocate(size)
#define devm_kfree(d,p) deallocate(p)
#define oplus_chg_ic_get_drvdata(i) ((i)->driver)
#define oplus_chg_ic_set_parent(i,p) ((i)->parent=(p))
#define oplus_chg_ic_func(i,k,...) call(i,k)
#define oplus_chg_ic_func_table_sort(p,n) (0)
#define oplus_chg_ic_irq_table_sort(p,n) (0)
#define func_is_support(c,k) true
#define oplus_vb_virq_register(c) 0
#define oplus_chg_vg_virq_register(c) 0
#define oplus_chg_vg_check_sub_btb_support(c) ((void)0)
#define oplus_vc_ccdetect_gpio_support(c) (irq_fail!=0)
#define oplus_vc_ccdetect_before_irq_register(c) (irq_fail==1 ? -EIO : 0)
#define oplus_vc_ccdetect_irq_register(c) (irq_fail==2 ? -EIO : 0)
#define oplus_vc_upload_device_id(c) ((void)0)
enum oplus_chg_ic_func { OPLUS_IC_FUNC_INIT, OPLUS_IC_FUNC_EXIT,
    OPLUS_IC_FUNC_BUCK_INPUT_SUSPEND, OPLUS_IC_FUNC_BUCK_OUTPUT_SUSPEND };
enum oplus_chg_ic_virq_id { ERR };
typedef uint32_t u32;
struct device_node { const char *name; int count, refs; };
struct device { struct device_node *of_node; };
struct oplus_chg_ic_dev { void *driver; struct oplus_chg_ic_dev *parent; int online; };
struct oplus_virtual_buck_ic {
    struct device *dev;
    struct oplus_virtual_buck_child *child_list;
    int child_num, connect_type, main_charger;
};
struct oplus_virtual_gauge_ic {
    struct device *dev;
    struct oplus_virtual_gauge_child *child_list;
    int child_num;
    struct { bool support; } sub_btb;
};
static struct device_node root, selected, child[2];
static struct oplus_chg_ic_dev providers[2];
static int errors, ready, allocs, fail_alloc, attempt, fail_read, reads, irq_fail, exits, variant, no_irqs;
static void *allocate(size_t size) {
    if (++attempt==fail_alloc) return NULL;
    allocs++;
    return calloc(1,size);
}
static void deallocate(void *p) {
    if (p) { assert(allocs>0); allocs--; free(p); }
}
static struct device_node *oplus_get_node_by_child_gauge(struct device_node *n) {
    if (!variant) return n;
    selected.refs++;
    return &selected;
}
static struct device_node *of_parse_phandle(struct device_node *n, const char *k, int i) {
    assert(k && i>=0 && i<n->count);
    child[i].refs++;
    return &child[i];
}
#define of_node_put(n) do { assert((n)->refs>0); (n)->refs--; } while(0)
static void __attribute__((unused)) release_node(struct device_node **n) {
    if (*n) of_node_put(*n);
}
static struct oplus_chg_ic_dev *oplus_chg_ic_find_by_name(const char *name) {
    int slot=name[0]-'0';
    return ready & BIT(slot) ? &providers[slot] : NULL;
}
static int of_property_read_u32(struct device_node *n,const char *k,int *out) {
    assert(n==&root);
    *out=!strcmp(k,"oplus,main_charger");
    return 0;
}
static int of_property_count_elems_of_size(struct device_node *n,const char *k,size_t s) {
    assert(s==sizeof(u32));
    return no_irqs && !strcmp(k,"virqs") ? -EINVAL : n->count;
}
#define of_property_read_u32_index(n,k,i,v) (*(v)=100,0)
static int of_property_read_u32_array(struct device_node *n,const char *k,u32 *data,int count) {
    assert(n && k && data && count>0);
    return ++reads==fail_read ? -EIO : 0;
}
static int call(struct oplus_chg_ic_dev *ic, int op) {
    assert(ic==&providers[0] || ic==&providers[1]);
    if (op==OPLUS_IC_FUNC_EXIT) exits++;
    return 0;
}
"""

TEST = r"""
#define RELEASE(c) do { \
    for (int i=0;i<(c).child_num;i++) { \
        deallocate((c).child_list[i].funcs); \
        deallocate((c).child_list[i].virqs); \
    } \
    deallocate((c).child_list); \
} while(0)
static void balanced(void) {
    assert(!root.refs && !selected.refs && !child[0].refs && !child[1].refs && !allocs);
}
int main(void) {
    struct device dev={.of_node=&root};
    struct oplus_virtual_buck_ic buck={.dev=&dev};
    struct oplus_virtual_gauge_ic gauge={.dev=&dev};
    struct oplus_chg_ic_dev b={.driver=&buck}, g={.driver=&gauge};
    child[0]=(struct device_node){"0",2,0};
    child[1]=(struct device_node){"1",2,0};
    selected.count=2;
    for (int i=0;i<953;i++) {
        root.count=1;
        ready=0;
        assert(oplus_chg_vb_init(&b)==-EAGAIN);
        root.count=2;
        ready=1;
        assert(oplus_chg_vg_init(&g)==-EAGAIN);
        assert(!buck.child_list && !gauge.child_list && !allocs);
    }
    printf("953 deferrals, virtual IC errors=%d, retained lookup references=%d\n",
           errors,child[0].refs+child[1].refs);
    assert(!errors && !buck.child_num && !gauge.child_num);
    balanced();
    ready=3;
    for (int mode=0;mode<2;mode++) {
        variant=mode;
        for (int kind=0;kind<2;kind++) {
            root.count=1+kind;
            for (int fault=1;fault<=1+root.count*2;fault++) {
                attempt=0; fail_alloc=fault;
                assert((kind ? oplus_chg_vg_init(&g) : oplus_chg_vb_init(&b))==-ENOMEM);
                assert(!buck.child_list && !gauge.child_list);
                balanced();
            }
            fail_alloc=0;
            for (int fault=1;fault<=root.count*2;fault++) {
                reads=0; fail_read=fault;
                assert((kind ? oplus_chg_vg_init(&g) : oplus_chg_vb_init(&b))==-EIO);
                balanced();
            }
            fail_read=0;
        }
    }
    root.count=1;
    for (irq_fail=1;irq_fail<=2;irq_fail++) {
        exits=0;
        assert(oplus_chg_vb_init(&b)==-EIO && exits==1 && !b.online);
        RELEASE(buck);
        balanced();
    }
    irq_fail=0;
    for (no_irqs=0;no_irqs<=1;no_irqs++) {
        b.online=g.online=0;
        root.count=1;
        assert(!oplus_chg_vb_init(&b) && b.online && buck.main_charger==1);
        assert(buck.child_num==1 && buck.child_list[0].current_ratio==100);
        root.count=2;
        assert(!oplus_chg_vg_init(&g) && g.online && gauge.child_num==2);
        RELEASE(buck); RELEASE(gauge);
        balanced();
    }
    puts("28 allocation/read failures, 2 CC setup failures, PM8550 and two gauges OK");
    return 0;
}
"""


def source():
    return (PRELUDE + "\n#define BIT(i) (1 << (i))\n" + STUBS +
            declaration(BUCK, "struct oplus_virtual_buck_child") +
            declaration(GAUGE, "struct oplus_virtual_gauge_child") +
            functions(IC, "of_get_oplus_chg_ic") +
            functions(BUCK, "oplus_vc_child_funcs_init", "oplus_vc_child_virqs_init",
                      "oplus_vc_child_init", "oplus_chg_vb_init") +
            functions(GAUGE, "oplus_chg_vg_child_funcs_init", "oplus_chg_vg_child_virqs_init",
                      "oplus_chg_vg_child_init", "oplus_chg_vg_init"))


class VirtualCharger(unittest.TestCase):
    def test_pmic_channel(self):
        self.assertIn("virtual IC errors=0, retained lookup references=0", check(source() + TEST))


if __name__ == "__main__":
    unittest.main()
