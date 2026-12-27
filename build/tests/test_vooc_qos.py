# SPDX-License-Identifier: GPL-2.0-only
"""Run the fast-charge QoS paths with simulated SCMI frequency policies and timer races."""
import unittest

from test_charging import CHARGER, PRELUDE, check
from test_lpm import functions

AP = (CHARGER / "voocphy/oplus_ap_voocphy.c").read_text()

COMMON = PRELUDE + r"""
#include <stddef.h>
#include <pthread.h>
#define KERNEL_VERSION(x,y,z) ((x)*65536 + (y)*256 + (z))
#define LINUX_VERSION_CODE KERNEL_VERSION(7,3,0)
#define FREQ_QOS_MIN 1
#define PM_QOS_DEFAULT_VALUE -1
#define MAX_SUPPORT_CLUSTER 8
#define MAX_BOOST_TIME 15000
#define atomic_set(p,v) (*(p) = (v))
#define atomic_read(p) (*(p))
#define voocphy_info(...) ((void)0)
#define voocphy_err(...) ((void)0)
struct mutex { pthread_mutex_t native; };
#define mutex_lock(l) assert(!pthread_mutex_lock(&(l)->native))
#define mutex_unlock(l) assert(!pthread_mutex_unlock(&(l)->native))
#define msecs_to_jiffies(x) (x)
#define time_after_eq(a,b) ((long)((a)-(b)) >= 0)
#define min_t(t,a,b) ((t)(a) <= (t)(b) ? (t)(a) : (t)(b))
#define container_of(p,type,member) ((type *)((char *)(p) - offsetof(type, member)))
struct cpumask { unsigned int bits; };
#define cpumask_clear(mask) ((mask)->bits = 0)
#define cpumask_test_cpu(cpu,m) ((m)->bits & (1U << (cpu)))
#define cpumask_or(dst,a,b) ((dst)->bits = (a)->bits | (b)->bits)
struct cpufreq_policy {
    struct cpumask *related_cpus;
    int constraints, refs, votes, value;
    struct { int min_freq; } cpuinfo;
};
struct freq_qos_request { struct cpufreq_policy *p; };
struct pm_qos_request { bool active; int value; };
struct work_struct { int dummy; };
struct delayed_work { struct work_struct work; bool armed, disabled; unsigned long deadline; };
struct oplus_voocphy_manager {
    struct oplus_voocphy_qos *qos;
    int voocphy_freq_state;
    unsigned int voocphy_current_change_timeout;
    struct delayed_work clear_boost_work, modify_cpufeq_work;
};
static struct oplus_voocphy_manager *g_voocphy_chip;
#define READ_ONCE(x) (x)
static int removed;
#define cpuhp_remove_state_nocalls(id) do { assert((id) == 42); removed++; } while (0)
#define schedule_work(w) ((w)->dummy = 1)
#define disable_work_sync(w) ((w)->dummy = 0)
static struct cpufreq_policy policies[10];
static struct cpumask masks[10];
static unsigned online, groups[10], locked, group_id[10];
static int fail_get = -1, fail_add = -1;
static unsigned long jiffies;
#define cpus_read_lock() assert(!locked++)
#define cpus_read_unlock() assert(locked-- == 1)
#define for_each_online_cpu(i) for (i = 0; i < 10; ++i) if (online & (1U << i))
#define topology_cluster_id(i) ((int)group_id[i])
static struct cpufreq_policy *cpufreq_cpu_get(unsigned int cpu) {
    int n = groups[cpu];
    if (n == fail_get) return NULL;
    ++policies[n].refs;
    return &policies[n];
}
static int freq_qos_add_request(int *c, struct freq_qos_request *q, int type, int value) {
    assert(type == FREQ_QOS_MIN && !q->p);
    int n = *c;
    if (n == fail_add) return -EIO;
    q->p = &policies[n];
    assert(!q->p->votes++);
    q->p->value = value;
    return n & 1;
}
static void configure(unsigned int mask, bool split) {
    online = mask;
    memset(masks, 0, sizeof(masks));
    for (unsigned cpu = 0; cpu < 10; ++cpu) {
        unsigned group = split ? cpu : (cpu >= 6);
        groups[cpu] = group_id[cpu] = group;
        masks[group].bits |= (1U << cpu);
        policies[group].related_cpus = &masks[group];
        policies[group].constraints = group;
        policies[group].cpuinfo.min_freq = 300000;
    }
}
#define cancel_delayed_work(d) ((d)->armed = false)
#define mod_delayed_work(wq,d,duration) do { \
    assert(!(d)->disabled); (d)->armed = true; (d)->deadline = jiffies + (duration); \
} while (0)
"""


def boost_source():
    return COMMON + r"""
static void cpufreq_cpu_put(struct cpufreq_policy *p) { assert(p->refs-- == 1 && !p->votes); }
static void freq_qos_remove_request(struct freq_qos_request *q) {
    assert(q->p && q->p->refs == 1 && q->p->votes-- == 1);
    q->p->value = 0;
    q->p = NULL;
}
#define disable_delayed_work_sync(d) do { (d)->disabled = true; (d)->armed = false; } while (0)
#define cpu_latency_qos_request_active(req) ((req)->active)
static void cpu_latency_qos_update_request(struct pm_qos_request *q, int value) {
    assert(q->active);
    q->value = value;
}
static void cpu_latency_qos_add_request(struct pm_qos_request *q, int value) {
    assert(!q->active);
    q->active = true;
    q->value = value;
}
static void cpu_latency_qos_remove_request(struct pm_qos_request *q) {
    assert(q->active);
    q->active = false;
}
""" + AP[AP.index("struct oplus_voocphy_qos {"):AP.index("\n#endif\n\n__maybe_unused\nstatic void oplus_voocphy_wake_modify")] + functions(
        AP, "oplus_voocphy_modify_cpufeq_work", "oplus_voocphy_pm_qos_update") + functions(
        AP[AP.rindex("static void voocphy_cpufreq_init"):], "voocphy_cpufreq_init", "voocphy_cpufreq_release") + r"""
static void released(void) {
    for (unsigned i = 0; i < ARRAY_SIZE(policies); ++i)
        assert(!policies[i].refs && !policies[i].votes && !policies[i].value);
    assert(!locked);
}
int main(void) {
    unsigned runs = 0;
    for (unsigned mask = 0; mask < 256; ++mask) {
        for (int fail = 0; fail < 5; ++fail) {
            struct oplus_voocphy_qos q = { .lock.native = PTHREAD_MUTEX_INITIALIZER,
                                          .freq = {940800, 1440000, 1538000} };
            struct oplus_voocphy_manager c = { .qos = &q, .voocphy_current_change_timeout = 100 };
            configure(mask, false);
            fail_get = fail == 1 ? 0 : fail == 2 ? 1 : -1;
            fail_add = fail == 3 ? 0 : fail == 4 ? 1 : -1;
            bool small = mask & 63, big = mask & 192;
            unsigned count = small + big;
            if ((small && (fail == 1 || fail == 3)) || (big && (fail == 2 || fail == 4))) count = 0;
            jiffies = ULONG_MAX - 32;
            voocphy_cpufreq_init(&c);
            assert(q.count == count && c.clear_boost_work.armed == !!count);
            if (count) {
                assert(policies[0].value == (small ? 940800 : 0));
                assert(policies[1].value == (big ? 1440000 : 0));
                assert(q.expires == jiffies + 15000);
                oplus_voocphy_modify_cpufeq_work(&c.modify_cpufeq_work.work);
                assert(q.expires == jiffies + 100 && c.clear_boost_work.deadline == q.expires);
                unsigned long first = q.expires;
                jiffies += 50;
                voocphy_apply_boost(&c, UINT_MAX);
                assert(q.expires == jiffies + 15000);
                jiffies = first;
                oplus_voocphy_clear_boost_work(&c.clear_boost_work.work);
                assert(q.count == count);
                jiffies = q.expires;
                oplus_voocphy_clear_boost_work(&c.clear_boost_work.work);
                assert(!q.count);
                voocphy_cpufreq_init(&c);
            }
            oplus_voocphy_pm_qos_update(&c, 400);
            assert(q.latency.active && q.latency.value == 0);
            voocphy_cpufreq_release(&c);
            oplus_voocphy_pm_qos_update(&c, PM_QOS_DEFAULT_VALUE);
            assert(q.latency.value == PM_QOS_DEFAULT_VALUE);
            oplus_voocphy_modify_cpufeq_work(&c.modify_cpufeq_work.work);
            assert(!q.count && !c.clear_boost_work.armed);
            released();
            voocphy_cpufreq_init(&c);
            voocphy_stop_boost(&c);
            voocphy_cpufreq_init(&c);
            oplus_voocphy_pm_qos_update(&c, 400);
            assert(!q.count && !q.latency.active && q.stopping);
            released();
            assert(!pthread_mutex_destroy(&q.lock.native));
            ++runs;
        }
    }
    fail_add = fail_get = -1;
    struct oplus_voocphy_qos q = { .lock.native = PTHREAD_MUTEX_INITIALIZER, .freq = {1, 2} };
    configure(1023, true);
    assert(voocphy_boost_policies(&q) == -E2BIG);
    released();
    configure(255, false);
    for (unsigned i = 0; i < 8; i++) group_id[i] = (i < 6 ? UINT_MAX : 9);
    assert(!voocphy_boost_policies(&q) && policies[0].value == 1 && policies[1].value == 2);
    voocphy_trim_policies(&q, 0);
    released();
    for (unsigned before = 1; before < 256; ++before) {
        struct oplus_voocphy_qos live = { .lock.native = PTHREAD_MUTEX_INITIALIZER,
                                         .freq = {10, 20}, .hp_state = 42 };
        struct oplus_voocphy_manager m = { .qos = &live };
        g_voocphy_chip = &m;
        configure(before, false);
        voocphy_cpu_online(0);
        assert(!live.online_work.dummy);
        voocphy_cpufreq_init(&m);
        unsigned long expiry = live.expires;
        unsigned initial = live.count;
        online = 255;
        voocphy_cpu_online(7);
        assert(live.online_work.dummy);
        fail_add = (before & 63) ? 1 : 0;
        voocphy_online_work(&live.online_work);
        assert(live.count == initial && live.expires == expiry);
        fail_add = -1;
        voocphy_online_work(&live.online_work);
        voocphy_online_work(&live.online_work);
        assert(live.count == 2 && live.expires == expiry);
        assert(policies[0].value == 10 && policies[1].value == 20);
        assert(m.clear_boost_work.deadline == expiry);
        jiffies = expiry;
        oplus_voocphy_clear_boost_work(&m.clear_boost_work.work);
        voocphy_online_work(&live.online_work);
        assert(!live.count);
        voocphy_stop_boost(&m);
        assert(!live.online_work.dummy && removed == (int)before);
        g_voocphy_chip = NULL;
        released();
        assert(!pthread_mutex_destroy(&live.lock.native));
    }
    printf("online masks and failures=%u hotplug=%d\n", runs, removed);
}
"""


class BoostTest(unittest.TestCase):
    def test_boost(self):
        self.assertEqual(check(boost_source(), "-pthread", "-Wno-unused-parameter"),
                         "online masks and failures=1280 hotplug=255")
