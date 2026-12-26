# SPDX-License-Identifier: GPL-2.0-only
"""Timing and lifetime of coalesced battery notifications."""
import unittest

from test_charging import CHARGER, PRELUDE, check, declaration
from test_lpm import functions


def filter_source():
    header = (CHARGER / "include/oplus_msg_filter.h").read_text()
    source = (CHARGER / "mms/oplus_msg_filter.c").read_text()
    return PRELUDE + r"""
#include <stddef.h>
typedef int spinlock_t;
static unsigned long jiffies;
static unsigned int notifications, arms;
static bool reenter;
struct work_struct { void (*func)(struct work_struct *); };
struct delayed_work { struct work_struct work; unsigned long expires; bool armed; };
#define container_of(p,type,member) ((type *)((char *)(p) - offsetof(type, member)))
#define to_delayed_work(p) container_of(p, struct delayed_work, work)
#define spin_lock_irqsave(l,f) do { assert(!*(l)); *(l) = 1; (f) = 1; } while (0)
#define spin_unlock_irqrestore(l,f) do { assert(*(l) && (f)); *(l) = 0; } while (0)
#define INIT_DELAYED_WORK(w,fn) ((w)->work.func = (fn))
#define time_before(a,b) ((long)((a)-(b)) < 0)
#define msecs_to_jiffies(ms) (((unsigned long)(ms) * HZ + 999) / 1000)
#define system_percpu_wq 0
#define clamp_t(t,x,min,max) ((t)(x) < (min) ? (min) : (t)(x) > (max) ? (max) : (t)(x))
static void mod_delayed_work(int q, struct delayed_work *w, unsigned long delay) {
    assert(!q);
    ++arms;
    w->expires = jiffies + delay;
    w->armed = true;
}
static void cancel_delayed_work_sync(struct delayed_work *w) {
    w->armed = false;
}
""" + declaration(header, "struct oplus_msg_filter") + "\n" + functions(
        source, "oplus_msg_filter_work", "oplus_msg_filter_init",
        "oplus_msg_filter_update", "oplus_msg_filter_stop") + r"""
static struct oplus_msg_filter f;

static void notify(void) {
    assert(!f.lock);
    ++notifications;
    if (reenter) {
        reenter = false;
        oplus_msg_filter_update(&f, 0);
    }
}
static void dispatch(void) {
    assert(f.work.armed && !f.lock);
    f.work.armed = false;
    jiffies = f.work.expires;
    f.work.work.func(&f.work.work);
}
static void reset(unsigned long start) {
    memset(&f, 0, sizeof(f));
    notifications = arms = 0;
    jiffies = start;
    oplus_msg_filter_update(&f, 0);
    assert(!arms);
    oplus_msg_filter_init(&f, 500, 5000, notify);
    oplus_msg_filter_update(&f, 5000);
    assert(arms == 1 && f.work.expires == start);
    oplus_msg_filter_update(&f, 0);
    assert(arms == 1);
    dispatch();
    assert(notifications == 1 && !f.work.armed);
}
int main(void) {
    unsigned int grace[] = {0, 1, 499, 500, 4999, 5000, UINT_MAX};
    unsigned long base[] = {0, 15000, ULONG_MAX - 1, ULONG_MAX - 2*HZ};
    const unsigned long lo = msecs_to_jiffies(500), hi = msecs_to_jiffies(5000);
    unsigned total = 0;
    for (size_t i = 0; i < ARRAY_SIZE(base); ++i) {
        for (unsigned long elapsed = 0; elapsed <= hi + 1; ++elapsed) {
            for (size_t n = 0; n < ARRAY_SIZE(grace); ++n) {
                unsigned long target = elapsed + msecs_to_jiffies(grace[n]);
                if (target < lo) target = lo;
                if (target > hi) target = hi;
                if (target < elapsed) target = elapsed;
                reset(base[i]);
                jiffies += elapsed;
                oplus_msg_filter_update(&f, grace[n]);
                assert(arms == 2 && f.work.armed && f.work.expires == base[i] + target);
                oplus_msg_filter_update(&f, 5000);
                assert(arms == 2 && f.work.expires == base[i] + target);
                oplus_msg_filter_update(&f, 0);
                assert(f.work.expires == base[i] + (elapsed < lo ? lo : elapsed));
                reenter = true;
                dispatch();
                assert(notifications == 2 && f.work.armed && f.work.expires == jiffies + lo);
                dispatch();
                assert(notifications == 3 && !f.work.armed);
                oplus_msg_filter_update(&f, 0);
                oplus_msg_filter_stop(&f);
                oplus_msg_filter_update(&f, 0);
                assert(!f.work.armed && !f.lock);
                ++total;
            }
        }
    }
    printf("HZ=%u filter requests=%u\n", HZ, total);
}
"""


class BatteryFilterTest(unittest.TestCase):
    def test_filter(self):
        for hz in (100, 250, 300, 1000):
            with self.subTest(hz=hz):
                self.assertEqual(check(filter_source(), f"-DHZ={hz}"),
                                 f"HZ={hz} filter requests={28 * (5 * hz + 2)}")
