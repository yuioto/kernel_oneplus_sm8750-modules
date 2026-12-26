# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the Synaptics child and touch diagnostics on host provider stubs."""
import unittest

from test_charging import BASE
from test_hbp import LOCKS, run
from test_lpm import functions

HBP = BASE / "oplus/kernel/touchpanel/synaptics_hbp"
TOUCH = (HBP / "syna_tcm2.c").read_text()
HEALTH = (HBP / "touchpanel_healthinfo/touchpanel_healthinfo.c").read_text()
PANEL = LOCKS + r"""
struct drm_panel { int ready; };
struct device_node { int refs, index; };
static struct device_node display, fallback, nodes[4];
static struct drm_panel panels[4];
static int primary, count, missing, lookups;
static struct device_node *of_node_get(struct device_node *n) {
    if (n) ++n->refs;
    return n;
}
static void of_node_put(struct device_node *n) { assert(n && n->refs == 1); --n->refs; }
static struct device_node *of_find_node_by_name(void *from, const char *name) {
    assert(!from && !strcmp(name, "oplus,dsi-display-dev"));
    return primary ? of_node_get(&display) : NULL;
}
static int of_count_phandle_with_args(struct device_node *n, const char *name, void *arg) {
    assert(n->refs && n == (primary ? &display : &fallback));
    assert(!strcmp(name, primary ? "oplus,dsi-panel-primary" : "panel")); return count;
}
static struct device_node *of_parse_phandle(struct device_node *n, const char *key, int i) {
    assert(n->refs && i < count);
    if (missing & (1 << i)) return NULL;
    nodes[i].index = i; return of_node_get(&nodes[i]);
}
static struct drm_panel *of_drm_find_panel(struct device_node *n) {
    assert(n->refs); ++lookups;
    return panels[n->index].ready ? &panels[n->index] : ERR_PTR(-517);
}
"""
PANEL_TEST = r"""
int main(void) {
    int rounds = 0;
    assert(!syna_dev_get_panel(NULL));
    for (primary = 0; primary <= 1; ++primary) {
        for (count = -1; count <= 4; ++count) {
            for (missing = 0; missing < 16; ++missing) for (int ready = 0; ready < 16; ++ready) {
                struct drm_panel *first = NULL;
                int seen = 0;
                for (int i = 0; i < count; ++i) {
                    panels[i].ready = ready & (1 << i);
                    if (!first && !(missing & (1 << i))) {
                        ++seen;
                        if (panels[i].ready) first = &panels[i];
                    }
                }
                lookups = 0;
                assert(syna_dev_get_panel(&fallback) == first && lookups == seen);
                assert(!display.refs && !fallback.refs);
                for (int i = 0; i < 4; ++i) assert(!nodes[i].refs);
                ++rounds;
            }
        }
    }
    printf("touch panel=%d refs=0\n", rounds);
}
"""

CONNECT = LOCKS + r"""
#define PWR_OFF 0
#define PWR_ON 1
#define MODE_APPLICATION_FIRMWARE 10
#define FORCE_CONNECTION
#define STARTUP_REFLASH
#define INIT_DELAYED_WORK(w, fn) (*(w) = 1)
#define cancel_delayed_work_sync(w) do { assert(*(w)); *(w) = 0; } while (0)
struct syna_hw_bus_data { int wr_chunk_size, rd_chunk_size; };
struct syna_hw_interface {
    struct syna_hw_bus_data bdata_io;
    struct { int irq_id; } bdata_attn;
    struct { int reset_gpio; } bdata_rst;
    int (*ops_power_on)(struct syna_hw_interface *, bool);
    void (*ops_hw_reset)(struct syna_hw_interface *);
};
struct tcm_dev { int max_wr_size, max_rd_size; };
struct syna_tcm {
    struct syna_hw_interface *hw_if;
    struct tcm_dev *tcm_dev;
    int pwr_state, reflash_work;
    bool is_connected;
    void *reflash_workqueue;
    struct { int max_x, max_y, max_objects; } input_dev_params;
};
static int fault, powered, input, queues;
static int power(struct syna_hw_interface *hw, bool en) {
    assert(en != powered);
    if (en && fault == 1) return -517;
    if (!en) assert(!queues && !input && !hw->bdata_attn.irq_id);
    powered = en;
    return !en && fault == 7 ? -EBUSY : 0;
}
static int syna_tcm_detect_device(struct tcm_dev *dev) {
    assert(powered); return fault == 2 ? -EIO : MODE_APPLICATION_FIRMWARE;
}
static int syna_dev_set_up_app_fw(struct syna_tcm *t) { return 0; }
static int syna_dev_set_up_input_device(struct syna_tcm *t) {
    if (fault == 3) return -ENXIO;
    input = 1; return 0;
}
static void syna_dev_release_input_device(struct syna_tcm *t) { assert(input); input = 0; }
static void *create_singlethread_workqueue(const char *name) {
    if (fault == 4) return NULL;
    ++queues; return malloc(1);
}
static void destroy_workqueue(void *p) { assert(p && queues == 1); free(p); --queues; }
static int syna_dev_request_irq(struct syna_tcm *t) {
    assert(t->reflash_workqueue && t->reflash_work);
    if (fault == 5) return -EBUSY;
    t->hw_if->bdata_attn.irq_id = 7; return 0;
}
static void syna_dev_release_irq(struct syna_tcm *t) {
    assert(!t->reflash_work && !t->reflash_workqueue && t->hw_if->bdata_attn.irq_id == 7);
    t->hw_if->bdata_attn.irq_id = 0;
}
static int gpio_direction_output(int gpio, int value) { return fault == 6 ? -EIO : 0; }
"""

CONNECT_TEST = r"""
int main(void) {
    struct tcm_dev fw = {.max_wr_size = 20, .max_rd_size = 10};
    struct syna_hw_interface hw = {.ops_power_on = power};
    struct syna_tcm t = {.hw_if = &hw, .tcm_dev = &fw};
    int errors[] = {0, -517, -EIO, -ENXIO, -ENOMEM, -EBUSY, -EIO, -EBUSY};
    for (fault = 0; fault <= 7; ++fault) {
        int ret = syna_dev_connect(&t);
        if (fault && fault <= 5) {
            assert(ret == errors[fault]);
        } else {
            assert(!ret && powered && input && queues == 1 && t.is_connected && t.pwr_state == PWR_ON);
            assert(!syna_dev_connect(&t) && hw.bdata_io.wr_chunk_size == 20 && hw.bdata_io.rd_chunk_size == 10);
            assert(syna_dev_disconnect(&t) == errors[fault]);
        }
        assert(!syna_dev_disconnect(&t) && !t.reflash_workqueue && !t.is_connected && t.pwr_state == PWR_OFF);
        assert(!powered && !input && !queues && !hw.bdata_attn.irq_id);
    }
    puts("touch connect=8");
}
"""

HEALTH_STUBS = LOCKS + r"""
#define MAX_FINGER_NUM 10
#define MAX_DEVICE_VERSION_LENGTH 256
#define TX_NUM 17
#define RX_NUM 38
#define LONG_SWIPE_JUDGE_RATIO 1
#define SWIPE_BROKEN_JUDGE_RATIO 2
#define JUMPING_POINT_JUDGE_RATIO 3
#define VOLTAGE_STATE_DEFAULT 1
#define int_sqrt(v) (v)
#define reset_healthinfo_time_counter(t) (*(t) = 0)
#define guard(type) scoped
#define scoped(m) pthread_mutex_t *lock __attribute__((cleanup(unlock))) = (m); mutex_lock(lock)
static pthread_mutex_t syna_health_lock = PTHREAD_MUTEX_INITIALIZER;
static void unlock(pthread_mutex_t **p) { mutex_unlock(*p); }
typedef uint64_t u64;
struct device { int of_node; };
struct list_head { struct list_head *next, *prev; };
struct health_value_count { struct list_head head; void *value; };
#define list_empty(h) ((h)->next == (h))
#define list_entry container_of
#define INIT_LIST_HEAD(h) ((h)->next = (h)->prev = (h))
static void list_del(struct list_head *p) { p->prev->next = p->next; p->next->prev = p->prev; }
struct monitor_data {
    int max_finger_support, tx_num, rx_num, report_rate, report_rate_in_game;
    unsigned max_x, max_y, long_swipe_judge_distance, swipe_broken_judge_distance, jumping_point_judge_distance;
    bool health_monitor_support;
    char *fw_version;
    const char *tp_ic;
    struct list_head gesture_values_list, invalid_gesture_values_list, fp_area_rate_list, fd_values_list;
    struct list_head health_report_list, bus_errs_list, bus_errs_buff_list, alloc_err_funcs_list, fw_update_result_list;
    int32_t *jumping_point_delta_data, *stuck_point_delta_data, *jumping_points_count_array, *stuck_points_count_array;
    int32_t *lanscape_stuck_points_count_array, *broken_swipes_count_array;
    u64 *total_touch_time_in_game;
    int stat_time, max_resume_time, max_suspend_time, screenon_timer, total_screenon_time, total_touch_time;
    int max_holding_touch_time, max_touch_num, max_touch_num_in_game, click_count, swipe_count;
    int max_fw_update_time, min_alloc_err_size, max_alloc_err_size, max_jumping_times;
    struct { int count; } long_swipes;
    int smooth_level_chosen, sensitive_level_chosen, auto_test_failed_times, auto_test_total_times;
    int blackscreen_test_failed_times, blackscreen_test_total_times, avdd, vddi, pm_resume_count, pm_suspend_count;
    int bus_not_ready_early_event_count, bus_not_ready_event_count, bus_not_ready_notify_count;
    int bus_not_ready_off_early_event_count, bus_not_ready_off_event_count, bus_not_ready_tp_suspend_count;
    int irq_need_dev_resume_max_count, irq_need_dev_resume_all_count, irq_bus_not_ready_count;
};
static int fingers, tx = 17, rx = 38, step, fail, live;
static int of_property_read_u32(int n, const char *name, int *dest) {
    if (fingers == -1) return -ENOENT;
    *dest = fingers; return 0;
}
static int of_property_read_u32_array(int n, const char *name, int *a, int count) {
    assert(n == 1 && count == 2);
    if (strstr(name,"panel-coords")) { a[0]=0x4f00; a[1]=0xadc0; return 0; }
    if (strstr(name,"tx-rx-num")) { a[0]=tx; a[1]=rx; return 0; }
    return -EINVAL;
}
static int of_property_read_string(int n, const char *name, const char **s) { *s = "S3910"; return 0; }
static void *alloc(size_t size) {
    if (++step == fail) return NULL;
    ++live;
    return calloc(1,size);
}
#define tp_kzalloc(size,flags) alloc(size)
#define kfree(p) do { assert(p && live > 0); --live; free(p); } while (0)
static void tp_kfree(void **p) { if (*p) { kfree(*p); *p = NULL; } }
void tp_healthinfo_release(void *data);
"""
HEALTH_TEST = r"""
int main(void) {
    struct device d = {1};
    struct monitor_data m = {0};
    for (fingers = 1; fingers <= 10; ++fingers) {
        for (int test = 0; test <= 8; ++test) {
            step = 0; fail = test;
            int ret = tp_healthinfo_init(&d,&m);
            if (test) {
                assert(ret < 0 && !live);
                continue;
            }
            assert(!ret && live == 8 && m.max_finger_support == fingers && m.tx_num == 17 && m.rx_num == 38);
            assert(m.max_x == 0x4f00 && m.max_y == 0xadc0);
            m.health_monitor_support = true;
            for (int i = 0; i <= fingers; ++i) m.total_touch_time_in_game[i] = 10;
            for (int i = 0; i < 2; ++i) {
                struct health_value_count *vc = alloc(sizeof(*vc));
                vc->value = alloc(20);
                vc->head.next = vc->head.prev = &m.health_report_list;
                m.health_report_list.next = m.health_report_list.prev = &vc->head;
                if (!i) {
                    assert(!tp_healthinfo_clear(&m) && live == 8);
                    for (int j = 0; j <= fingers; ++j) assert(!m.total_touch_time_in_game[j]);
                }
            }
            tp_healthinfo_release(&m);
            tp_healthinfo_release(&m);
            assert(!live && !m.health_monitor_support);
        }
    }
    fail = 0;
    assert(tp_healthinfo_init(&d,&m) == -EINVAL && !live);
    fingers = -1;
    assert(!tp_healthinfo_init(&d,&m) && m.max_finger_support == 10);
    tp_healthinfo_release(&m);
    rx = 1;
    assert(tp_healthinfo_init(&d,&m) == -EINVAL && !live);
    rx = INT_MAX;
    assert(tp_healthinfo_init(&d,&m) == -EINVAL && !live);
    puts("touch monitor layouts=10 allocations=80");
}
"""


class HbpLifeTests(unittest.TestCase):
    def test_panel(self):
        self.assertEqual(run(PANEL + functions(TOUCH, "syna_dev_get_panel") + PANEL_TEST),
                         "touch panel=3072 refs=0")
        probe = functions(TOUCH, "syna_dev_probe")
        self.assertEqual(probe.count("syna_dev_get_panel("), 1)
        self.assertLess(probe.index("syna_dev_get_panel("), probe.index("syna_pal_mem_alloc("))

    def test_connect(self):
        self.assertEqual(run(CONNECT + functions(TOUCH, "syna_dev_connect", "syna_dev_disconnect")
                             + CONNECT_TEST), "touch connect=8")

    def test_monitor(self):
        code = functions(HEALTH, "clear_value_count_list", "clear_delta_data", "syna_clear_health_lists",
                         "tp_healthinfo_clear", "tp_healthinfo_init", "tp_healthinfo_release")
        self.assertEqual(run(HEALTH_STUBS + code + HEALTH_TEST), "touch monitor layouts=10 allocations=80")
