# SPDX-License-Identifier: GPL-2.0-only
"""Compile the charger messaging functions against kernel tools lists and host threads."""
import unittest

from test_charging import CHARGER, PRELUDE, ack_file, check
from test_lpm import functions

MMS = (CHARGER / "mms/oplus_mms.c").read_text()


def run(source):
    includes = ack_file("tools/include/linux/list.h").parents[1]
    return check(source, "-isystem", str(includes), "-pthread")


COMMON = PRELUDE + r"""
#include <pthread.h>
#include <stdlib.h>
#undef ARRAY_SIZE
#include <linux/list.h>
#define mutex_lock(l) assert(pthread_mutex_lock(l) == 0)
#define mutex_unlock(l) assert(pthread_mutex_unlock(l) == 0)
#define spin_lock(l) mutex_lock(l)
#define spin_unlock(l) mutex_unlock(l)
#define spin_lock_irq(l) spin_lock(l)
#define spin_unlock_irq(l) spin_unlock(l)
#define spin_lock_irqsave(l, flags) do { flags = 1; spin_lock(l); } while (0)
#define spin_unlock_irqrestore(l, flags) do { assert(flags == 1); spin_unlock(l); } while (0)
#define kfree free
#define msecs_to_jiffies(ms) (ms)
"""


def queue_source():
    return COMMON + r"""
struct work_struct { bool pending; int delay; };
struct delayed_work { struct work_struct work; };
struct mms_msg { int prio, type, payload, item_id; bool sync; struct list_head list; };
struct oplus_mms;
struct desc { void (*update)(struct oplus_mms *, bool); };
struct oplus_mms {
    pthread_mutex_t msg_lock, sync_msg_lock, changed_lock, subscribe_lock;
    struct list_head msg_list;
    struct delayed_work msg_work, update_work;
    bool changed, removing;
    int dev, normal_update_interval, static_update_interval;
    struct desc *desc;
};
enum { MSG_TYPE_TIMER, MSG_LOAD_NULL = 0, mms_wq = 1, BURST = 128, ROUNDS = 32 };
#define oplus_mms_item_update(m, item, check) ((item) >= 0)
static int awake, relax, queued, count, order[BURST + 4];
static void pm_stay_awake(int *dev) { assert((*dev)++ == 0); ++awake; }
static void pm_relax(int *dev) { assert(--*dev == 0); ++relax; }
static void queue_delayed_work(int wq, struct delayed_work *dw, int delay) {
    assert(wq == mms_wq);
    if (!dw->work.pending) {
        dw->work.pending = true;
        dw->work.delay = delay;
        ++queued;
    }
}
#define cancel_delayed_work(w) ((w)->work.pending = false)
#define cancel_delayed_work_sync(w) cancel_delayed_work(w)
static void oplus_mms_notify_caller(struct oplus_mms *, struct mms_msg *);
#undef WRITE_ONCE
#define WRITE_ONCE(var,value) do { \
    if ((void *)&(var) == &mms->removing) { \
        assert(pthread_mutex_trylock(&mms->subscribe_lock) == EBUSY); \
        assert(pthread_mutex_trylock(&mms->changed_lock) == EBUSY); \
    } \
    (var) = (value); \
} while (0)
""" + functions(MMS, "__oplus_mms_publish_msg", "oplus_mms_publish_msg", "oplus_mms_publish_msg_sync",
                "oplus_mms_msg_work", "oplus_mms_stop_messages", "oplus_mms_set_publish_interval",
                "oplus_mms_stop_publish", "oplus_mms_restore_publish", "oplus_mms_update_work") + r"""
static struct mms_msg *message(int priority, int id) {
    struct mms_msg *m = calloc(1, sizeof(*m));
    assert(m);
    m->prio = priority;
    m->item_id = id;
    m->type = 1;
    return m;
}
static void oplus_mms_notify_caller(struct oplus_mms *mms, struct mms_msg *msg) {
    assert(msg->sync || mms->dev == 1);
    assert(count < BURST + 4);
    order[count++] = msg->item_id;
    if (msg->item_id == BURST)
        assert(!oplus_mms_publish_msg(mms, message(0, BURST + 1)));
}
static void update(struct oplus_mms *mms, bool publish) {
    assert(publish);
    if (mms->normal_update_interval == 1)
        assert(!oplus_mms_stop_publish(mms));
}
int main(void) {
    struct desc desc = {update};
    struct oplus_mms m = {
        .msg_lock = PTHREAD_MUTEX_INITIALIZER, .sync_msg_lock = PTHREAD_MUTEX_INITIALIZER,
        .subscribe_lock = PTHREAD_MUTEX_INITIALIZER,
        .changed_lock = PTHREAD_MUTEX_INITIALIZER, .desc = &desc, .static_update_interval = 250,
    };
    INIT_LIST_HEAD(&m.msg_list);
    for (int r = 0; r < ROUNDS; ++r) {
        count = 0;
        assert(!oplus_mms_publish_msg(&m, message(0, -1)));
        assert(!oplus_mms_publish_msg_sync(&m, message(0, -1)));
        assert(!m.msg_work.work.pending && !count);
        assert(!oplus_mms_publish_msg_sync(&m, message(0, BURST + 2)));
        assert(!m.msg_work.work.pending && count == 1 && !m.dev);
        unsigned priority[BURST];
        for (int i = 0; i < BURST; ++i) {
            priority[i] = 1 + (r * 37 + i * 17) % 3;
            assert(!oplus_mms_publish_msg(&m, message(priority[i], i)));
        }
        assert(!oplus_mms_publish_msg(&m, message(0, BURST)));
        assert(m.dev && m.msg_work.work.pending && m.changed);
        while (m.msg_work.work.pending) {
            m.msg_work.work.pending = false;
            oplus_mms_msg_work(&m.msg_work.work);
        }
        assert(!m.dev && list_empty(&m.msg_list) && !m.changed);
        assert(awake == r + 1 && relax == awake && queued == awake * (BURST + 2));
        assert(count == BURST + 3 && order[1] == BURST && order[2] == BURST + 1);
        int n = 3;
        for (int p = 1; p <= 3; ++p)
            for (int i = 0; i < BURST; ++i)
                if (priority[i] == (unsigned)p) assert(order[n++] == i);
        assert(n == count);
    }
    assert(!oplus_mms_restore_publish(&m));
    assert(m.update_work.work.pending && m.update_work.work.delay == 250);
    assert(!oplus_mms_set_publish_interval(&m, 1));
    m.update_work.work.pending = false;
    oplus_mms_update_work(&m.update_work.work);
    assert(!m.update_work.work.pending && !m.normal_update_interval);
    assert(!oplus_mms_restore_publish(&m));
    for (int i = 0; i < BURST; ++i)
        assert(!oplus_mms_publish_msg(&m, message(1, i)));
    oplus_mms_stop_messages(&m);
    assert(oplus_mms_restore_publish(&m) == -ENODEV);
    assert(oplus_mms_set_publish_interval(&m, 1) == -ENODEV);
    assert(!oplus_mms_publish_msg(&m, message(0, 42)));
    assert(!oplus_mms_publish_msg_sync(&m, message(0, 42)));
    assert(!m.msg_work.work.pending && !m.update_work.work.pending);
    assert(!m.dev && !m.changed && m.removing && list_empty(&m.msg_list) && awake == relax);
    printf("async=%u sync=%u pending at shutdown=%u\n", ROUNDS * (BURST + 2), ROUNDS, BURST);
}
"""



def subscriber_source():
    return COMMON + r"""
#include <stdarg.h>
#include <stdatomic.h>
#include <sched.h>
#define TOPIC_NAME_MAX 32
typedef unsigned u32;
enum mms_msg_type { MSG_TYPE_ITEM };
enum { MSG_LOAD_NULL };
struct mms_msg { int payload, item_id; enum mms_msg_type type; bool sync; };
struct mms_subscribe {
    char name[TOPIC_NAME_MAX];
    struct oplus_mms *mms;
    void *priv_data;
    struct list_head list, callback_list, callback_list_sync;
    void (*callback)(struct mms_subscribe *, enum mms_msg_type, u32, bool);
};
struct oplus_mms {
    struct list_head subscribe_list;
    pthread_mutex_t subscribe_lock;
    atomic_int use_cnt, dev;
    bool removing;
};
#define oplus_mms_item_update_by_msg(...) ((void)0)
#define IS_ERR_OR_NULL(p) (!(p) || (uintptr_t)(p) >= (uintptr_t)-4095)
#define ERR_PTR(n) ((void *)(intptr_t)(n))
#define kzalloc(n, flag) calloc(1, (n))
typedef atomic_int refcount_t;
#define atomic_inc(p) ((void)atomic_fetch_add(p, 1))
#define atomic_dec(p) ((void)atomic_fetch_sub(p, 1))
#define get_device atomic_inc
#define put_device atomic_dec
#define refcount_set(p,n) atomic_init(p,n)
#define refcount_inc atomic_inc
#define refcount_dec_and_test(p) (atomic_fetch_sub(p, 1) == 1)
struct completion { atomic_bool done; };
static pthread_barrier_t dispatching;
static atomic_bool waiting;
static void init_completion(struct completion *c) { atomic_init(&c->done, false); }
static void complete(struct completion *c) { atomic_store(&c->done, true); }
static void wait_for_completion(struct completion *c) {
    waiting = true;
    while (!atomic_load(&c->done)) sched_yield();
}
""" + MMS[MMS.index("struct mms_subscription {"):MMS.index("static int __oplus_mms_publish_msg")] + functions(
        MMS, "oplus_mms_subscribe", "oplus_mms_unsubscribe", "oplus_mms_move_subscriber",
        "oplus_mms_subs_move_to_top", "oplus_mms_subs_move_to_down") + r"""
static struct oplus_mms topic = { .subscribe_lock = PTHREAD_MUTEX_INITIALIZER };
static int owners[] = {1, 2};
static atomic_int callbacks;
static int sequence;
static void callback(struct mms_subscribe *s, enum mms_msg_type type, u32 id, bool sync) {
    assert(type == MSG_TYPE_ITEM);
    if (id == 0) {
        sequence = sequence * 10 + *(int *)s->priv_data;
        return;
    }
    assert(sync == (id == 1));
    pthread_barrier_wait(&dispatching);
    while (!waiting) sched_yield();
    assert(s->priv_data == &owners[0] && s->mms == &topic && topic.dev > 0);
    atomic_inc(&callbacks);
}
static void *deliver(void *p) {
    struct mms_msg msg = { .item_id = *(int *)p, .sync = p == owners };
    oplus_mms_notify_caller(&topic, &msg);
    return NULL;
}
static void *subscribe(void *ptr) {
    return oplus_mms_subscribe(&topic, ptr, callback, "%s", "wired");
}
int main(void) {
    INIT_LIST_HEAD(&topic.subscribe_list);
    assert(!pthread_barrier_init(&dispatching, NULL, 3));
    for (int n = 0; n < 64; ++n) {
        pthread_t a, b;
        void *one, *two;
        struct mms_msg msg = {};
        waiting = false;
        sequence = 0;
        assert(!pthread_create(&a, NULL, subscribe, owners));
        assert(!pthread_create(&b, NULL, subscribe, owners));
        assert(!pthread_join(a, &one) && !pthread_join(b, &two));
        assert(one == two && !IS_ERR_OR_NULL(one));
        two = subscribe(&owners[1]);
        assert(!IS_ERR_OR_NULL(two) && one != two && topic.dev == 2 && topic.use_cnt == 2);
        oplus_mms_notify_caller(&topic, &msg);
        assert(!oplus_mms_subs_move_to_top(two));
        oplus_mms_notify_caller(&topic, &msg);
        assert(!oplus_mms_subs_move_to_down(two));
        oplus_mms_notify_caller(&topic, &msg);
        assert(sequence == 122112);
        assert(!oplus_mms_unsubscribe(two));
        assert(!pthread_create(&a, NULL, deliver, owners));
        assert(!pthread_create(&b, NULL, deliver, owners + 1));
        pthread_barrier_wait(&dispatching);
        assert(!oplus_mms_unsubscribe(one));
        assert(waiting && callbacks == 2 * (n + 1));
        assert(!pthread_join(a, NULL) && !pthread_join(b, NULL));
        assert(list_empty(&topic.subscribe_list) && !topic.dev && !topic.use_cnt);
    }
    assert(!pthread_barrier_destroy(&dispatching));
    topic.removing = true;
    assert(subscribe(owners) == ERR_PTR(-ENODEV));
    printf("concurrent deliveries=%d\n", (int)callbacks);
}
"""



def topic_source():
    return COMMON + r"""
#include <stdatomic.h>
#include <sched.h>
struct desc { const char *name; };
struct oplus_mms { struct desc *desc; int refs; };
typedef void (*mms_callback_t)(struct oplus_mms *, void *);
static pthread_mutex_t wait_list_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_rwlock_t wait_srcu = PTHREAD_RWLOCK_INITIALIZER;
static LIST_HEAD(oplus_mms_wait_list);
static struct desc desc = {"gauge"};
static struct oplus_mms topic = {&desc, 0};
static bool registered, fail;
static atomic_bool draining, finished;
static pthread_barrier_t started;
#define kzalloc(n, flag) (fail ? NULL : calloc(1, (n)))
#define srcu_read_lock(s) pthread_rwlock_rdlock(s)
#define srcu_read_unlock(s, index) assert(!index && !pthread_rwlock_unlock(s))
static void synchronize_srcu(pthread_rwlock_t *s) {
    draining = true;
    assert(!pthread_rwlock_wrlock(s));
    assert(!pthread_rwlock_unlock(s));
}
static struct oplus_mms *oplus_mms_get_by_name(const char *name) {
    if (!registered || strcmp(name, desc.name)) return NULL;
    ++topic.refs;
    return &topic;
}
static void oplus_mms_put(struct oplus_mms *p) { assert(p == &topic && --p->refs == 0); }
""" + MMS[MMS.index("struct oplus_mms_call_head {"):MMS.index("static struct device_type")] + functions(
        MMS, "oplus_mms_wait_topic", "oplus_mms_call", "oplus_mms_cancel_waits") + r"""
static int owners[] = {1, 2, 3};
static int sequence;
static void record(struct oplus_mms *t, void *data) {
    assert(t == &topic);
    sequence = sequence * 10 + *(int *)data;
}
static void slow(struct oplus_mms *t, void *data) {
    assert(t == &topic && data == owners);
    pthread_barrier_wait(&started);
    while (!draining) sched_yield();
    finished = true;
}
static void *deliver(void *p) {
    if (p)
        assert(!oplus_mms_wait_topic("gauge", slow, owners));
    else
        oplus_mms_call(&topic);
    return NULL;
}
int main(void) {
    assert(!pthread_barrier_init(&started, NULL, 2));
    fail = true;
    assert(oplus_mms_wait_topic("gauge", record, owners) == -ENOMEM);
    fail = false;
    for (int i = 0; i < 3; ++i)
        assert(!oplus_mms_wait_topic("gauge", record, &owners[i]));
    assert(!oplus_mms_wait_topic("wired", record, owners));
    oplus_mms_cancel_waits(&owners[1]);
    registered = true;
    oplus_mms_call(&topic);
    assert(sequence == 13);
    oplus_mms_call(&topic);
    assert(sequence == 13);
    assert(!oplus_mms_wait_topic("gauge", record, &owners[1]));
    assert(sequence == 132 && topic.refs == 0);
    oplus_mms_cancel_waits(NULL);
    assert(list_empty(&oplus_mms_wait_list));
    for (int i = 0; i < 64; ++i) {
        pthread_t thread;
        draining = finished = registered = false;
        if (!(i % 2))
            assert(!oplus_mms_wait_topic("gauge", slow, owners));
        registered = true;
        assert(!pthread_create(&thread, NULL, deliver, i % 2 ? owners : NULL));
        pthread_barrier_wait(&started);
        oplus_mms_cancel_waits(owners);
        assert(finished && !topic.refs);
        assert(!pthread_join(thread, NULL));
    }
    assert(!pthread_barrier_destroy(&started));
    printf("immediate and queued callbacks drained=64\n");
}
"""



def registration_source():
    start = MMS.index("static struct oplus_mms *__must_check\n__oplus_mms_register")
    end = MMS.index("\n}", start) + 2
    return COMMON + r"""
#define __must_check
#define to_of_node(n) (n)
#define CONFIG_OPLUS_CHG_MMS_DEBUG
#define CONFIG_OPLUS_CHG_MMS_PUBLISH_USERSPACE 0
#define ERR_PTR(n) ((void *)(intptr_t)(n))
#define kzalloc(n, flag) (failure == 1 ? NULL : calloc(1, (n)))
#define dev_set_name(dev, fmt, name) (failure == 2 ? -EIO : 0)
#define spin_lock_init(p)
#define mutex_init(p)
#define rwlock_init(p)
#define INIT_DELAYED_WORK(p, fn)
#define INIT_WORK(p, fn)
#define atomic_inc(p) (++*(p))
#define smp_store_release(p, v) (*(p) = (v))
#define dev_set_drvdata(d, m) ((d)->data = (m))
#define kobject_uevent(p, what) assert(mms->initialized && mms->dev.added)
#define queue_delayed_work(q, p, t) (++scheduled)
#define schedule_work(w) (++scheduled)
#define oplus_mms_class NULL
static int oplus_mms_dev_type, failure, released, scheduled, created;
struct device_attribute { int value; };
static struct device_attribute attr1, attr2;
static struct device_attribute *oplus_mms_attributes[] = {&attr1, &attr2, NULL};
struct device {
    int refs;
    bool added, awake;
    void *data, *type, *class, *parent, *groups;
    void (*release)(struct device *);
};
struct oplus_mms_config { void *attr_grp, *drv_data, *fwnode, *of_node; int update_interval; };
struct item { bool disabled; };
struct oplus_mms_desc {
    const char *name;
    int item_num, update_interval;
    struct item *item_table;
    void (*update)(void);
};
struct oplus_mms {
    struct device dev;
    const struct oplus_mms_desc *desc;
    bool initialized, force_update;
    void *drv_data, *of_node;
    int use_cnt, static_update_interval, normal_update_interval;
    struct list_head subscribe_list, msg_list;
};
static void device_initialize(struct device *d) { d->refs = 1; }
static void oplus_mms_dev_release(struct device *d) {
    assert(!d->added && !d->awake);
    ++released;
    free(d->data);
}
static void put_device(struct device *d) { assert(d->refs-- == 1); d->release(d); }
static void device_del(struct device *d) { assert(d->added); d->added = false; }
static int device_add(struct device *d) {
    if (failure == 3) return -EIO;
    d->added = true;
    return 0;
}
static int device_init_wakeup(struct device *d, bool wake) {
    assert(d->added);
    if (wake && failure == 4) return -EIO;
    d->awake = wake;
    return 0;
}
static int device_create_file(struct device *d, struct device_attribute *a) {
    assert(d->added && d->awake && a);
    return failure == 4 + ++created ? -EIO : 0;
}
""" + MMS[start:end] + r"""
static void update(void) {}
int main(void) {
    struct item item = {};
    struct oplus_mms_desc desc = { "gauge", 1, 0, &item, NULL };
    assert(__oplus_mms_register(NULL, NULL, NULL, true) == ERR_PTR(-EINVAL));
    assert(__oplus_mms_register(NULL, &desc, NULL, true) == ERR_PTR(-EINVAL));
    desc.update = update;
    for (failure = 1; failure <= 6; ++failure) {
        released = created = 0;
        assert(__oplus_mms_register(NULL, &desc, NULL, true) == ERR_PTR(failure == 1 ? -ENOMEM : -EIO));
        assert(!scheduled && released == (failure != 1));
    }
    failure = created = released = 0;
    struct oplus_mms *m = __oplus_mms_register(NULL, &desc, NULL, true);
    assert(m && scheduled == 2 && m->initialized && m->use_cnt == 1 && created == 2);
    device_init_wakeup(&m->dev, false);
    device_del(&m->dev);
    put_device(&m->dev);
    assert(released == 1);
    puts("topic registration failures=6");
}
"""


class MessageTest(unittest.TestCase):
    def test_registration(self):
        self.assertEqual(run(registration_source()), "topic registration failures=6")

    def test_waits(self):
        self.assertEqual(run(topic_source()), "immediate and queued callbacks drained=64")

    def test_subscribers(self):
        self.assertEqual(run(subscriber_source()), "concurrent deliveries=128")

    def test_queue(self):
        self.assertEqual(run(queue_source()), "async=4160 sync=32 pending at shutdown=128")
