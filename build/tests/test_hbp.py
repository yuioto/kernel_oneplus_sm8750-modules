# SPDX-License-Identifier: GPL-2.0-only
"""Exercise Synaptics HBP probe, timestamp and resume paths with simulated providers."""
import unittest

from test_charging import BASE, PRELUDE, check
from test_lpm import functions

HBP = BASE / "oplus/kernel/touchpanel/synaptics_hbp"
TOUCH = (HBP / "syna_tcm2.c").read_text()
PROC = (HBP / "touchpanel_proc.c").read_text()

LOCKS = PRELUDE + r"""
#include <stdatomic.h>
#include <pthread.h>
#include <stddef.h>
#include <stdlib.h>
#include <sys/types.h>
#define LOGE(...) ((void)0)
#define LOGW(...) ((void)0)
#define LOGI(...) ((void)0)
#define LOGN(...) ((void)0)
#define LOGD(...) ((void)0)
#define TPD_INFO(...) ((void)0)
#define TP_INFO(...) ((void)0)
#define mutex_lock(m) assert(!pthread_mutex_lock(m))
#define mutex_unlock(m) assert(!pthread_mutex_unlock(m))
#define syna_pal_mutex_lock mutex_lock
#define syna_pal_mutex_unlock mutex_unlock
#define raw_spin_lock_irqsave(m,f) do { (f) = 1; mutex_lock(m); } while (0)
#define raw_spin_unlock_irqrestore(m,f) do { assert(f); mutex_unlock(m); } while (0)
#define container_of(p,t,m) ((t *)((char *)(p) - offsetof(t, m)))
#define IS_ERR(p) ((uintptr_t)(p) >= (uintptr_t)-4095)
#define IS_ERR_OR_NULL(p) (!(p) || IS_ERR(p))
#define PTR_ERR(p) ((long)(p))
#define ERR_PTR(e) ((void *)(intptr_t)(e))
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x,y) ((x) = (y))
"""

INPUT = LOCKS + r"""
#define TYPE_B_PROTOCOL
#define MAX_NUM_OBJECTS 10
#define TOUCH_INPUT_NAME "test"
#define TOUCH_INPUT_PHYS_PATH "/input"
#define SYNAPTICS_TCM_DRIVER_ID 1
#define SYNAPTICS_TCM_DRIVER_VERSION 2
#define IS_NOT_APP_FW_MODE(v) 0
#define input_mt_report_slot_state(...) ((void)0)
#define input_report_key(...) ((void)0)
#define input_sync(...) ((void)0)
#define input_mt_slot(d,i) assert(i < (d)->slots)
#define set_bit(...) ((void)0)
#define input_set_drvdata(d,t) assert((d) && (t))
#define input_set_capability(...) ((void)0)
#define input_set_abs_params(...) ((void)0)
#define INPUT_MT_DIRECT 1
#define IRQ_WAKE_THREAD 2
#define HRTIMER_MODE_REL 1
#define NSEC_PER_SEC 1000000000L
#define ns_to_ktime(n) (n)
#define ktime_get() 1
#define __user
#define PDE_DATA(f) (f)
#define file_inode(f) ((f)->tcm)
struct syna_tcm;
struct file { struct syna_tcm *tcm; };
struct tcm_dev { unsigned max_objects, max_x, max_y; };
struct platform_device { struct { void *parent; } dev; };
struct input_dev {
    const char *name, *phys;
    struct { int product, version; } id;
    struct { void *parent; } dev;
    unsigned slots;
    bool registered;
};
typedef int irqreturn_t;
enum hrtimer_restart { HRTIMER_NORESTART };
struct hrtimer { atomic_long delay; };
struct syna_tcm {
    struct platform_device *pdev;
    struct tcm_dev *tcm_dev;
    struct input_dev *input_dev;
    struct tcm_dev input_dev_params;
    pthread_mutex_t tp_event_mutex, mutex, timestamp_lock;
    struct hrtimer insert_timestamp_timer;
    int primary_timestamp_enabled;
};
static int fails, allocations, registrations, removals;
static atomic_int stamps;
static struct input_dev *input_allocate_device(void) {
    if (fails == 1) return NULL;
    ++allocations;
    return calloc(1, sizeof(struct input_dev));
}
static int input_mt_init_slots(struct input_dev *d, unsigned slots, int direct) {
    assert(slots > 0 && slots <= MAX_NUM_OBJECTS && direct == INPUT_MT_DIRECT);
    if (fails == 2) return -ENOMEM;
    d->slots = slots;
    return 0;
}
static int input_register_device(struct input_dev *d) {
    assert(!d->registered && d->slots);
    if (fails == 3) return -EBUSY;
    d->registered = true;
    ++registrations;
    return 0;
}
static void input_free_device(struct input_dev *d) {
    assert(!d->registered);
    free(d);
    --allocations;
}
static void input_unregister_device(struct input_dev *d) {
    assert(d->registered);
    d->registered = false;
    ++removals;
    input_free_device(d);
}
static void hrtimer_start(struct hrtimer *t, long delay, int flag) {
    assert(delay > 0 && flag == HRTIMER_MODE_REL);
    t->delay = delay;
}
static void hrtimer_cancel(struct hrtimer *t) { t->delay = 0; }
static void input_set_timestamp(struct input_dev *d, int time) {
    assert(d->registered && time == 1);
    ++stamps;
}
static int kstrtoint_from_user(const char *value, size_t count, int base, int *out) {
    assert(count == strlen(value) && base == 10);
    return sscanf(value,"%d",out) == 1 ? 0 : -EINVAL;
}
"""

INPUT_TEST = r"""
static void *irqs(void *arg) {
    struct syna_tcm *tcm = arg;
    for (int i = 0; i < 10000; ++i) {
        assert(tp_top_irq_thread_fn(1, tcm) == IRQ_WAKE_THREAD);
        set_insert_timestamp(&tcm->insert_timestamp_timer);
    }
    return NULL;
}
static void *switch_rate(void *arg) {
    struct file file = { arg };
    const char *rates[] = {"1", "0", "120", "480", "240"};
    for (int i = 0; i < 5000; ++i) {
        const char *s = rates[i % ARRAY_SIZE(rates)];
        assert(proc_primary_timestamp_write(&file, s, strlen(s), NULL) == (ssize_t)strlen(s));
    }
    return NULL;
}
int main(void) {
    struct tcm_dev fw = { 10, 1264, 2780 };
    struct platform_device pdev = {};
    struct syna_tcm t = { .tcm_dev = &fw, .pdev = &pdev,
        .mutex = PTHREAD_MUTEX_INITIALIZER, .tp_event_mutex = PTHREAD_MUTEX_INITIALIZER,
        .timestamp_lock = PTHREAD_MUTEX_INITIALIZER };
    struct file file = { &t };
    for (int f = 1; f <= 3; ++f) {
        ++fw.max_x;
        fails = f;
        assert(syna_dev_set_up_input_device(&t) == (f == 3 ? -EBUSY : -ENOMEM));
        assert(!t.input_dev && !allocations);
        fails = 0;
        assert(!syna_dev_set_up_input_device(&t) && t.input_dev && allocations == 1);
        assert(!syna_dev_set_up_input_device(&t) && registrations == f);
    }
    fw.max_objects = 11;
    assert(syna_dev_set_up_input_device(&t) == -EINVAL && t.input_dev->slots == 10);
    fw.max_objects = 0;
    assert(syna_dev_set_up_input_device(&t) == -EINVAL && t.input_dev->slots == 10);
    assert(proc_primary_timestamp_write(&file, "-1", 2, NULL) == -EINVAL);
    assert(proc_primary_timestamp_write(&file, "bad", 3, NULL) == -EINVAL);
    assert(proc_primary_timestamp_write(&file, "120", 3, NULL) == 3);
    tp_top_irq_thread_fn(1,&t);
    assert(t.insert_timestamp_timer.delay == NSEC_PER_SEC / 120 && stamps == 1);
    set_insert_timestamp(&t.insert_timestamp_timer);
    assert(stamps == 2);
    assert(proc_primary_timestamp_write(&file, "0", 1, NULL) == 1);
    assert(!t.insert_timestamp_timer.delay);
    tp_top_irq_thread_fn(1,&t);
    set_insert_timestamp(&t.insert_timestamp_timer);
    assert(stamps == 2);
    pthread_t a, b;
    assert(!pthread_create(&a, NULL, irqs, &t));
    assert(!pthread_create(&b, NULL, switch_rate, &t));
    for (unsigned i = 0; i < 2048; ++i) {
        fw.max_objects = 1 + i % 10;
        assert(!syna_dev_set_up_input_device(&t) && t.input_dev->slots == fw.max_objects);
    }
    assert(!pthread_join(a, NULL) && !pthread_join(b, NULL));
    syna_dev_release_input_device(&t);
    tp_top_irq_thread_fn(1,&t);
    assert(!allocations && !t.input_dev && !t.insert_timestamp_timer.delay);
    assert(removals == registrations && registrations == 2051);
    puts("touch swaps=2048 irqs=10000 rates=5000 retries=3");
}
"""


def run(code):
    return check(code, "-pthread", "-Wno-unused-parameter")


def input_source():
    return INPUT + functions(TOUCH, "syna_dev_free_input_events", "syna_dev_create_input_device",
                             "syna_dev_release_input_device", "syna_dev_check_input_params",
                             "syna_dev_set_up_input_device", "set_insert_timestamp",
                             "tp_top_irq_thread_fn") + functions(PROC, "proc_primary_timestamp_write") + INPUT_TEST


SPI = (HBP / "syna_tcm2_platform_spi.c").read_text()

PM = LOCKS + r"""
#define GESTURE_MODE_SWITCH_RETRY_TIMES 5
#define MAX_HEALTH_REPORT_LEN 50
#define DC_ENABLE_WAKEUP_GESTURE_MODE 9
#define RESP_IN_ATTN 1
#define devm_kzalloc(dev,n,gfp) calloc(1,n)
#define devm_kfree(dev,p) free(p)
#define tp_healthinfo_report(...) (++reports)
#define tp_exception_report(...) (++exceptions)
#define dev_get_drvdata(d) ((d)->tcm)
#define wake_up_interruptible(x) (++*(x))
#define tp_top_irq_thread_fn NULL
#define syna_dev_isr NULL
#define PLATFORM_DRIVER_NAME "HBP"
struct syna_hw_attn_data {
    int irq_id, irq_gpio, irq_flags;
    bool irq_enabled;
    pthread_mutex_t irq_en_mutex;
};
struct syna_hw_interface {
    struct syna_hw_attn_data bdata_attn;
    int (*ops_enable_irq)(struct syna_hw_interface *, bool);
};
struct tcm_dev { bool is_sleep; };
#define SUB_PWR_SUSPEND_DONE 2
struct syna_tcm {
    bool want;
    unsigned sub_pwr_state;
    struct syna_hw_interface *hw_if;
    bool bus_ready, lpwg_enabled, irq_wake, pm_irq_masked, health_monitor_support;
    struct { unsigned pm_suspend_count, pm_resume_count; } monitor_data;
    int wait;
    struct tcm_dev *tcm_dev;
};
struct device { struct syna_tcm *tcm; };
static void syna_dev_update_lpwg_status(struct syna_tcm *t) { t->lpwg_enabled = t->want; }
static int syna_tcm_sleep(struct tcm_dev *d, bool sleep) { d->is_sleep = sleep; return 0; }
static int depth, wake_depth, fail_wake, map_irq, fail_request, registered;
static int fail_set, fail_get, mismatch, writes, reports, exceptions;
static unsigned short gesture;
static int gpio_to_irq(int gpio) { assert(gpio == 162); return map_irq; }
static int request_threaded_irq(int id, void *top, void *irq, int flags, char *name, struct syna_tcm *t) {
    assert(id == 99 && flags == 0x2008 && t->bus_ready && !registered);
    if (fail_request) return -EBUSY;
    registered = 1;
    return 0;
}
static void free_irq(int id, struct syna_tcm *t) {
    assert(registered && !wake_depth && id == 99 && depth == 1);
    registered = depth = 0;
}
static int irq_set_irq_wake(int irq, int on) {
    assert(registered && irq == 99 && on != wake_depth);
    if (fail_wake) return -EIO;
    wake_depth = on; return 0;
}
static void disable_irq_nosync(int irq) { assert(registered && irq == 99 && depth < 2); ++depth; }
static void enable_irq(int irq) { assert(registered && irq == 99 && depth); --depth; }
static int syna_tcm_set_dynamic_config(void *dev, int id, int val, int mode) {
    assert(id == 9 && mode == 1);
    if (fail_set) return -EREMOTEIO;
    gesture = val; ++writes; return 0;
}
static int syna_tcm_get_dynamic_config(void *dev, int id, unsigned short *result, int mode) {
    assert(id == 9 && !mode);
    if (fail_get) return -ETIMEDOUT;
    *result = gesture ^ (mismatch > 0);
    if (mismatch) --mismatch;
    return 0;
}
"""
PM_TEST = r"""
static void *cycle(void *arg) {
    struct device *d = arg;
    for (int i = 0; i < 4096; ++i) {
        assert(!syna_spi_suspend(d));
        assert(!syna_spi_resume(d));
    }
    return NULL;
}
static void *daemon_toggle(void *arg) {
    for (int i = 0; i < 4096; ++i) {
        assert(!syna_spi_enable_irq(arg,false));
        assert(!syna_spi_enable_irq(arg,true));
    }
    return NULL;
}
int main(void) {
    struct syna_hw_interface hw = {
        .bdata_attn = {.irq_gpio = 162, .irq_flags = 0x2008, .irq_en_mutex = PTHREAD_MUTEX_INITIALIZER},
        .ops_enable_irq = syna_spi_enable_irq,
    };
    struct tcm_dev fw = {0};
    struct syna_tcm t = {.hw_if = &hw, .health_monitor_support = true, .tcm_dev = &fw};
    struct device dev = {&t};
    assert(!syna_spi_suspend(&dev) && !syna_spi_resume(&dev) && !t.wait);
    map_irq = -517;
    assert(syna_dev_request_irq(&t) == -517 && !hw.bdata_attn.irq_id);
    map_irq = 0;
    assert(syna_dev_request_irq(&t) == -EINVAL && !hw.bdata_attn.irq_id);
    map_irq = 99; fail_request = 1;
    assert(syna_dev_request_irq(&t) == -EBUSY && !hw.bdata_attn.irq_id && !t.bus_ready);
    fail_request = 0;
    assert(!syna_dev_request_irq(&t) && registered && t.bus_ready);

    for (int i = 0; i < 32; ++i) {
        bool initial = i & 1, want = i & 2, changed = i & 4, final = i & 8;
        if (i & 16) assert(!syna_dev_set_irq_wake(&t,true));
        syna_spi_enable_irq(&hw, initial);
        t.lpwg_enabled = want;
        int before = t.wait;
        assert(!syna_spi_suspend(&dev) && !t.bus_ready && wake_depth == want);
        assert(depth == (!initial + (!want && initial)));
        t.lpwg_enabled = changed;
        syna_spi_enable_irq(&hw, final);
        assert(!syna_spi_resume(&dev) && t.bus_ready && !wake_depth && t.wait == before + 1);
        assert(!t.pm_irq_masked && !t.irq_wake && depth == !final && hw.bdata_attn.irq_enabled == final);
    }
    assert(t.monitor_data.pm_suspend_count == 32 && t.monitor_data.pm_resume_count == 32);
    t.lpwg_enabled = true;
    fail_wake = 1;
    assert(syna_spi_suspend(&dev) == -EIO && !t.irq_wake && !wake_depth && t.bus_ready && t.wait == 33);
    fail_wake = 0;
    assert(!syna_spi_suspend(&dev) && t.irq_wake && wake_depth);
    fail_wake = 1;
    assert(syna_spi_resume(&dev) == -EIO && t.irq_wake && wake_depth && t.bus_ready && t.wait == 34);
    fail_wake = 0;
    assert(!syna_spi_resume(&dev) && !wake_depth && !t.irq_wake);
    fail_set = 1;
    assert(syna_dev_enable_lowpwr_gesture(&t,true) == -EREMOTEIO && !wake_depth);
    fail_set = 0; fail_get = 1;
    assert(syna_dev_enable_lowpwr_gesture(&t,true) == -ETIMEDOUT && !wake_depth);
    fail_get = writes = 0; mismatch = 6;
    assert(syna_dev_enable_lowpwr_gesture(&t,true) == -EIO && !wake_depth);
    assert(writes == 6 && reports == 1 && exceptions == 1);
    fail_wake = 1;
    assert(syna_dev_enable_lowpwr_gesture(&t,true) == -EIO && !wake_depth && !t.irq_wake);
    fail_wake = writes = 0; mismatch = 5;
    assert(!syna_dev_enable_lowpwr_gesture(&t,true) && wake_depth && writes == 6 && reports == 2);
    assert(!syna_dev_enable_lowpwr_gesture(&t,true) && wake_depth == 1);
    t.lpwg_enabled = false;
    assert(!syna_dev_enable_lowpwr_gesture(&t,false) && !wake_depth && !gesture);
    t.sub_pwr_state = SUB_PWR_SUSPEND_DONE;
    t.want = true;
    syna_dev_update_lpwg_mode(&t);
    assert(t.irq_wake && !fw.is_sleep && !depth);
    t.want = false;
    syna_dev_update_lpwg_mode(&t);
    assert(!t.irq_wake && fw.is_sleep && depth == 1);
    t.want = true;
    syna_dev_update_lpwg_mode(&t);
    assert(t.irq_wake && !fw.is_sleep && !depth);
    t.lpwg_enabled = false;
    pthread_t a,b;
    assert(!pthread_create(&a,NULL,cycle,&dev));
    assert(!pthread_create(&b,NULL,daemon_toggle,&hw));
    assert(!pthread_join(a,NULL) && !pthread_join(b,NULL));
    assert(!depth && !wake_depth && t.bus_ready && hw.bdata_attn.irq_enabled);
    assert(!syna_dev_set_irq_wake(&t,true));
    syna_dev_release_irq(&t);
    syna_dev_release_irq(&t);
    assert(!registered && !t.irq_wake && !hw.bdata_attn.irq_id && !hw.bdata_attn.irq_enabled);
    puts("touch pm=32 irq=4096 daemon=4096 retries=5");
}
"""


def pm_source():
    return PM + functions(SPI, "syna_spi_enable_irq") + "\n" + functions(
        TOUCH, "syna_dev_set_irq_wake", "syna_dev_pm_mask_irq",
        "syna_dev_enable_lowpwr_gesture", "syna_dev_request_irq", "syna_dev_release_irq",
        "syna_spi_suspend", "syna_spi_resume") + "\n" + functions(PROC, "syna_dev_update_lpwg_mode") + PM_TEST


class TouchTests(unittest.TestCase):
    def test_input(self):
        self.assertEqual(run(input_source()), "touch swaps=2048 irqs=10000 rates=5000 retries=3")

    def test_pm(self):
        self.assertEqual(run(pm_source()), "touch pm=32 irq=4096 daemon=4096 retries=5")
