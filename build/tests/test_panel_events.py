# SPDX-License-Identifier: GPL-2.0-only
"""Run the actual panel dispatcher with simultaneous display and unbind events."""
import unittest

from test_charging import BASE, PRELUDE, check

SOURCE = BASE / "qcom-soc/drivers/soc/qcom/panel_event_notifier.c"

STUBS = PRELUDE + r"""
#include <stdatomic.h>
#include <pthread.h>
#include <sched.h>
#define DEFINE_MUTEX(m) pthread_mutex_t m = PTHREAD_MUTEX_INITIALIZER
#define mutex_lock(l) assert(!pthread_mutex_lock(l))
#define mutex_unlock(l) assert(!pthread_mutex_unlock(l))
typedef atomic_int atomic_t;
#define atomic_inc(a) atomic_fetch_add(a, 1)
#define atomic_dec_and_test(a) (atomic_fetch_sub(a, 1) == 1)
#define atomic_read(a) atomic_load(a)
#define DECLARE_WAIT_QUEUE_HEAD(q) pthread_cond_t q = PTHREAD_COND_INITIALIZER
static DEFINE_MUTEX(wait_lock);
static atomic_int waiting;
#define wait_event(q, cond) do { \
    mutex_lock(&wait_lock); \
    atomic_fetch_add(&waiting, 1); \
    while (!(cond)) assert(!pthread_cond_wait(&(q), &wait_lock)); \
    atomic_fetch_sub(&waiting, 1); \
    mutex_unlock(&wait_lock); \
} while (0)
#define waitqueue_active(q) (atomic_load(&waiting) > 0)
#define wake_up_all(q) do { \
    mutex_lock(&wait_lock); \
    assert(!pthread_cond_broadcast(q)); \
    mutex_unlock(&wait_lock); \
} while (0)
#define ERR_PTR(v) ((void *)(intptr_t)(v))
#define IS_ERR_OR_NULL(p) (!(p) || (uintptr_t)(p) >= (uintptr_t)-4095)
#define EXPORT_SYMBOL(s)
#define pr_debug(...) ((void)0)
#define pr_err(...) ((void)0)
enum panel_event_notifier_tag {
    PANEL_EVENT_NOTIFICATION_NONE, PRIMARY, SECONDARY, PANEL_EVENT_NOTIFICATION_MAX
};
enum panel_event_notifier_client { TOUCH, SENSOR, PANEL_EVENT_NOTIFIER_CLIENT_MAX };
struct drm_panel { int id; };
struct panel_event_notification { struct drm_panel *panel; int notif_type; };
typedef void (*panel_event_notifier_handler)(enum panel_event_notifier_tag,
        struct panel_event_notification *, void *);
"""

TEST = r"""
static struct drm_panel panel;
static struct panel_event_notification event = { &panel, 1 };
static atomic_int entered, departed, completed, other;
static atomic_bool release;
static void callback(enum panel_event_notifier_tag tag, struct panel_event_notification *e, void *p) {
    assert(tag == PRIMARY && e == &event && p == &entered);
    atomic_fetch_add(&entered, 1);
    while (!atomic_load(&release)) sched_yield();
    atomic_fetch_add(&departed, 1);
}
static void sensor(enum panel_event_notifier_tag tag, struct panel_event_notification *e, void *p) {
    assert(tag == SECONDARY && e == &event && p == &other);
    atomic_fetch_add(&other, 1);
}
static void *dispatch(void *p) {
    panel_event_notification_trigger(PRIMARY, p);
    return NULL;
}
static void *detach(void *p) {
    panel_event_notifier_unregister(p);
    assert(atomic_load(&departed) == 2 && "unregister returned before both callbacks finished");
    atomic_store(&completed, 1);
    return NULL;
}
int main(void) {
    for (int i = 0; i < 128; i++) {
        entered = departed = completed = other = 0;
        release = false;
        void *cookie = panel_event_notifier_register(PRIMARY, TOUCH, &panel, callback, &entered);
        assert(!IS_ERR_OR_NULL(cookie));
        pthread_t a, b, d;
        assert(!pthread_create(&a, NULL, dispatch, &event));
        assert(!pthread_create(&b, NULL, dispatch, &event));
        while (atomic_load(&entered) != 2) sched_yield();
        assert(!pthread_create(&d, NULL, detach, cookie));
        while (!atomic_load(&waiting)) sched_yield();
        assert(!atomic_load(&completed));
        assert(panel_event_notifier_register(PRIMARY, TOUCH, &panel, callback, &entered) ==
               ERR_PTR(-EEXIST));
        void *second = panel_event_notifier_register(SECONDARY, SENSOR, &panel, sensor, &other);
        assert(!IS_ERR_OR_NULL(second));
        panel_event_notification_trigger(SECONDARY, &event);
        panel_event_notification_trigger(PRIMARY, &event);
        panel_event_notifier_unregister(second);
        assert(atomic_load(&other) == 1 && atomic_load(&entered) == 2);
        release = true;
        assert(!pthread_join(a, NULL) && !pthread_join(b, NULL) && !pthread_join(d, NULL));
        assert(atomic_load(&completed) && atomic_load(&waiting) == 0);
        panel_event_notification_trigger(PRIMARY, &event);
        assert(atomic_load(&entered) == 2);
    }
    panel_event_notifier_unregister(NULL);
    panel_event_notifier_unregister(ERR_PTR(-EEXIST));
    panel_event_notification_trigger(PRIMARY, NULL);
    puts("panel rounds=128 callbacks=256 independent=128");
}
"""


def panel_source(path):
    text = path.read_text()
    return STUBS + text[text.index("struct panel_event_notifier_entry {"):
                        text.index("static int __init panel_event_notifier_init")] + TEST


class PanelTests(unittest.TestCase):
    def test_unregister(self):
        self.assertEqual(check(panel_source(SOURCE), "-pthread"),
                         "panel rounds=128 callbacks=256 independent=128")
