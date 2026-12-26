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
#define qdf_atomic_inc(p) atomic_fetch_add(p, 1)
#define qdf_atomic_dec(p) atomic_fetch_sub(p, 1)
#define qdf_unlikely(x) (x)
#define qdf_in_irq() false
#define WARN_ON(cond) assert(!(cond))
#define QDF_BUG(cond) assert(cond)
#define QDF_DEBUG_PANIC(...) ((void)0)
#define hif_debug(...) ((void)0)
#define hif_info_high(...) ((void)0)
#define hif_err(...) ((void)0)
#define qdf_mem_set(ptr, size, val) memset(ptr, val, size)
#define HIF_RTPM_ID_MAX 10
#define HIF_RTPM_ID_RESERVED 0
#define HIF_RTPM_ID_CE 6
#define HIF_RTPM_ID_FORCE_WAKE 7
#define HIF_RTPM_STATE_SUSPENDING 4
enum { QDF_STATUS_SUCCESS, QDF_STATUS_E_FAILURE, QDF_STATUS_E_INVAL, QDF_STATUS_E_CANCELED };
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
struct hif_rtpm_client { atomic_int active_count, get_count, put_count; };
struct hif_softc { bool recovery; };
struct hif_rtpm_ctx {
    int prevent_list_lock, runtime_lock;
    struct list_head prevent_list;
    struct hif_rtpm_client *clients[HIF_RTPM_ID_MAX];
    int prevent_cnt;
    atomic_int pm_state;
    bool enable_rpm;
    void *dev;
    struct { unsigned prevent_suspend, allow_suspend, runtime_get_err; } stats;
};
static struct hif_rtpm_ctx ctx, *gp_hif_rtpm_ctx;
static pthread_mutex_t mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_barrier_t barrier;
static _Thread_local bool held;
static atomic_int refs, releases;
static int sync_result;
static bool overlap;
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
#define hif_rtpm_deregister(id) ((void)0)
static void qdf_mem_free(void *ptr) { assert(!held); free(ptr); releases++; }
static int __hif_rtpm_get(void *dev) {
    assert(held);
    refs++;
    return 1;
}
static int __hif_rtpm_get_sync(void *dev) {
    assert(!held);
    refs++;
    if (overlap) pthread_barrier_wait(&barrier);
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
int main(int argc, char **argv) {
    assert(argc == 2);
    if (!strcmp(argv[1], "close")) teardown(false);
    else if (!strcmp(argv[1], "restart")) teardown(true);
    else if (!strcmp(argv[1], "race")) {
        for (int i = 0; i < 128; i++) race();
    }
    else if (!strcmp(argv[1], "error")) failed_get();
    else abort();
    return 0;
}
"""


def function(source, name):
    match = re.search(r"^(?:static\s+)?(?:inline\s+)?\w+\s+" + re.escape(name)
                      + r"\([^;{}]*?\)\s*\{.*?^\}", source, re.M | re.S)
    if not match:
        raise ValueError(f"missing {name}")
    return match.group()


class HifPowerTest(unittest.TestCase):
    def test_locks(self):
        source = SOURCE.read_text()
        funcs = [
            "hif_rtpm_remove_lock", "hif_rtpm_acquire_lock", "__hif_pm_runtime_allow_suspend",
            "hif_pm_runtime_prevent_suspend",
            "hif_pm_runtime_prevent_suspend_sync", "hif_pm_runtime_allow_suspend",
            "hif_runtime_lock_deinit", "hif_rtpm_sanitize_exit",
            "hif_rtpm_close",
        ]
        code = "\n".join([PRELUDE, *(function(source, f) for f in funcs), CHECKS])
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / "test"
            subprocess.run([os.environ.get("CC", "clang"), "-std=gnu11", "-pthread", "-O1",
                            "-Wall", "-Werror", "-fsanitize=address,undefined", "-x", "c", "-",
                            "-o", binary], input=code, text=True, check=True)
            for test in ("close", "restart", "race", "error"):
                with self.subTest(test=test):
                    subprocess.run([binary, test], timeout=10, check=True)


if __name__ == "__main__":
    os.umask(0o022)
    unittest.main()
