# SPDX-License-Identifier: GPL-2.0-only
"""Run HIF's runtime PM bookkeeping against instrumented host PM callbacks."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[2] / "qcom/opensource/wlan/qca-wifi-host-cmn/hif/src/hif_runtime_pm.c"

PRELUDE = r"""
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define qdf_atomic_read atomic_load
#define qdf_atomic_set atomic_store
#define qdf_atomic_init(p) atomic_init(p, 0)
#define atomic_read_acquire atomic_load
#define atomic_set_release atomic_store
#define atomic_xchg atomic_exchange
#define qdf_set_bit(i,p) (*(p) |= 1UL << (i))
#define qdf_clear_bit(i,p) (*(p) &= ~(1UL << (i)))
static bool qdf_test_and_clear_bit(int i, unsigned long *p) {
    bool set = *p & (1UL << i);
    qdf_clear_bit(i, p);
    return set;
}
static bool atomic_inc_unless_negative(atomic_int *p) {
    int n = atomic_load(p);
    while (n >= 0)
        if (atomic_compare_exchange_weak(p, &n, n+1)) return true;
    return false;
}
static int qdf_atomic_dec_if_positive(atomic_int *p) {
    int n = atomic_load(p);
    while (n > 0)
        if (atomic_compare_exchange_weak(p, &n, n-1)) return n-1;
    return n-1;
}
#define qdf_atomic_inc(p) atomic_fetch_add(p, 1)
#define qdf_atomic_dec(p) atomic_fetch_sub(p, 1)
#define qdf_unlikely(x) (x)
#define qdf_in_irq() false
#define WARN_ON(cond) assert(!(cond))
#define QDF_BUG(cond) assert(cond)
#define QDF_DEBUG_PANIC(...) ((void)0)
#define hif_debug(...) ((void)0)
#define hif_info_high(...) ((void)0)
#define hif_rtpm_id_to_string(id) "client"
static void hif_err(const char *fmt, ...) {}
#define qdf_mem_set(ptr, size, val) memset(ptr, val, size)
#define HIF_RTPM_ID_MAX 10
#define HIF_RTPM_ID_RESERVED 0
#define HIF_RTPM_ID_DP 4
#define HIF_RTPM_ID_CE 6
#define HIF_RTPM_ID_FORCE_WAKE 7
#define HIF_RTPM_STATE_SUSPENDING 4
enum { QDF_STATUS_SUCCESS, QDF_STATUS_E_FAILURE, QDF_STATUS_E_INVAL, QDF_STATUS_E_CANCELED,
       QDF_STATUS_E_BADMSG };
#define QDF_IS_STATUS_SUCCESS(ret) ((ret) == QDF_STATUS_SUCCESS)
#define HIF_RTPM_STATE_RESUMING 3
#define HIF_RTPM_STATE_RESUMING_LINKUP 2
enum { HIF_RTPM_GET_ASYNC, HIF_RTPM_GET_FORCE, HIF_RTPM_GET_SYNC,
       HIF_RTPM_GET_NORESUME, HIF_RTPM_PUT_ASYNC, HIF_RTPM_PUT_SYNC_SUSPEND,
       HIF_RTPM_PUT_NOIDLE };
typedef int QDF_STATUS;
struct list_head { struct list_head *next, *prev; };
#define LIST_HEAD(h) struct list_head h = {&h, &h}
#define INIT_LIST_HEAD(h) ((h)->next = (h)->prev = (h))
static void list_add_tail(struct list_head *p, struct list_head *h) {
    assert(!p->next || p->next == p);
    p->prev = h->prev;
    p->next = h;
    p->prev->next = h->prev = p;
}
static void list_del(struct list_head *p) {
    assert(p->next->prev == p && p->prev->next == p);
    p->prev->next = p->next;
    p->next->prev = p->prev;
    p->prev = p->next = NULL;
}
#define list_del_init(p) do { list_del(p); INIT_LIST_HEAD(p); } while (0)
#define list_for_each_entry_safe(p,t,h,member) \
    for (struct list_head *it = (h)->next; it != (h) && \
         ((p) = (void *)it, (t) = (void *)it->next, it = (void *)(t), 1); )
struct hif_pm_runtime_lock { struct list_head list; bool active; const char *name; };
struct hif_rtpm_client {
    atomic_int active_count, get_count, put_count;
    void (*hif_rtpm_cbk)(void);
    unsigned last_busy_cnt;
    uint64_t get_ts, put_ts, last_busy_ts;
};
struct qdf_device { void *dev; };
struct hif_softc { bool recovery; struct qdf_device *qdf_dev; };
struct hif_rtpm_ctx {
    int prevent_list_lock, runtime_lock;
    struct list_head prevent_list;
    struct hif_rtpm_client clients[HIF_RTPM_ID_MAX];
    unsigned long pending_job;
    int prevent_cnt;
    atomic_int pm_state, monitor_wake_intr;
    bool enable_rpm;
    void *dev;
    struct { unsigned prevent_suspend, allow_suspend, runtime_get_err;
             uint64_t request_resume_ts, request_resume_id, last_busy_ts;
             unsigned suspend_err_count, resume_count, suspend_count;
             uint64_t suspend_ts, resume_ts, suspend_err_ts; } stats;
};
static struct hif_rtpm_ctx ctx, *gp_hif_rtpm_ctx;
#define g_hif_rtpm_ctx ctx
#define qdf_spinlock_create(p) ((void)0)
#define HIF_RTPM_STATE_NONE 0
#define HIF_RTPM_STATE_ON 1
#define HIF_RTPM_STATE_SUSPENDED 5
struct hif_opaque_softc;
struct device;
#define hif_can_suspend_link(hif) true
#define hif_rtpm_set_state(state) (ctx.pm_state = (state))
#define hif_rtpm_print_prevent_list() ((void)0)
#define hif_rtpm_set_monitor_wake_intr(val) (ctx.monitor_wake_intr = (val))
static void hif_process_runtime_resume_success(void);
static int resume_result;
static int __hif_rtpm_resume(struct device *dev) {
    if (!resume_result) hif_process_runtime_resume_success();
    return resume_result;
}
#define hif_rtpm_alloc_last_busy_hist() ((void)0)
static pthread_mutex_t mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_barrier_t barrier;
static _Thread_local bool held;
static atomic_int refs, releases;
static int sync_result;
static bool overlap, late;
static void take_lock(void) {
    assert(!held && "recursive spinlock acquisition");
    assert(!pthread_mutex_lock(&mutex));
    held = true;
}
static void unlock(void) {
    assert(held);
    held = false;
    assert(!pthread_mutex_unlock(&mutex));
}
#define qdf_spin_lock_bh(p) take_lock()
#define qdf_spin_unlock_bh(p) unlock()
#define hif_rtpm_read_usage_count() atomic_load(&refs)
#define hif_rtpm_enabled() true
#define hif_is_recovery_in_progress(scn) ((scn)->recovery)
#define hif_rtpm_free_last_busy_hist() ((void)0)
#define hif_rtpm_mark_last_busy(id) ((void)0)
#define qdf_get_log_timestamp() 42
#define __hif_rtpm_get_noresume(dev) (refs++)
#define __hif_rtpm_put_sync_suspend __hif_rtpm_put_auto
#define __hif_rtpm_mark_last_busy(dev) ((void)0)
#define __hif_rtpm_request_resume(dev) ((void)0)
static void qdf_mem_free(void *ptr) { assert(!held); free(ptr); releases++; }
static int __hif_rtpm_get(void *dev) {
    refs++;
    return 1;
}
static int __hif_rtpm_get_sync(void *dev) {
    assert(!held);
    refs++;
    if (overlap || late) pthread_barrier_wait(&barrier);
    if (late) pthread_barrier_wait(&barrier);
    return sync_result;
}
static void __hif_rtpm_put_noidle(void *dev) { assert(atomic_fetch_sub(&refs, 1) > 0); }
static int __hif_rtpm_put_auto(void *dev) {
    __hif_rtpm_put_noidle(dev);
    return 0;
}
"""

CHECKS = r"""
static void *acquire(void *ptr) {
    assert(!hif_pm_runtime_prevent_suspend_sync(ptr));
    return NULL;
}
static void reset(void) {
    assert(!held && !refs);
    memset(&ctx, 0, sizeof(ctx));
    gp_hif_rtpm_ctx = &ctx;
    INIT_LIST_HEAD(&ctx.prevent_list);
    for (int i = 0; i < HIF_RTPM_ID_MAX; i++) atomic_init(&ctx.clients[i].active_count, -1);
    ctx.enable_rpm = true;
    releases = 0;
}
static void teardown(bool recovery) {
    struct hif_pm_runtime_lock *locks[8];
    struct hif_softc scn = { .recovery = recovery };
    reset();
    for (int i = 0; i < 8; i++) {
        locks[i] = calloc(1, sizeof(*locks[i]));
        assert(!hif_pm_runtime_prevent_suspend(locks[i]));
        assert(!hif_pm_runtime_prevent_suspend_sync(locks[i]));
    }
    assert(refs == 8 && ctx.prevent_cnt == 8);
    hif_rtpm_close(&scn);
    assert(!gp_hif_rtpm_ctx && !refs && releases == (recovery ? 0 : 8));
    if (recovery) {
        reset();
        for (int i = 0; i < 8; i++) {
            assert(!locks[i]->active);
            assert(!hif_pm_runtime_prevent_suspend_sync(locks[i]));
            hif_runtime_lock_deinit(locks[i]);
        }
        assert(releases == 8 && !refs && !ctx.prevent_cnt);
    }
}
static void race(void) {
    struct hif_pm_runtime_lock lock = {0};
    pthread_t threads[4];
    reset();
    overlap = true;
    assert(!pthread_barrier_init(&barrier, NULL, 4));
    for (int i = 0; i < 4; i++)
        assert(!pthread_create(&threads[i], NULL, acquire, &lock));
    for (int i = 0; i < 4; i++) assert(!pthread_join(threads[i], NULL));
    assert(!pthread_barrier_destroy(&barrier));
    overlap = false;
    assert(refs == 1 && ctx.prevent_cnt == 1 && ctx.stats.prevent_suspend == 1);
    assert(!hif_pm_runtime_allow_suspend(&lock));
    assert(!hif_pm_runtime_allow_suspend(&lock));
    assert(!refs && !ctx.prevent_cnt && ctx.stats.allow_suspend == 1);
    assert(ctx.prevent_list.next == &ctx.prevent_list);
}
static void failed_get(void) {
    struct hif_pm_runtime_lock lock = {0};
    reset();
    sync_result = -EIO;
    acquire(&lock);
    assert(refs == 1 && lock.active && ctx.stats.runtime_get_err == 1);
    assert(!hif_pm_runtime_allow_suspend(&lock));
    assert(!refs && !lock.active);
}
static unsigned jobs;
static void job(void) { assert(!held); jobs++; }
static void drain(void) {
    take_lock();
    hif_rtpm_pending_job();
    unlock();
}
static void clients(void) {
    struct hif_softc scn = { .recovery = true };
    const int id = HIF_RTPM_ID_MAX-1;
    struct qdf_device dev = {0};
    scn.qdf_dev = &dev;
    hif_rtpm_open(&scn);
    ctx.enable_rpm = true;
    assert(hif_rtpm_client_by_id(HIF_RTPM_ID_CE));
    assert(hif_rtpm_get(HIF_RTPM_GET_ASYNC, id) == QDF_STATUS_E_INVAL);
    for (int i = 0; i < 1024; i++) {
        assert(!hif_rtpm_register(id, job));
        assert(hif_rtpm_register(id, job) == QDF_STATUS_E_INVAL);
        ctx.pm_state = HIF_RTPM_STATE_SUSPENDING;
        hif_rtpm_set_client_job(id);
        hif_rtpm_set_client_job(id);
        hif_rtpm_set_client_job(HIF_RTPM_ID_MAX);
        assert(!jobs);
        ctx.pm_state = HIF_RTPM_STATE_RESUMING_LINKUP;
        drain();
        hif_rtpm_set_client_job(id);
        assert(jobs == 2);
        jobs = 0;
        ctx.pm_state = HIF_RTPM_STATE_SUSPENDING;
        hif_rtpm_set_client_job(id);
        assert(!hif_rtpm_deregister(id));
        assert(!ctx.pending_job);
        assert(hif_rtpm_deregister(id) == QDF_STATUS_E_INVAL);
    }
    for (int i = 1; i < HIF_RTPM_ID_MAX; i++) {
        if (i != HIF_RTPM_ID_CE && i != HIF_RTPM_ID_FORCE_WAKE)
            assert(!hif_rtpm_register(i, NULL));
        assert(!hif_rtpm_get(HIF_RTPM_GET_NORESUME, i));
        assert(!hif_rtpm_get(HIF_RTPM_GET_FORCE, i));
        assert(hif_rtpm_put(255, i) == QDF_STATUS_E_BADMSG);
    }
    assert(refs == 2*(HIF_RTPM_ID_MAX-1));
    hif_rtpm_close(&scn);
    assert(!refs && !gp_hif_rtpm_ctx);
}
static void *late_get(void *ptr) {
    assert(hif_rtpm_get(HIF_RTPM_GET_SYNC, 4) == QDF_STATUS_E_CANCELED);
    return NULL;
}
static void detach(void) {
    pthread_t thread;
    reset();
    late = true;
    assert(!hif_rtpm_register(4, NULL));
    assert(!pthread_barrier_init(&barrier, NULL, 2));
    assert(!pthread_create(&thread, NULL, late_get, NULL));
    pthread_barrier_wait(&barrier);
    assert(!hif_rtpm_deregister(4));
    pthread_barrier_wait(&barrier);
    assert(!pthread_join(thread, NULL));
    assert(!pthread_barrier_destroy(&barrier));
    assert(!refs && ctx.clients[4].active_count < 0);
}
static atomic_int putters;
static void *release(void *ptr) {
    pthread_barrier_wait(&barrier);
    int rc = hif_rtpm_put(HIF_RTPM_PUT_ASYNC, 4);
    assert(rc == 0 || rc == QDF_STATUS_E_CANCELED);
    if (!rc) putters++;
    return NULL;
}
static void put_race(void) {
    pthread_t threads[4];
    reset();
    assert(!hif_rtpm_register(4, NULL));
    assert(!hif_rtpm_get(HIF_RTPM_GET_NORESUME, 4));
    assert(!pthread_barrier_init(&barrier, NULL, 4));
    for (int i = 0; i < 4; i++)
        assert(!pthread_create(&threads[i], NULL, release, NULL));
    for (int i = 0; i < 4; i++) assert(!pthread_join(threads[i], NULL));
    assert(!pthread_barrier_destroy(&barrier));
    assert(!refs && putters == 1 && ctx.clients[4].active_count == 0);
    assert(!hif_rtpm_deregister(4));
    putters = 0;
}
static void transitions(void) {
    reset();
    refs = 1;
    ctx.monitor_wake_intr = 1;
    assert(hif_pre_runtime_suspend(NULL) == -EBUSY);
    hif_process_runtime_suspend_failure();
    assert(ctx.stats.suspend_err_count == 1);
    assert(ctx.pm_state == HIF_RTPM_STATE_ON && !ctx.monitor_wake_intr);
    refs = 0;
    assert(!hif_pre_runtime_suspend(NULL));
    hif_process_runtime_suspend_success();
    assert(ctx.pm_state == HIF_RTPM_STATE_SUSPENDED && ctx.stats.suspend_count == 1);
    assert(!hif_rtpm_sync_resume());
    assert(ctx.stats.resume_count == 1);
    resume_result = 1;
    assert(!hif_rtpm_sync_resume() && ctx.stats.resume_count == 1);
    resume_result = -EIO;
    assert(hif_rtpm_sync_resume() && ctx.stats.resume_count == 1);
}
int main(int argc, char **argv) {
    assert(argc == 2);
    if (!strcmp(argv[1], "close")) teardown(false);
    else if (!strcmp(argv[1], "restart")) teardown(true);
    else if (!strcmp(argv[1], "race")) {
        for (int i = 0; i < 128; i++) race();
    }
    else if (!strcmp(argv[1], "error")) failed_get();
    else if (!strcmp(argv[1], "clients")) clients();
    else if (!strcmp(argv[1], "detach")) detach();
    else if (!strcmp(argv[1], "put")) {
        for (int i = 0; i < 128; i++) put_race();
    }
    else if (!strcmp(argv[1], "stats")) transitions();
    else abort();
    return 0;
}
"""


def function(source, name):
    match = re.search(r"^(?:static\s+)?(?:inline\s+)?(?:struct\s+)?\w+\s+\*?" + re.escape(name)
                      + r"\([^;{}]*?\)\s*\{.*?^\}", source, re.M | re.S)
    if not match:
        raise ValueError(f"missing {name}")
    return match.group()


class HifPowerTest(unittest.TestCase):
    def test_runtime_pm(self):
        source = SOURCE.read_text()
        funcs = [
            "hif_rtpm_client_by_id", "hif_rtpm_register", "hif_rtpm_open", "hif_rtpm_drop_client",
            "hif_rtpm_deregister", "hif_rtpm_set_client_job", "hif_rtpm_pending_job",
            "hif_rtpm_get", "hif_rtpm_put",
            "hif_rtpm_remove_lock", "hif_rtpm_acquire_lock", "__hif_pm_runtime_allow_suspend",
            "hif_pm_runtime_prevent_suspend",
            "hif_pm_runtime_prevent_suspend_sync", "hif_pm_runtime_allow_suspend",
            "hif_runtime_lock_deinit", "hif_rtpm_sanitize_exit",
            "hif_rtpm_close", "hif_rtpm_is_suspend_allowed", "hif_pre_runtime_suspend",
            "hif_process_runtime_suspend_success", "hif_process_runtime_suspend_failure",
            "hif_process_runtime_resume_success", "hif_rtpm_sync_resume",
        ]
        code = "\n".join([PRELUDE, *(function(source, f) for f in funcs), CHECKS])
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / "test"
            subprocess.run([os.environ.get("CC", "clang"), "-std=gnu11", "-pthread", "-O1",
                            "-Wall", "-Werror", "-fsanitize=address,undefined", "-x", "c", "-",
                            "-o", binary], input=code, text=True, check=True)
            for test in ("close", "restart", "race", "error", "clients", "put", "detach", "stats"):
                with self.subTest(test=test):
                    subprocess.run([binary, test], timeout=10, check=True)


if __name__ == "__main__":
    os.umask(0o022)
    unittest.main()
