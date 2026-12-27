# SPDX-License-Identifier: GPL-2.0-only
"""Hold a Synx callback over provider unregister in each interop direction."""
import unittest

from test_charging import BASE, PRELUDE, check
from test_lpm import functions

SRC = BASE / "qcom/opensource/mm-drivers/hw_fence/src"
INTEROP = (SRC / "hw_fence_drv_interop.c").read_text()
IMPORT = (SRC / "msm_hw_fence_synx_translation.c").read_text()

MODEL = PRELUDE + r"""
#include <pthread.h>
#include <semaphore.h>
typedef uint32_t u32;
typedef uint64_t u64;
enum { SYNX_IMPORT_DMA_FENCE = 1, SYNX_IMPORT_SYNX_FENCE = 2, SYNX_HW_FENCE_HANDLE_FLAG = 8,
       SYNX_STATE_INVALID = 0, SYNX_STATE_ACTIVE = 1 };
struct dma_fence { int unused; };
struct synx_import_indv_params { u32 flags, *new_h_synx; void *fence; };
static struct synx_hwfence_interops {
    int (*share_handle_status)(struct synx_import_indv_params *, u64, u32 *);
    struct dma_fence *(*get_fence)(u32);
    void *notify_recover;
} synx_interops;
static struct dma_fence result;
static int drops;
#define IS_ERR_OR_NULL(x) (!(x))
#define HWFNC_ERR(...) ((void)0)
#define READ_ONCE(x) __atomic_load_n(&(x), __ATOMIC_ACQUIRE)
#define WRITE_ONCE(x,v) __atomic_store_n(&(x), v, __ATOMIC_RELEASE)
#define dma_fence_get(p) (p)
#define hw_fence_destroy_refcount(...) (++drops)
#define hw_fence_signal_fence(...) (-EINVAL)
#define hw_fence_synx_status(...) 0
static pthread_rwlock_t hw_fence_interop_srcu = PTHREAD_RWLOCK_INITIALIZER;
static sem_t called, resume, draining;
static int removed;
static int srcu_read_lock(pthread_rwlock_t *p) {
    assert(!pthread_rwlock_rdlock(p));
    return 11;
}
static void srcu_read_unlock(pthread_rwlock_t *p, int index) {
    assert(index == 11 && !pthread_rwlock_unlock(p));
}
static void synchronize_srcu(pthread_rwlock_t *p) {
    if (!READ_ONCE(synx_interops.get_fence)) assert(!sem_post(&draining));
    assert(!pthread_rwlock_wrlock(p));
    assert(!pthread_rwlock_unlock(p));
}
static struct dma_fence *hw_fence_interop_get_fence(u32 handle) {
    assert(handle == 5 && !sem_post(&called) && !sem_wait(&resume));
    assert(!READ_ONCE(removed));
    return &result;
}
static int hw_fence_interop_share_handle_status(struct synx_import_indv_params *p,
                                                u64 handle, u32 *status) {
    assert(p && handle == 5 && hw_fence_interop_get_fence(5) == &result);
    *status = SYNX_STATE_ACTIVE;
    return 0;
}
"""

RACE = r"""
static u32 output, input = 5;
static struct synx_import_indv_params args = {SYNX_IMPORT_SYNX_FENCE, &output, &input};
static void *invoke(void *share) {
    if (share) assert(!_update_interop_fence(&args, 5));
    else assert(synx_hwfence_import_get(&args) == &result);
    return NULL;
}
static void *remove_provider(void *unused) {
    struct synx_hwfence_interops empty = {}, ops;
    (void)unused;
    assert(!synx_hwfence_init_interops(&empty, &ops));
    WRITE_ONCE(removed, 1);
    return NULL;
}
int main(void) {
    struct synx_hwfence_interops provider = {hw_fence_interop_share_handle_status,
                                             hw_fence_interop_get_fence, NULL}, ops;
    assert(!sem_init(&called, 0, 0) && !sem_init(&resume, 0, 0) && !sem_init(&draining, 0, 0));
    for (int i = 0; i < 128; ++i) {
        pthread_t a, b;
        removed = 0;
        assert(!synx_hwfence_init_interops(&provider, &ops));
        assert(!pthread_create(&a, NULL, invoke, (i & 1) ? &ops : NULL));
        assert(!sem_wait(&called));
        assert(!pthread_create(&b, NULL, remove_provider, NULL));
        assert(!sem_wait(&draining));
        assert(!READ_ONCE(removed) && !READ_ONCE(synx_interops.get_fence));
        assert(!sem_post(&resume));
        assert(!pthread_join(a, NULL) && !pthread_join(b, NULL));
        assert(removed && !synx_hwfence_import_get(&args));
        assert(_update_interop_fence(&args, 5) == -EINVAL && drops == i + 1);
    }
    assert(!sem_destroy(&called) && !sem_destroy(&resume) && !sem_destroy(&draining));
    puts("128 callback and provider detach overlaps across both Synx interfaces");
}
"""


class Interop(unittest.TestCase):
    def test_detach(self):
        check(MODEL + functions(INTEROP, "synx_hwfence_init_interops", "_update_interop_fence") +
              functions(IMPORT, "synx_hwfence_import_get") + RACE, "-pthread")
