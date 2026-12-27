# SPDX-License-Identifier: GPL-2.0-only
"""Exercise final client work and the teardown barrier of exported GPU fences."""
import unittest

from test_charging import BASE, PRELUDE, check, declaration
from test_lpm import functions

Q = BASE / "qcom/opensource"
GPU = Q / "graphics-kernel"
SYNC = (GPU / "kgsl_sync.c").read_text()
VBO = (GPU / "kgsl_vbo.c").read_text()
ADRENO = (GPU / "adreno.c").read_text()

CLIENT = PRELUDE + r"""
#include <stddef.h>
#include <stdlib.h>
typedef uint64_t phys_addr_t, u64;
typedef unsigned refcount_t;
struct work_struct { int queued; };
static struct work_struct *pending;
static int pins, destroyed, going;
#define try_module_get(m) (going ? false : ++pins > 0)
#define module_put(m) assert(--pins == 0 && destroyed)
#define container_of(p,t,m) ((t *)((char *)(p) - offsetof(t,m)))
#define refcount_dec_and_test(p) (!--*(p))
#define kgsl_schedule_work(w) do { assert(!pending); pending = (w); } while (0)
#define msm_hw_fence_deregister(h) do { assert(pins == !going); destroyed++; } while (0)
#define kfree free
"""

EXIT = PRELUDE + r"""
#include <pthread.h>
#include <stdatomic.h>
#include <sched.h>
#include <stddef.h>
#define __exit
static atomic_int state;
static pthread_rwlock_t rcu = PTHREAD_RWLOCK_INITIALIZER;
static void synchronize_rcu(void) {
    assert(atomic_fetch_add(&state, 1) == 0);
    pthread_rwlock_wrlock(&rcu);
    pthread_rwlock_unlock(&rcu);
}
#define platform_driver_unregister(p) assert(atomic_fetch_add(&state,1)==2)
#define gmu_core_unregister() assert(atomic_fetch_add(&state,1)==3)
#define kgsl_mmu_exit() assert(atomic_fetch_add(&state,1)==4)
#define kgsl_core_exit() assert(atomic_fetch_add(&state,1)==5)
struct dma_fence { int deferred; };
struct kgsl_syncsource_fence { struct dma_fence fence; void *parent; };
struct kgsl_sharedmem_bind_fence { struct dma_fence base; void *op; };
#define kgsl_syncsource_put(p) assert(!(p))
#define kgsl_syncsource_signal(p,f) assert(!(p) && !(f)->deferred)
#define kgsl_sharedmem_put_bind_op(p) assert(!(p))
#define dma_fence_free(f) assert(!(f)->deferred++)
#define container_of(p,t,m) ((t *)((char *)(p) - offsetof(t,m)))
#define module_put(m) assert(fence->deferred && state == 0)
"""


class FenceOwners(unittest.TestCase):
    def test_final_client_work(self):
        check(CLIENT + declaration(SYNC, "struct kgsl_hw_fence_client") +
              functions(SYNC, "kgsl_hw_client_destroy", "kgsl_hw_client_release",
                        "kgsl_hw_client_put") + r"""
int main(void) {
    for (going = 0; going <= 1; going++) for (int i = 1; i <= 128; i++) {
        struct kgsl_hw_fence_client *client = calloc(1, sizeof(*client));
        client->refs = i;
        destroyed = 0;
        for (int j = 0; j < i; ++j) {
            assert(!pending && !pins);
            kgsl_hw_client_put(client);
        }
        assert(!destroyed && pins == !going && pending == &client->release);
        kgsl_hw_client_release(pending);
        pending = NULL;
        assert(!pins && destroyed == 1);
    }
    puts("256 live/exiting KGSL workqueue releases");
}
""")

    def test_last_fence_during_exit(self):
        check(EXIT + functions(ADRENO, "kgsl_3d_exit") +
              functions(SYNC, "kgsl_syncsource_fence_release") +
              functions(VBO, "bind_fence_release") + r"""
static void *unload(void *arg) { kgsl_3d_exit(); return arg; }

int main(void) {
    for (int i = 0; i < 128; i++) {
        pthread_t thread;
        struct kgsl_syncsource_fence source = {0};
        struct kgsl_sharedmem_bind_fence bind = {0};
        state = 0;
        pthread_rwlock_rdlock(&rcu);
        if (i % 2)
            kgsl_syncsource_fence_release(&source.fence);
        else
            bind_fence_release(&bind.base);
        assert(!pthread_create(&thread, NULL, unload, NULL));
        while (!state) sched_yield();
        assert(atomic_fetch_add(&state, 1) == 1);
        pthread_rwlock_unlock(&rcu);
        assert(!pthread_join(thread, NULL) && state == 6);
    }
    puts("128 RCU readers crossing final owner release");
}
""", "-pthread")
