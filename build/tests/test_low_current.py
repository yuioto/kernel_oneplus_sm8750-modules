# SPDX-License-Identifier: GPL-2.0-only
"""Run the actual low-current full-charge strategy against all Hummer DT profiles."""
import os
import unittest

from test_charging import CHARGER, PRELUDE, check
from test_lpm import functions
from test_vooc_curves import boards

LCF = (CHARGER / "strategy/oplus_strategy_low_curr_full.c").read_text()
UFCS = (CHARGER / "oplus_chg_ufcs.c").read_text()


def profiles():
    entries = []
    for tree, master in boards():
        for node in (master + "/svooc_lcf_strategy", "/soc/oplus,ufcs_charge/ufcs_oplus_lcf_strategy",
                     "/soc/oplus,ufcs_charge/ufcs_third_lcf_strategy"):
            limits, kind = tree.props([(node, "oplus,temp_range"), (node, "oplus,temp_type")])
            child = node + "/strategy_temp_range_curves"
            tables = tree.props([(child, f"strategy_temp_range_t{i}") for i in range(len(limits) - 1)])
            rows = [f'{{{len(table)}, {{{", ".join(map(str, table))}}}}}' for table in tables]
            entries.append(f'{{{len(limits)}, {kind[0]}, {{{", ".join(map(str, limits))}}}, '
                           f'{{{", ".join(rows)}}}}}')
    return "static struct device_node profiles[] = {\n" + ",\n".join(entries) + "\n};\n"


STUBS = PRELUDE + r"""
#include <stdlib.h>
typedef uint32_t u32;
typedef int32_t s32;
#define ERR_PTR(v) ((void *)(intptr_t)(v))
#define IS_ERR(p) ((uintptr_t)(p) >= (uintptr_t)-4095)
#define chg_debug(...) ((void)0)
#define kzalloc(n,f) calloc(1,n)
#define kfree free
#define __free(t) __attribute__((cleanup(put_child)))
#define cmpxchg(p,o,n) __sync_val_compare_and_swap(p,o,n)
#define READ_ONCE(v) (v)
#define ENOTSUPP EOPNOTSUPP
enum { STRATEGY_USE_BATT_TEMP, STRATEGY_USE_SHELL_TEMP };
enum { COMM_ITEM_SHELL_TEMP, GAUGE_ITEM_TEMP, GAUGE_ITEM_VOL_MAX, GAUGE_ITEM_CURR };
struct oplus_chg_strategy { bool initialized; };
struct oplus_mms { int refs; };
static struct oplus_mms gauge, common;
static int temp, vbat, ibat, failure = -1, node_refs;
union mms_msg_data { int intval; };
static struct oplus_mms *oplus_mms_get_by_name(const char *name) {
    assert(!strcmp(name, "gauge") || !strcmp(name, "common"));
    struct oplus_mms *p = !strcmp(name,"gauge") ? &gauge : &common;
    p->refs++;
    return p;
}
static void oplus_mms_put(struct oplus_mms *p) { assert(p->refs-- > 0); }
static int oplus_mms_get_item_data(struct oplus_mms *p, int id, union mms_msg_data *v, bool update) {
    assert(!update && p->refs && (p == &common) == (id == COMM_ITEM_SHELL_TEMP));
    if (failure == id) return -EIO;
    v->intval = id == GAUGE_ITEM_CURR ? -ibat : id == GAUGE_ITEM_VOL_MAX ? vbat : temp;
    return 0;
}
struct curve { int length; u32 data[18]; };
struct device_node { int n, kind; u32 range[11]; struct curve curve[10]; };
static int no_child, read_error;
static void put_child(struct device_node **node) { if (*node) assert(node_refs-- > 0); }
static struct device_node *of_get_child_by_name(struct device_node *node, const char *name) {
    assert(!strcmp(name, "strategy_temp_range_curves"));
    if (no_child) return NULL;
    node_refs++;
    return node;
}
static int of_property_read_string(struct device_node *node, const char *key, const char **p) {
    assert(node && !strcmp(key, "oplus,gauge_topic_name") && p);
    return -EINVAL;
}
static int of_property_read_u32(struct device_node *node, const char *key, u32 *v) {
    if (strcmp(key, "oplus,temp_type")) return -EINVAL;
    *v = node->kind;
    return 0;
}
static int index_of(const char *name) {
    int index;
    assert(sscanf(name, "strategy_temp_range_t%d", &index) == 1 && index >= 0 && index < 10);
    return index;
}
static int of_property_count_u32_elems(struct device_node *node, const char *key) {
    if (!strcmp(key, "oplus,temp_range")) return node->n;
    return node->curve[index_of(key)].length;
}
#define of_property_count_elems_of_size(node,key,width) of_property_count_u32_elems(node,key)
static int of_property_read_u32_array(struct device_node *node, const char *key, u32 *out, int len) {
    if (read_error && !strcmp(key,"strategy_temp_range_t0")) return -EIO;
    assert(len > 0 && len <= 18 && len == of_property_count_u32_elems(node,key));
    memcpy(out, !strcmp(key,"oplus,temp_range") ? node->range : node->curve[index_of(key)].data, len * 4);
    return 0;
}
"""


def lcf_source():
    structs = LCF[LCF.index("#define LOW_CURR_FULL_SYS_MAX"):LCF.index("static bool lcf_get_topic")]
    source = LCF.replace("*\nlcf_strategy_alloc_by_node(", "*lcf_strategy_alloc_by_node(")
    return STUBS + structs + functions(
        source, "lcf_get_topic", "lcf_decode_curve", "lcf_read_curve", "lcf_strategy_get_temp",
        "lcf_strategy_get_vbat", "lcf_strategy_get_ibat", "lcf_get_temp_region",
        "lcf_strategy_alloc_by_node", "lcf_strategy_init", "lcf_strategy_release",
        "update_low_curr_temp_status", "__lcf_strategy_get_data", "lcf_strategy_get_data",
        "lcf_strategy_get_custom_data",
    ) + "\n"


BOARD_CHECK = r"""
int main(void) {
    int count = 0, rows = 0;
    for (size_t n = 0; n < ARRAY_SIZE(profiles); n++) {
        struct device_node *p = &profiles[n];
        struct oplus_chg_strategy *s = lcf_strategy_alloc_by_node(p);
        assert(!IS_ERR(s) && !node_refs);
        struct lcf_strategy *lcf = (void *)s;
        assert(lcf->temp_range.range_num == p->n);
        for (int i = 0; i < p->n - 1; i++) {
            struct low_curr_full_curves_temp_range *t = &lcf->curves_temp_range[i];
            assert(t->num && t->num * 3 == p->curve[i].length);
            temp = (int)p->range[i];
            assert(!lcf_strategy_init(s) && lcf->temp_range.status == i);
            for (int j = 0; j < t->num; j++) {
                const u32 *v = p->curve[i].data + 3 * j;
                assert(t->curves[j].iterm == v[0] && t->curves[j].vterm == v[1] && t->curves[j].exit == v[2]);
                ibat = v[0];
                vbat = v[1];
                int full;
                for (int k = 0; k < 7; k++) {
                    assert(!lcf_strategy_get_data(s, &full));
                    assert(full == (k == 6));
                }
                assert(lcf_strategy_get_custom_data(s, "alarm", &full) == -EINVAL);
                rows++;
            }
            temp = (int)p->range[i+1] - 1;
            assert(lcf_get_temp_region(lcf) == i);
            count++;
        }
        temp = (int)p->range[p->n - 1];
        assert(lcf_get_temp_region(lcf) == STRATEGY_TEMP_RANGE_INVALID);
        assert(!lcf_strategy_release(s));
        assert(!common.refs && !gauge.refs);
    }
    printf("%zu SVOOC and UFCS profiles, %d regions, %d rows, %d full-charge samples\n",
           ARRAY_SIZE(profiles), count, rows, rows * 7);
    return 0;
}
"""

EDGE_CHECK = r"""
int main(void) {
    struct device_node p = {3, 1, {0, 50, 100}, {{3, {400, 4500, 1}}, {3, {200, 4540, 1}}}};
    for (int i = -1; i < 25; i++) {
        p.curve[0].length = i;
        struct oplus_chg_strategy *s = lcf_strategy_alloc_by_node(&p);
        assert(!node_refs);
        if (i > 0 && i <= 18 && i % 3 == 0) {
            assert(!IS_ERR(s));
            assert(!lcf_strategy_release(s));
        } else assert(IS_ERR(s));
    }
    p.curve[0].length = 3;
    p.curve[0].data[2] = 2;
    assert(IS_ERR(lcf_strategy_alloc_by_node(&p)) && !node_refs);
    p.curve[0].data[2] = 1;
    read_error = 1;
    assert(IS_ERR(lcf_strategy_alloc_by_node(&p)) && !node_refs);
    read_error = 0;
    no_child = 1;
    assert(IS_ERR(lcf_strategy_alloc_by_node(&p)) && !node_refs);
    no_child = 0;
    p.range[2] = 49;
    assert(IS_ERR(lcf_strategy_alloc_by_node(&p)) && !node_refs);
    p.range[2] = 100;
    p.n = 1;
    assert(IS_ERR(lcf_strategy_alloc_by_node(&p)) && !node_refs);
    p.n = 3;
    struct oplus_chg_strategy *a = lcf_strategy_alloc_by_node(&p);
    p.kind = 0;
    struct oplus_chg_strategy *b = lcf_strategy_alloc_by_node(&p);
    struct lcf_strategy *x = (void *)a, *y = (void *)b;
    temp = 10;
    assert(!lcf_strategy_init(a) && !lcf_strategy_init(b));
    for (int i = 0; i < 256; i++) {
        int old = i % 2, next = 1 - old;
        temp = next * 50;
        update_low_curr_temp_status(x);
        update_low_curr_temp_status(y);
        assert(x->temp_range.status == old && y->temp_range.status == old);
        temp = old * 50;
        update_low_curr_temp_status(x);
        temp = next * 50;
        update_low_curr_temp_status(y);
        update_low_curr_temp_status(x);
        assert(x->temp_range.status == old && y->temp_range.status == next);
        update_low_curr_temp_status(x);
        assert(x->temp_range.status == next);
    }
    int full, alarm;
    x->alarm_offset = 25;
    temp = 10;
    ibat = 380;
    vbat = 4510;
    for (int k = 0; k < 14; k++) {
        assert(!lcf_strategy_get_data(a, &full));
        assert(!lcf_strategy_get_custom_data(a, "alarm", &alarm));
        assert(full == (k % 7 == 6) && full == alarm);
    }
    ibat = 420;
    for (int k = 0; k < 7; k++) {
        assert(!lcf_strategy_get_data(a, &full) && !full);
        assert(!lcf_strategy_get_custom_data(a, "alarm", &alarm) && alarm == (k == 6));
    }
    failure = GAUGE_ITEM_CURR;
    assert(lcf_strategy_get_data(a, &full) == -EIO && !full);
    assert(!lcf_strategy_release(a) && !lcf_strategy_release(b));
    assert(!node_refs && !common.refs && !gauge.refs);
    puts("LCF independent temperature and alarm state, invalid profiles and topic releases passed");
    return 0;
}
"""


class LowCurrentTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("TEST_DTB"), "set TEST_DTB to the merged DT directory")
    def test_profiles(self):
        check(lcf_source() + profiles() + BOARD_CHECK)

    def test_instances(self):
        check(lcf_source() + EDGE_CHECK)
