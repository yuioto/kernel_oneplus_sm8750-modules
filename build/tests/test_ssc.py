# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the display backlight sensor bridge with a delayed panel provider."""
import unittest

from test_charging import BASE, PRELUDE, check
from test_lpm import functions

SSC = (BASE / "oplus/sensor/kernel/qcom/sensor/oplus_ssc_interact/oplus_ssc_interact.c").read_text()

MODEL = PRELUDE + r"""
#include <stddef.h>
#include <stdlib.h>
#define __init
#define __exit
#define CONFIG_OPLUS_SENSOR_DRM_PANEL_NOTIFY 1
#define pr_info(...) ((void)0)
#define pr_debug(...) ((void)0)
#define pr_err(...) ((void)0)
#define IS_ERR(p) ((uintptr_t)(p) >= (uintptr_t)-4095)
#define IS_ERR_OR_NULL(p) (!(p) || IS_ERR(p))
#define container_of(p,t,m) ((t *)((char *)(p) - offsetof(t, m)))
#define to_delayed_work(w) container_of(w, struct delayed_work, work)
#define msecs_to_jiffies(t) (t)
#define BRL_MAX_LEN 7
#define U16_MAX UINT16_MAX
typedef uint32_t u32;
struct work_struct { int dummy; };
struct delayed_work { struct work_struct work; bool armed; };
struct device_node { const char *name; int refs; };
static struct device_node devices[] = {
    { "oplus,dsi-display-dev", 0 }, { "primary", 0 }, { "secondary", 0 },
    { "ssc_interactive", 0 }, { "primary_lb_brl_info", 0 }, { "fallback", 0 }
};
struct device { struct device_node *of_node; };
static struct device devs[] = { {&devices[1]}, {&devices[2]} };
struct drm_panel { unsigned id; struct device *dev; };
static struct drm_panel panels[] = { {0, &devs[0]}, {1, &devs[1]} };
static u32 threshold;
enum panel_event_notifier_tag {
    PANEL_EVENT_NOTIFICATION_NONE, PANEL_EVENT_NOTIFICATION_PRIMARY,
    PANEL_EVENT_NOTIFICATION_SECONDARY, PANEL_EVENT_NOTIFICATION_MAX
};
enum { PANEL_EVENT_NOTIFIER_CLIENT_PRIMARY_BACKLIGHT, PANEL_EVENT_NOTIFIER_CLIENT_SECONDARY_BACKLIGHT };
struct br_level_info {
    u32 pri_brl_num, pri_brl_thrd[BRL_MAX_LEN], pri_brl_l2h_thrd;
    u32 secd_brl_num, secd_brl_thrd[BRL_MAX_LEN], secd_brl_l2h_thrd;
};
struct miscdevice { int minor; const char *name; void *fops, *groups; bool registered; };
struct ssc_interactive {
    bool notify_work_regiseted, notify_work_regiseted_second, is_fold_dev, receive_screenshot_info;
    bool sup_power_fb, report_blank_mode, need_lb_algo;
    int sup_hbm_mode, notify_work_retry;
    u32 primary_dc_threshold;
    struct delayed_work regiseter_lcd_notify_work;
    struct drm_panel *active_panel, *active_panel_second;
    void *notifier_cookie, *notifier_cookie_second;
    struct br_level_info brl_info;
    struct miscdevice mdev, screenshot_info_dev;
    int fifo, fifo_lock, rw_lock, wq;
};
static struct ssc_interactive *g_ssc_cxt;
static int panel_refs[2];
static int ready[2], calls[2], failures[2], scheduled, registered[2], rounds;
static bool fold, needs = true;
static struct device_node *take(struct device_node *n) { n->refs++; return n; }
static void of_node_put(struct device_node *n) { if (n) assert(--n->refs >= 0); }
static struct device_node *of_find_node_by_name(void *unused, const char *name) {
    assert(!unused);
    return take(&devices[!strcmp(name,"ssc_interactive") ? 3 : 0]);
}
static int of_count_phandle_with_args(struct device_node *n, const char *p, void *unused) {
    assert(n == devices && !unused && strstr(p, "oplus,dsi-panel-"));
    return 1;
}
static struct device_node *of_parse_phandle(struct device_node *n, const char *p, int i) {
    assert(n == devices && i == 0);
    return take(&devices[strstr(p, "secondary") ? 2 : 1]);
}
static struct drm_panel *of_drm_find_panel(struct device_node *node) {
    int i = (int)(node - devices) - 1;
    assert(i == 0 || i == 1);
    return ready[i] <= rounds ? (++panel_refs[i], &panels[i]) : (void *)(intptr_t)-EAGAIN;
}
static void drm_panel_put(struct drm_panel *p) {
    if (p) assert(--panel_refs[p->id] >= 0);
}
static void lcdinfo_callback(void) {}
static void *panel_event_notifier_register(int tag, int id, struct drm_panel *panel,
                                           void (*cb)(void), void *data) {
    assert(tag == id + 1 && panel == &panels[id] && cb == lcdinfo_callback && !data);
    ++calls[id];
    if (registered[id] || calls[id] <= failures[id]) return (void *)(intptr_t)-EEXIST;
    registered[id] = 1;
    return &registered[id];
}
static void schedule_delayed_work(struct delayed_work *d, int ms) {
    assert(!d->armed && (ms == 1000 || ms == 2500));
    d->armed = true;
    ++scheduled;
}
"""

INIT = r"""
static void panel_event_notifier_unregister(void *p) {
    assert(p == &registered[0] || p == &registered[1]);
    assert(*(int *)p == 1);
    *(int *)p = 0;
}
#define of_node_name_eq(n,p) (!strcmp((n)->name,(p)))
#define for_each_child_of_node(n,c) for ((c) = &devices[4]; (c); (c) = NULL)
#define of_find_node_with_property(p,n) take(&devices[5])
#define of_property_read_bool(n,p) (!strcmp(p,"is-folding-device") ? fold : \
    !strcmp(p,"sup-power-fb") ? needs : true)
static u32 levels[] = {1, 3, 5, 7, 9, 11, 13}, count = 1, entries = 1, limit = 1;
static int read_u32(struct device_node *n, const char *p, u32 *out) {
    assert(n);
    if (!strcmp(p, "oplus,dsi-dc-backlight-threshold")) {
        assert(n == &devices[1] && !fold && needs);
        if (!threshold) return -EINVAL;
        *out = threshold;
        return 0;
    }
    if (!strcmp(p,"brl_thrd_num")) *out=count;
    else if (!strcmp(p,"brl_l2h_thrd")) *out=limit;
    else if (!strcmp(p,"need_lb_algo")) *out=needs;
    else *out=1;
    return 0;
}
#define of_property_read_u32(n,p,o) read_u32(n,p,(u32 *)(o))
static int of_property_read_u32_array(struct device_node *n,const char *p,u32 *out,u32 size) {
    assert(n && !strcmp(p,"brl_thrd") && size <= BRL_MAX_LEN);
    if (entries < size) return -EINVAL;
    memcpy(out,levels,size*sizeof(*out));
    return 0;
}
#define INIT_DELAYED_WORK(d,cb) ((d)->armed = false)
#define cancel_delayed_work_sync(d) ((d)->armed = false)
#define MISC_DYNAMIC_MINOR 255
#define FIFO_SIZE 64
#define GFP_KERNEL 0
#define init_waitqueue_head(w) (*(w)=0)
#define spin_lock_init(l) (*(l)=0)
static int failure, active_devs, fifos, under_mdevice_fops, groups;
#if CONFIG_OPLUS_SENSOR_USE_SCREENSHOT_INFO
static int screenshot_info_device_fops;
#endif
#define ssc_interactive_groups (&groups)
#define kzalloc(n,f) (failure == 1 ? NULL : calloc(1,n))
#define kfree(v) free(v)
#define kfifo_alloc(q,n,f) (failure == 2 ? -ENOMEM : (++fifos, 0))
#define kfifo_free(q) (--fifos)
static int misc_register(struct miscdevice *d) {
    assert(!d->registered && g_ssc_cxt && fifos == 1);
    if (active_devs == 0) assert(d->groups == ssc_interactive_groups);
    if (failure == 3 + active_devs) return -EBUSY;
    d->registered = true;
    ++active_devs;
    return 0;
}
static void misc_deregister(struct miscdevice *d) {
    assert(d->registered);
    d->registered = false;
    --active_devs;
}
"""

WORKER = r"""
static void tick(void) {
    struct delayed_work *work = &g_ssc_cxt->regiseter_lcd_notify_work;
    assert(work->armed);
    work->armed = false;
    ++rounds;
    ssc_regiseter_lcd_notify_work(&work->work);
}
"""
TEST = r"""
static void clean(void) {
    assert(!panel_refs[0] && !panel_refs[1]);
    assert(!g_ssc_cxt && !active_devs && !fifos && !registered[0] && !registered[1]);
    for (unsigned i = 0; i < ARRAY_SIZE(devices); ++i) assert(!devices[i].refs);
}
int main(void) {
    for (failure = 1; failure <= 3 + CONFIG_OPLUS_SENSOR_USE_SCREENSHOT_INFO; ++failure) {
        assert(ssc_interactive_init() == (failure <= 2 ? -ENOMEM : -EBUSY));
        assert(!scheduled);
        clean();
    }
    failure = 0;
    needs = false;
    assert(!ssc_interactive_init() && !scheduled);
    ssc_interactive_exit();
    clean();
    needs = true;
    assert(!ssc_interactive_init() && scheduled == 1);
    ssc_interactive_exit();
    clean();

    ready[0] = 0;
    failures[0] = 1;
    threshold = 1960;
    assert(!ssc_interactive_init());
    tick();
    assert(!registered[0] && g_ssc_cxt->primary_dc_threshold == threshold);
    threshold = 0;
    tick();
    assert(registered[0] && !g_ssc_cxt->primary_dc_threshold);
    ssc_interactive_exit();
    clean();

    threshold = 1960;
    int total = 0;
    for (int dual = 0; dual < 2; ++dual)
    for (int primary = 1; primary <= 13; ++primary)
    for (int secondary = 1; secondary <= (dual ? 13 : 1); ++secondary)
    for (int transient = 0; transient < 4; ++transient) {
        scheduled = rounds = calls[0] = calls[1] = 0;
        fold = dual;
        ready[0] = primary;
        ready[1] = secondary;
        failures[0] = transient & 1;
        failures[1] = transient >> 1;
        assert(!ssc_interactive_init());
        while (g_ssc_cxt->regiseter_lcd_notify_work.armed) {
            assert(rounds < 11);
            tick();
        }
        if (registered[0]) assert(g_ssc_cxt->primary_dc_threshold == (dual ? 0 : threshold));
        int last = primary + failures[0];
        if (dual && secondary + failures[1] > last) last = secondary + failures[1];
        assert(rounds == (last <= 11 ? last : 11) && scheduled == rounds);
        for (int i = 0; i < 2; ++i) {
            int attempts = (i > dual || ready[i] > 11) ? 0 : 12 - ready[i];
            int max = failures[i] + 1;
            assert(calls[i] == (attempts < max ? attempts : max));
            assert(registered[i] == (attempts >= max));
        }
        ssc_interactive_exit();
        clean();
        ++total;
    }
    printf("panels=%d ", total);
    struct ssc_interactive config = { .is_fold_dev = true };
    for (int side = 0; side < 2; ++side) {
        struct device_node node = { side ? "secondary_lb_brl_info" : "primary_lb_brl_info", 0 };
        u32 *n = side ? &config.brl_info.secd_brl_num : &config.brl_info.pri_brl_num;
        u32 *max = side ? &config.brl_info.secd_brl_l2h_thrd : &config.brl_info.pri_brl_l2h_thrd;
        for (count = 0; count <= 8; ++count)
        for (entries = 0; entries <= 7; ++entries) {
            parse_br_level_info_dts(&config, &node);
            assert(*n == (entries >= count ? count : 0));
            if (*n) assert(*max == levels[count - 1]);
        }
        count = entries = 3;
        u32 bad[] = {0, 1, 6, UINT16_MAX, UINT32_MAX};
        for (unsigned i = 0; i < ARRAY_SIZE(bad); i++) {
            levels[1] = bad[i];
            parse_br_level_info_dts(&config, &node);
            assert(!*n);
        }
        levels[1] = 3;
    }
    puts("curves=154");
}
"""


def ssc_source(text):
    return (MODEL + INIT + functions(text, "ssc_register_backlight", "ssc_regiseter_lcd_notify_work",
                                    "parse_br_level_info_dts", "ssc_interactive_init",
                                    "ssc_interactive_exit") + WORKER + TEST)


FIFO = PRELUDE + r"""
#include <stdatomic.h>
#include <stddef.h>
#include <sys/types.h>
#include <pthread.h>
#define __user
#define pr_err(...) ((void)0)
#define FRAMES 4096
struct file { int unused; };
struct fifo_frame { uint8_t type; uint16_t data; };
struct fifo { unsigned next, count; };
struct ssc_interactive {
    struct fifo fifo;
    pthread_mutex_t fifo_lock;
};
static struct ssc_interactive bridge = { .fifo_lock = PTHREAD_MUTEX_INITIALIZER };
static struct ssc_interactive *g_ssc_cxt = &bridge;
static bool dequeue(struct fifo *f, struct fifo_frame *out, int n, pthread_mutex_t *lock) {
    assert(n == 1);
    assert(!pthread_mutex_lock(lock));
    bool valid = f->next < f->count;
    if (valid) *out = (struct fifo_frame){ 1, f->next++ };
    assert(!pthread_mutex_unlock(lock));
    return valid;
}
#define kfifo_out_spinlocked dequeue
static _Thread_local int copies;
static _Thread_local int fail_at;
static int copy_to_user(char *buf, struct fifo_frame *out, size_t n) {
    if (++copies == fail_at) return 1;
    memcpy(buf, out, n);
    return 0;
}
"""
FIFO_TEST = r"""
static atomic_int seen[FRAMES];
static void *read_events(void *unused) {
    struct fifo_frame events[7];
    loff_t pos = 0;
    ssize_t got;
    (void)unused;
    while ((got = ssc_interactive_read(NULL, (char *)events, sizeof(events), &pos))) {
        assert(got > 0 && got % sizeof(*events) == 0);
        for (unsigned i = 0; i < (unsigned)got / sizeof(*events); i++) {
            assert(events[i].type == 1 && events[i].data < FRAMES);
            assert(atomic_fetch_add(&seen[events[i].data], 1) == 0);
        }
    }
    return NULL;
}
int main(void) {
    struct fifo_frame frames[4];
    loff_t pos = 0;
    bridge.fifo.count = 6;
    assert(!ssc_interactive_read(NULL, (char *)frames, 0, &pos));
    assert(ssc_interactive_read(NULL, (char *)frames, 1, &pos) == -EINVAL);
    fail_at = 1;
    assert(ssc_interactive_read(NULL, (char *)frames, sizeof(frames), &pos) == -EFAULT);
    fail_at = 4;
    assert(ssc_interactive_read(NULL, (char *)frames, sizeof(frames), &pos) == 2 * sizeof(*frames));
    assert(pos == (loff_t)(2 * sizeof(*frames)) && frames[1].data == 2);
    bridge.fifo = (struct fifo){0, FRAMES};
    pthread_t workers[4];
    for (unsigned i = 0; i < ARRAY_SIZE(workers); i++)
        assert(!pthread_create(&workers[i], NULL, read_events, NULL));
    for (unsigned i = 0; i < ARRAY_SIZE(workers); i++) assert(!pthread_join(workers[i], NULL));
    for (unsigned i = 0; i < FRAMES; i++) assert(atomic_load(&seen[i]) == 1);
    puts("sensor readers=4 frames=4096");
}
"""


LEVELS = PRELUDE + r"""
#include <pthread.h>
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
#define pr_info(...) ((void)0)
#define pr_err(...) ((void)0)
#define pr_err_ratelimited(...) ((void)0)
#define HBM_MODE_LONG_INTE 1
#define CONFIG_OPLUS_SENSOR_DRM_PANEL_NOTIFY 1
#define CONFIG_OPLUS_SENSOR_USE_SCREENSHOT_INFO 0
#define CONFIG_OPLUS_SENSOR_DRM_PANEL_ADFR_MIN_FPS 0
#define CONFIG_OPLUS_SENSOR_FB_QC 0
#define pr_debug(...) ((void)0)
#define HBM_MODE_SHORT_INTE 2
enum { SCREEN_INIT, SCREEN_ON, SCREEN_OFF, SCREEN_LP };
#define ssc_interactive_set_pulse_mode(x) ((void)0)
enum panel_event_notifier_tag {
    PANEL_EVENT_NOTIFICATION_NONE, PANEL_EVENT_NOTIFICATION_PRIMARY,
    PANEL_EVENT_NOTIFICATION_SECONDARY, PANEL_EVENT_NOTIFICATION_MAX
};
enum { LCM_DC_MODE_TYPE = 1, LCM_BRIGHTNESS_TYPE, LCM_PWM_TURBO_TYPE,
       LCM_HBM_LONG_INTE_TYPE, LCM_HBM_SHORT_INTE_TYPE,
       LCM_BLANK_MODE_TYPE, LCM_BLANK_MODE_TYPE_SEC };
enum { DRM_PANEL_EVENT_BACKLIGHT, DRM_PANEL_EVENT_DC_MODE, DRM_PANEL_EVENT_PWM_TURBO,
       DRM_PANEL_EVENT_HBM_STATE, DRM_PANEL_EVENT_UNBLANK, DRM_PANEL_EVENT_BLANK,
       DRM_PANEL_EVENT_BLANK_LP, DRM_PANEL_EVENT_PULSE_MODE };
struct panel_event_notification { int notif_type; struct { u32 data; } notif_data; };
struct fifo_frame { uint8_t type; uint16_t data; };
struct ssc_interactive {
    bool need_lb_algo, report_blank_mode, pwm_turbo_on, is_fold_dev;
    bool dc_pending, brightness_pending;
    int hbm_on, sup_hbm_mode, fifo, wq;
    uint16_t last_primary_bri, last_second_bri;
    u32 primary_dc_threshold;
    struct { uint16_t dc_mode, brightness, primary_blank_mode, secondary_blank_mode; } a_info;
    struct { u32 pri_brl_num, pri_brl_thrd[2], pri_brl_l2h_thrd,
                 secd_brl_num, secd_brl_thrd[2], secd_brl_l2h_thrd; } brl_info;
    pthread_mutex_t rw_lock, fifo_lock;
};
static struct ssc_interactive bridge = {
    .rw_lock = PTHREAD_MUTEX_INITIALIZER, .fifo_lock = PTHREAD_MUTEX_INITIALIZER,
    .need_lb_algo = true, .primary_dc_threshold = 1960,
    .brl_info = { .pri_brl_num = 1, .pri_brl_thrd = {1}, .pri_brl_l2h_thrd = 1 }
};
static struct ssc_interactive *g_ssc_cxt = &bridge;
static _Thread_local int depth;
#define spin_lock(l) do { assert(depth++ == 0); assert(!pthread_mutex_lock(l)); } while (0)
#define spin_unlock(l) do { assert(--depth == 0); assert(!pthread_mutex_unlock(l)); } while (0)
static void level(unsigned int v);
static int inject, observed;
static void wake(void) {
    assert(depth == 0);
    if (inject && inject == observed) {
        inject = 0;
        level(1960);
    }
}
#define wake_up_interruptible(x) wake()
static int room = -1;
static unsigned int last_dc, last_bl, dc, bl;
static int push(int *fifo, struct fifo_frame *f, int count, pthread_mutex_t *lock) {
    assert(fifo == &bridge.fifo && count == 1 && lock == &bridge.fifo_lock);
    assert(!pthread_mutex_lock(lock));
    int queued = room != 0;
    if (queued) {
        if (room > 0) --room;
        if (f->type == LCM_DC_MODE_TYPE) {
            last_dc = f->data;
            ++dc;
        } else if (f->type == LCM_BRIGHTNESS_TYPE) {
            last_bl = f->data;
            ++bl;
        } else {
            observed = f->type;
        }
    }
    assert(!pthread_mutex_unlock(lock));
    return queued;
}
#define kfifo_in_spinlocked push
"""

LEVEL_TEST = r"""
static void event(int type, unsigned int data) {
    struct panel_event_notification n = { type, { data } };
    lcdinfo_callback(PANEL_EVENT_NOTIFICATION_PRIMARY, &n, NULL);
}
static void level(unsigned int v) {
    event(DRM_PANEL_EVENT_BACKLIGHT, v);
}
static void *sweep(void *arg) {
    for (int i = 0; i < 4096; i++)
        level(1959 + ((i + (uintptr_t)arg) & 1));
    return NULL;
}
int main(void) {
    for (int v = 0; v <= 4094; v++) level(v);
    for (int v = 4094; v >= 0; v--) level(v);
    assert(dc == 2 && !last_dc);
    event(DRM_PANEL_EVENT_DC_MODE, 0);
    level(1960);
    level(1959);
    assert(dc == 4 && !last_dc && last_bl == 1959);
    room = 0;
    level(1960);
    assert(!last_dc && last_bl == 1959);
    room = 1;
    level(1960);
    assert(last_dc && last_bl == 1959);
    room = -1;
    level(1960);
    assert(dc == 5 && last_bl == 1960);
    unsigned int sent = bl;
    level(1960);
    assert(dc == 5 && bl == sent);
    level(0);
    level(1);
    assert(last_dc && dc == 5);
    bridge.primary_dc_threshold = 0;
    level(1959);
    assert(last_dc && dc == 5);
    event(DRM_PANEL_EVENT_DC_MODE, 0);
    level(4094);
    assert(!last_dc && dc == 6);
    bridge.primary_dc_threshold = 1960;
    bridge.need_lb_algo = false;
    level(2000);
    assert(!last_dc && last_bl == 4094);
    bridge.need_lb_algo = true;
    bridge.report_blank_mode = true;
    bridge.sup_hbm_mode = HBM_MODE_LONG_INTE;
    const int events[] = {DRM_PANEL_EVENT_UNBLANK, DRM_PANEL_EVENT_PWM_TURBO, DRM_PANEL_EVENT_HBM_STATE};
    const int modes[] = {LCM_BLANK_MODE_TYPE, LCM_PWM_TURBO_TYPE, LCM_HBM_LONG_INTE_TYPE};
    for (unsigned int i = 0; i < 3; i++) {
        level(1959);
        observed = 0;
        inject = modes[i];
        event(events[i], 1);
        assert(!inject && observed == modes[i]);
        assert(last_bl == 1960 && last_dc == 1 && bridge.a_info.brightness == last_bl);
    }
    room = 1;
    event(DRM_PANEL_EVENT_BLANK, 0);
    assert(bridge.brightness_pending);
    sent = bl;
    room = -1;
    level(1960);
    assert(bl == sent + 1 && last_bl == 1960 && !bridge.brightness_pending);
    pthread_t threads[2];
    for (uintptr_t i = 0; i < 2; i++) assert(!pthread_create(&threads[i], NULL, sweep, (void *)i));
    for (int i = 0; i < 2; i++) assert(!pthread_join(threads[i], NULL));
    assert(last_bl == bridge.last_primary_bri && last_dc == (last_bl >= 1960));
    assert(last_dc == bridge.a_info.dc_mode && last_bl == bridge.a_info.brightness);
    puts("dc=2 sweeps=8190 pressure=ok parallel=8192");
}
"""


class BacklightTests(unittest.TestCase):
    def test_panel_levels(self):
        source = functions(SSC, "ssc_queue_frame", "ssc_update_dc_locked", "ssc_interactive_set_dc_mode",
                           "ssc_resend_brightness_locked", "ssc_interactive_set_blank_mode",
                           "ssc_interactive_set_pwm_turbo_mode", "ssc_interactive_set_hbm_mode",
                           "ssc_interactive_set_brightness", "lcdinfo_callback")
        self.assertEqual(check(LEVELS + source + LEVEL_TEST, "-pthread", "-Wno-unused-parameter"),
                         "dc=2 sweeps=8190 pressure=ok parallel=8192")

    def test_fifo(self):
        self.assertEqual(check(FIFO + functions(SSC, "ssc_interactive_read") + FIFO_TEST,
                               "-pthread", "-Wno-unused-parameter"), "sensor readers=4 frames=4096")

    def test_backlight(self):
        for option in (0, 1):
            with self.subTest(screenshot=option):
                self.assertEqual(check(ssc_source(SSC), f"-DCONFIG_OPLUS_SENSOR_USE_SCREENSHOT_INFO={option}"),
                                 "panels=728 curves=154")
