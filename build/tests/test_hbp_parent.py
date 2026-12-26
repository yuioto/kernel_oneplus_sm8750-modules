# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the HBP platform lifecycle and signal subscriptions with host providers."""
import unittest

from test_charging import check
from test_hbp import HBP, LOCKS
from test_lpm import functions

SOURCE = (HBP / "syna_tcm2.c").read_text()

PROBE = LOCKS + r"""
#define CONFIG_QCOM_PANEL_EVENT_NOTIFIER 1
#define CONFIG_REMOVE_OPLUS_FUNCTION
#define TCM_CONNECT_IN_PROBE
#define HAS_SYSFS_INTERFACE
#define KERNEL_VERSION(a, b, c) ((a)*10000+(b)*100+(c))
#define LINUX_VERSION_CODE KERNEL_VERSION(7,3,2)
#define EPROBE_DEFER 517
#define IS_REMOVE 5
#define PWR_OFF 0
#define RESP_IN_POLLING 0
#define kfree free
#define mutex_init(m) assert(++*(m) == 1)
#define mutex_destroy(m) assert(--*(m) == 0)
#define INIT_BUFFER(buf,x) mutex_init(&(buf).buf_mutex)
#define init_completion(m) mutex_init(m)
#define init_waitqueue_head(m) mutex_init(m)
#define wake_up_interruptible(m) assert(*(m) == 1)
#define spin_lock_init(m) mutex_init(m)
#define raw_spin_lock_init(m) mutex_init(m)
#define syna_pal_mutex_alloc mutex_init
#define syna_pal_mutex_free mutex_destroy
#define hrtimer_setup(m,...) mutex_init(m)
#define hrtimer_cancel(m) do { assert(!connected); mutex_destroy(m); } while (0)
#define INIT_WORK(m,fn) mutex_init(m)
#define cancel_work_sync(m) do { assert(!notifier); mutex_destroy(m); } while (0)
#define ATOMIC_SET(m,v) ((m)=0)
#define syna_tcm_enable_predict_reading(...) ((void)0)
#define tp_exception_report(...) ((void)0)
#define tp_healthinfo_report(...) assert(monitor)
#define reset_healthinfo_time_counter(n) (*(n)=0)
#define syna_tcm_sleep(dev,value) ((dev) ? 0 : -EINVAL)
#define platform_get_drvdata(d) ((d)->drv)
#define platform_set_drvdata(d,x) ((d)->drv = (x))
#define syna_dev_set_up_app_fw NULL
#define syna_dev_resume NULL
#define syna_dev_early_suspend NULL
typedef uint64_t u64;
struct syna_hw_interface { int live; };
struct drm_panel { int ready; };
struct device { struct device *parent; void *platform_data; };
struct platform_device { struct device dev; struct syna_tcm *drv; };
struct buffer { void *buf; int buf_mutex; };
struct syna_tcm_test { struct buffer report, test_resp, test_out; };
struct monitor { bool health_monitor_support; };
struct tcm_dev { struct monitor *monitor_data; };
struct syna_tcm {
    struct platform_device *pdev;
    struct tcm_dev *tcm_dev;
    struct syna_hw_interface *hw_if;
    struct syna_tcm_test *test_hcd;
    struct drm_panel *active_panel;
    struct buffer event_data;
    struct monitor monitor_data;
    struct { bool exception_upload_support; void *chip_data; } exception_data;
    struct { void *chip_test_ops; } com_test_data;
    struct { int work, task; void *workqueue; } helper;
    void *notifier_cookie, *speedup_resume_wq, *engineer_ops, *debug_info_ops;
    void *aging_test_ops, *userspace_app_info, *dev_set_up_app_fw, *dev_resume, *dev_suspend;
    int (*dev_connect)(struct syna_tcm *), (*dev_disconnect)(struct syna_tcm *);
    int tp_event_mutex, mutex, fw_complete, wait, signal_lock, timestamp_lock;
    int insert_timestamp_timer, report_complete, driver_current_state, pwr_state;
    int speed_up_work, probe_done, waiting_frame, use_short_frame_waiting, wait_for_ioctl_operation;
    bool has_custom_tp_config, startup_reflash_enabled, rst_on_resume_enabled, helper_enabled;
    bool irq_wake, lpwg_enabled, primary_timestamp_enabled, differ_read_every_frame;
    bool frame_over_cnt_report_en, health_monitor_support, exception_upload_support;
    bool is_connected, panel_notifier_registered;
};
static int syna_tcm_engineer_test_ops, syna_tcm_test_ops, syna_debug_proc_ops, aging_test_proc_ops;
enum error {
    OK, DEFER, PANEL_ACTION, INSTANCE, TEST, CORE, NO_CORE, HEALTH, DTS, DATA, PREPARE, WAKE, PROC,
    CONNECT, RESUME, HELPER, CALLBACK, NOTIFY, NO_COOKIE, CONTROLS, PUBLISH, END
};
static enum error fail;
static int ftm, instances, core, monitor, prepared, wake, proc, connected, queues;
static int notifier, cdev, stopped, irqs, helper_cb;
static struct drm_panel test_panel;
static struct syna_tcm_test *tests;
static int panel_refs;
static void (*panel_release)(void *);
#define syna_dev_get_panel(np) (fail == DEFER ? NULL : (++panel_refs, &test_panel))
static void drm_panel_put(void *p) {
    assert(p == &test_panel && !notifier && !--panel_refs);
}
static int devm_add_action_or_reset(struct device *dev, void (*fn)(void *), void *p) {
    assert(!panel_release && p == &test_panel);
    if (fail == PANEL_ACTION) { fn(p); return -ENOMEM; }
    panel_release = fn;
    return 0;
}
#define devm_kzalloc(dev,n,flags) (tests = fail == TEST ? NULL : calloc(1,n))
#define is_ftm_boot_mode(t) ftm
#define init_chip_dts(p,t) (fail == DTS ? -EINVAL : 0)
#define tp_paneldata_init(t) (fail == DATA ? -ENOMEM : 0)
#define syna_dev_release_irq(t) assert(--irqs == 0)
#define syna_tcm_set_reset_occurrence_callback(d,cb,t) set_callback(t)
#define panel_event_notifier_register(a,b,p,cb,t) register_panel(t)
static void *syna_pal_mem_alloc(size_t num, size_t size) {
    if (fail == INSTANCE) return NULL;
    assert(++instances == 1);
    return calloc(num, size);
}
static void syna_pal_mem_free(struct syna_tcm *t) {
    assert(!--instances && !wake && !connected && !prepared && !notifier && !core);
    assert(!t->mutex && !t->tp_event_mutex && !t->insert_timestamp_timer);
    free(t);
}
static int syna_tcm_allocate_device(struct tcm_dev **out, void *hw, int polling) {
    if (fail == CORE) return -EIO;
    if (fail == NO_CORE) return 0;
    *out = calloc(1,sizeof(**out));
    assert(++core == 1);
    return 0;
}
static void syna_tcm_remove_device(struct tcm_dev *d) {
    assert(!--core && !irqs && !connected && !prepared && !queues && !helper_cb);
    free(d);
}
static void syna_tcm_buf_init(struct buffer *b) { b->buf = malloc(32); }
static void syna_tcm_buf_release(struct buffer *b) { assert(b->buf); free(b->buf); }
static int tp_healthinfo_init(struct device *d, struct monitor *m) {
    if (fail == HEALTH) return -ENOMEM;
    assert(++monitor == 1); return 0;
}
static void tp_healthinfo_release(struct monitor *m) { assert(!--monitor); }
static int syna_cdev_prepare(struct syna_tcm *t) {
    assert(t->mutex && t->signal_lock && t->timestamp_lock && t->report_complete);
    if (fail == PREPARE) return -EBUSY;
    assert(++prepared == 1); return 0;
}
static int device_init_wakeup(struct device *d, bool on) {
    if (on && fail == WAKE) return -EIO;
    wake = on; return 0;
}
static int init_probe_status_proc(struct syna_tcm *t) {
    assert(prepared && wake && t->pdev->drv == t);
    assert(++proc == 1);
    return fail == PROC ? -ENOMEM : 0;
}
static int syna_dev_connect(struct syna_tcm *t) {
    assert(t->tcm_dev && t->report_complete && prepared && proc);
    if (fail == CONNECT) return -EIO;
    t->is_connected = true;
    t->test_hcd->report.buf = malloc(512);
    assert(++irqs == 1 && ++connected == 1);
    return 0;
}
static void *create_singlethread_workqueue(const char *name) {
    if (fail == (queues ? HELPER : RESUME)) return NULL;
    ++queues;
    return malloc(1);
}
static void destroy_workqueue(void *w) { assert(queues-- > 0); free(w); }
#ifdef ENABLE_HELPER
static int set_callback(struct syna_tcm *t) {
    if (t && fail == CALLBACK) return -EINVAL;
    helper_cb = !!t; return 0;
}
#endif
static void *register_panel(struct syna_tcm *t) {
    assert(t->speedup_resume_wq && t->speed_up_work && irqs && connected);
    if (fail == NOTIFY) return ERR_PTR(-EEXIST);
    if (fail == NO_COOKIE) return NULL;
    assert(++notifier == 1); return &test_panel;
}
static int init_touchpanel_proc(struct syna_tcm *t, struct platform_device *p) {
    assert(notifier && connected && p->drv == t);
    assert(++proc == 2); return fail == CONTROLS ? -ENODEV : 0;
}
static int syna_cdev_create_sysfs(struct syna_tcm *t, struct platform_device *p) {
    assert(proc == 2 && connected && prepared);
    if (fail == PUBLISH) return -ENOMEM;
    assert(++cdev == 1); return 0;
}
static void syna_cdev_stop(struct syna_tcm *t) {
    assert(t->driver_current_state == IS_REMOVE && !t->probe_done && core);
    if (cdev) assert(irqs && connected && t->pdev->drv == t);
    cdev = 0; stopped = 1;
}
static void remove_touchpanel_proc(struct syna_tcm *t) { assert(stopped); proc = 0; }
static void panel_event_notifier_unregister(void *cookie) {
    assert(stopped && cookie == &test_panel && !--notifier && queues);
}
static int syna_dev_disconnect(struct syna_tcm *t) {
    assert(stopped && !notifier && !proc && core && !t->speed_up_work);
    assert(t->pdev->drv == t && prepared && t->mutex && t->tp_event_mutex);
    assert(irqs == !ftm && !--connected);
    irqs = t->is_connected = 0;
    return 0;
}
static void syna_cdev_remove_sysfs(struct syna_tcm *t) {
    assert(stopped && core && !connected && !queues && !irqs);
    prepared = 0;
}
"""

PROBE_TEST = r"""
int main(void) {
    struct syna_hw_interface hw = {1};
    struct device parent = {};
    struct platform_device dev = {.dev = { &parent, &hw }};
    int total = 0;
    for (ftm = 0; ftm <= 1; ++ftm) {
        for (fail = OK; fail < END; ++fail) {
            if (ftm && fail > CONNECT) break;
#ifndef ENABLE_HELPER
            if (fail == HELPER || fail == CALLBACK) continue;
#endif
            stopped = 0;
            int ret = syna_dev_probe(&dev);
            ++total;
            if (fail == OK || fail == HEALTH) {
                assert(!ret && dev.drv && connected && prepared);
                assert(irqs == !ftm && cdev == !ftm && notifier == !ftm);
                assert(dev.drv->probe_done == !ftm);
                assert(monitor == (fail != HEALTH));
            } else {
                assert(ret < 0 && !dev.drv && !instances && !connected);
                if (fail == NOTIFY) assert(ret == -EEXIST);
                if (fail == NO_COOKIE) assert(ret == -ENODEV);
                if (fail == DEFER) assert(ret == -EPROBE_DEFER);
                if (fail == NO_CORE) assert(ret == -ENOMEM);
                if (fail == PREPARE) assert(ret == -EBUSY);
            }
            syna_dev_shutdown(&dev);
            syna_dev_remove(&dev);
            if (panel_release) {
                panel_release(&test_panel);
                panel_release = NULL;
            }
            assert(!panel_refs);
            assert(!instances && !dev.drv && !wake && !monitor && !core && !prepared);
            assert(!notifier && !cdev && !queues && !proc && !connected && !irqs);
            if (tests) {
                assert(!tests->report.buf_mutex && !tests->test_resp.buf_mutex && !tests->test_out.buf_mutex);
                free(tests);
                tests = NULL;
            }
        }
    }
    printf("HBP platform paths=%d\n", total);
    return 0;
}
"""


SIGNAL = LOCKS + r"""
#define TASK_COMM_LEN 16
#define IS_REMOVE 9
#define spin_lock_irqsave raw_spin_lock_irqsave
#define spin_unlock_irqrestore raw_spin_unlock_irqrestore
struct task_struct { const char *comm; atomic_int refs, deliveries; };
struct pid { atomic_int refs; struct task_struct *task; };
struct syna_tcm {
    struct pid *signal_pid;
    pthread_mutex_t signal_lock;
    int char_dev_ref_count, driver_current_state;
};
static struct task_struct daemon_task = {.comm="touchDaemon"}, other = {.comm="other"};
static struct pid first = {.task=&daemon_task}, second = {.task=&other};
static struct pid *current_pid = &first;
static struct pid *get_pid(struct pid *p) {
    if (p) assert(atomic_fetch_add(&p->refs, 1) >= 0);
    return p;
}
static struct pid *find_get_pid(pid_t nr) { return nr == 9 ? get_pid(current_pid) : NULL; }
static void put_pid(struct pid *p) {
    if (p) assert(atomic_fetch_sub(&p->refs, 1) > 0);
}
static struct task_struct *get_pid_task(struct pid *p, int type) {
    assert(atomic_load(&p->refs) > 0);
    if (p->task) assert(atomic_fetch_add(&p->task->refs, 1) >= 0);
    return p->task;
}
#define PIDTYPE_PID 1
#define get_task_comm(buf,t) strcpy(buf,(t)->comm)
static int send_sig(int nr, struct task_struct *t, int priv) {
    assert(t == &daemon_task && atomic_load(&t->refs) && nr == 1 && !priv);
    ++t->deliveries;
    return -ESRCH;
}
static void put_task_struct(struct task_struct *t) { assert(atomic_fetch_sub(&t->refs, 1) > 0); }
"""

SIGNAL_TEST = r"""
static void *emit(void *arg) {
    for (int n=0; n<4096; n++) syna_send_signal(arg,1);
    return NULL;
}
int main(void) {
    struct syna_tcm t = {.signal_lock=PTHREAD_MUTEX_INITIALIZER, .char_dev_ref_count=1};
    pthread_t thread;
    assert(syna_set_signal_pid(&t, -1) == -EINVAL);
    assert(!syna_set_signal_pid(&t,9) && first.refs == 1);
    assert(syna_set_signal_pid(&t,10) == -ESRCH && first.refs == 1);
    syna_send_signal(&t,1);
    assert(daemon_task.deliveries == 1 && first.refs == 1 && !daemon_task.refs);
    first.task = NULL;
    current_pid = &second;
    syna_send_signal(&t,1);
    assert(daemon_task.deliveries == 1 && !other.deliveries);
    assert(!syna_set_signal_pid(&t,9) && !first.refs && second.refs == 1);
    syna_send_signal(&t,1);
    assert(!other.refs && !other.deliveries);
    first.task = &daemon_task;
    current_pid = &first;
    assert(!syna_set_signal_pid(&t,9) && first.refs == 1 && !second.refs);
    t.char_dev_ref_count = 0;
    syna_send_signal(&t,1);
    t.char_dev_ref_count = 1;
    t.driver_current_state = IS_REMOVE;
    syna_send_signal(&t,1);
    assert(daemon_task.deliveries == 1);
    t.driver_current_state = 0;
    assert(!pthread_create(&thread, NULL, emit, &t));
    for (int i=0; i<4096; i++) assert(!syna_set_signal_pid(&t, i%2 ? 9 : 0));
    assert(!pthread_join(thread,NULL));
    t.driver_current_state = IS_REMOVE;
    assert(!syna_set_signal_pid(&t,0) && !syna_set_signal_pid(&t,0));
    assert(!first.refs && !second.refs && !daemon_task.refs && !other.refs);
    assert(!pthread_mutex_destroy(&t.signal_lock));
    puts("signal swaps=4096 references=0");
    return 0;
}
"""


class HbpParent(unittest.TestCase):
    def test_probe_cleanup(self):
        handles = functions(SOURCE, "syna_put_panel", "syna_register_panel_notifier", "syna_unregister_panel_notifier",
                            "syna_dev_teardown", "syna_dev_probe")
        begin = SOURCE.rindex("#if ", 0, SOURCE.index("static void syna_dev_remove("))
        remove = SOURCE[begin:SOURCE.index("\n}", begin) + 2]
        code = "\n".join([PROBE, handles, remove, functions(SOURCE, "syna_dev_shutdown"), PROBE_TEST])
        for args, total in (([], 33), (["-DENABLE_HELPER"], 35)):
            with self.subTest(args=args):
                self.assertEqual(check(code, "-pthread", "-Wno-unused-parameter", *args),
                                 f"HBP platform paths={total}")

    def test_signal_ownership(self):
        code = SIGNAL + functions(SOURCE, "syna_set_signal_pid", "syna_send_signal") + SIGNAL_TEST
        self.assertEqual(check(code, "-pthread", "-Wno-unused-parameter"), "signal swaps=4096 references=0")
