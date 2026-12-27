# SPDX-License-Identifier: GPL-2.0-only
"""Ensure early ADSP calls use the probing device and drain events at stop."""
import unittest

from test_charging import CHARGER, PRELUDE, check
from test_lpm import functions

ADSP = (CHARGER / "voocphy/oplus_adsp_voocphy.c").read_text()

MODEL = PRELUDE + r"""
#include <pthread.h>
#include <semaphore.h>
#define pr_err(...) ((void)0)
#define devm_kzalloc(d,n,f) (fault == 1 ? NULL : &item)
#define ERR_PTR(n) ((void *)(intptr_t)(n))
#define PTR_ERR(p) ((intptr_t)(p))
#define IS_ERR(p) ((uintptr_t)(p) >= (uintptr_t)-4095)
#define init_completion(c) ((void)0)
#define reinit_completion(c) ((void)0)
#define wait_for_completion_interruptible_timeout(c,t) 1
#define oplus_chg_set_match_temp_ui_soc_to_voocphy() ((void)0)
#define platform_set_drvdata(p,c) ((p)->dev.chip = (c))
#define dev_get_drvdata(d) ((d)->chip)
#define INIT_DELAYED_WORK(w, cb) assert(!(*(w))++)
#define cancel_delayed_work(w) assert(*(w))
#define disable_delayed_work_sync(w) assert((*(w))-- == 1)
#define rcu_access_pointer(p) __atomic_load_n(&(p), __ATOMIC_ACQUIRE)
#define rcu_assign_pointer(p,c) __atomic_store_n(&(p), c, __ATOMIC_RELEASE)
#define RCU_INIT_POINTER(p,c) rcu_assign_pointer(p,c)
#define srcu_dereference(p,s) rcu_access_pointer(p)
enum { FAST_NOTIFY_LOW_TEMP_FULL = 1, FAST_NOTIFY_DUMMY_START, FASTCHG_CHARGER_TYPE_UNKOWN,
       FAST_NOTIFY_UNKNOW, FAST_NOTIFY_ABSENT };
struct device { struct oplus_voocphy_manager *chip; };
struct platform_device { struct device dev; };
struct vphy_chip { int unused; };
static int fault, allow, enabled, notified, adsp_voocphy_vinf;
static void set(int value) { allow = value; }
static void enable(int value) { enabled = value; }
static struct ops {
    void (*adsp_voocphy_enable)(int);
    void (*adsp_set_ap_fastchg_allow)(int);
} oplus_adsp_voocphy_ops = {enable, set};
static struct oplus_voocphy_manager {
    struct device *dev;
    struct ops *ops;
    int fast_chg_type, fastchg_notify_status, fastchg_dummy_start, fastchg_ing;
    int fastchg_start, fastchg_to_normal, fastchg_to_warm;
    int voocphy_check_charger_out_work, voocphy_send_ongoing_notify;
} item, *g_voocphy_chip;
static pthread_rwlock_t adsp_events = PTHREAD_RWLOCK_INITIALIZER;
static sem_t inside, finish, waiting;
static void leave(pthread_rwlock_t **p) { assert(!pthread_rwlock_unlock(*p)); }
#define guard(t) read_side
#define read_side(p) pthread_rwlock_t *guarded __attribute__((cleanup(leave))) = (p); \
    assert(!pthread_rwlock_rdlock(guarded))
static void synchronize_srcu(pthread_rwlock_t *p) {
    assert(!sem_post(&waiting) && !pthread_rwlock_wrlock(p));
    assert(!pthread_rwlock_unlock(p));
}
static bool oplus_chglib_get_vooc_is_started(struct device *dev) {
    assert(dev == item.dev && !sem_post(&inside) && !sem_wait(&finish));
    return true;
}
static void oplus_chglib_notify_ap(struct device *d, int status) {
    assert(d == item.dev && item.voocphy_send_ongoing_notify);
    notified = status;
}
static struct vphy_chip *oplus_chglib_register_vphy(struct device *, int *);
"""

CASES = r"""
static struct vphy_chip *oplus_chglib_register_vphy(struct device *d, int *ops) {
    static struct vphy_chip bridge;
    assert(ops == &adsp_voocphy_vinf && !g_voocphy_chip && d->chip == &item);
    assert(item.fastchg_notify_status == FAST_NOTIFY_UNKNOW);
    oplus_adsp_voocphy_switch_chg_mode(d, 1);
    assert(enabled && notified == FAST_NOTIFY_LOW_TEMP_FULL);
    oplus_adsp_voocphy_set_ap_fastchg_allow(d, 1, true);
    assert(allow && item.fastchg_notify_status == FAST_NOTIFY_DUMMY_START);
    oplus_adsp_voocphy_switch_chg_mode(d, 0);
    oplus_adsp_voocphy_set_ap_fastchg_allow(d, 0, false);
    assert(!allow && !enabled);
    if (fault == 2) {
        adsp_voocphy_stop(&item);
        return ERR_PTR(-ENODEV);
    }
    return &bridge;
}
static void *event(void *p) { (void)p; oplus_adsp_voocphy_reset_status(); return NULL; }
static void *stop(void *p) { adsp_voocphy_stop(p); return NULL; }
int main(void) {
    struct platform_device d = {};
    pthread_t t, s;
    oplus_adsp_voocphy_set_ap_fastchg_allow(&d.dev, 1, true);
    oplus_adsp_voocphy_switch_chg_mode(&d.dev, 1);
    assert(!enabled && !allow);
    fault = 1;
    assert(adsp_voocphy_probe(&d) == -ENOMEM);
    fault = 2;
    assert(adsp_voocphy_probe(&d) == -ENODEV && !g_voocphy_chip);
    fault = 0;
    assert(!sem_init(&inside, 0, 0) && !sem_init(&finish, 0, 0) && !sem_init(&waiting, 0, 0));
    for (int i = 0; i < 128; ++i) {
        assert(!adsp_voocphy_probe(&d) && g_voocphy_chip == &item);
        assert(item.fastchg_notify_status == FAST_NOTIFY_DUMMY_START);
        assert(!pthread_create(&t, NULL, event, NULL) && !sem_wait(&inside));
        assert(!pthread_create(&s, NULL, stop, &item) && !sem_wait(&waiting));
        assert(!g_voocphy_chip && item.voocphy_send_ongoing_notify);
        assert(!sem_post(&finish));
        assert(!pthread_join(t, NULL) && !pthread_join(s, NULL));
        assert(!item.voocphy_send_ongoing_notify && !item.voocphy_check_charger_out_work);
        oplus_adsp_voocphy_reset_status();
        assert(notified == FAST_NOTIFY_ABSENT);
    }
    assert(!sem_destroy(&inside) && !sem_destroy(&finish) && !sem_destroy(&waiting));
    puts("ADSP early device callbacks, two probe failures and 128 event/stop overlaps");
}
"""


class AdspCharge(unittest.TestCase):
    def test_early_and_late_callbacks(self):
        check(MODEL + functions(ADSP, "oplus_adsp_voocphy_clear_status",
                                "oplus_adsp_voocphy_switch_chg_mode",
                                "oplus_adsp_voocphy_set_ap_fastchg_allow",
                                "oplus_adsp_voocphy_reset_status", "adsp_voocphy_stop",
                                "adsp_voocphy_probe") + CASES, "-pthread")
