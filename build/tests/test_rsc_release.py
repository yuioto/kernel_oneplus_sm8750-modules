# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the optional RSC registry without enabling it on Hummer."""
import unittest

from test_charging import BASE
from test_lpm import functions
from test_mms import COMMON, run

RSC = (BASE / "qcom/opensource/display-drivers/msm/sde_rsc.c").read_text()

STUBS = COMMON + r"""
#include <semaphore.h>
#define MAX_RSC_COUNT 2
#define pr_debug(...)
#define pr_err(...)
#define SDE_EVT32(...)
#define SDE_RSC_INVALID_CRTC_ID 0
#define sde_rsc_client_state_update(...) abort()
#define msleep(x) abort()
#define smp_store_release(p,x) __atomic_store_n(p,x,__ATOMIC_RELEASE)
#define smp_load_acquire(p) __atomic_load_n(p,__ATOMIC_ACQUIRE)
#define atomic_read(p) (*(p))
#define guard(t) guard_##t
static void drop_m(pthread_mutex_t **p) { mutex_unlock(*p); }
static void drop_s(pthread_rwlock_t **p) { assert(!pthread_rwlock_unlock(*p)); }
#define guard_mutex(p) pthread_mutex_t *m __attribute__((cleanup(drop_m))) = (p); mutex_lock(m)
#define guard_srcu(p) pthread_rwlock_t *s __attribute__((cleanup(drop_s))) = (p); \
    assert(!pthread_rwlock_rdlock(s))
static pthread_mutex_t rsc_registry_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_rwlock_t rsc_users = PTHREAD_RWLOCK_INITIALIZER;
static sem_t entered;
static int syncs;
static void synchronize_srcu(pthread_rwlock_t *p) {
    if (!(syncs++ & 1)) assert(!sem_post(&entered));
    assert(!pthread_rwlock_wrlock(p));
    assert(!pthread_rwlock_unlock(p));
}
enum sde_rsc_state { SDE_RSC_IDLE_STATE };
struct sde_rsc_client { struct list_head list; unsigned rsc_index; enum sde_rsc_state current_state; };
struct sde_rsc_event { struct list_head list; unsigned rsc_index; };
struct sde_rsc_priv {
    struct list_head client_list, event_list;
    pthread_mutex_t client_lock;
    struct sde_rsc_client *primary_client;
    int rsc_vsync_wait;
};
static struct sde_rsc_priv *rsc_prv_list[MAX_RSC_COUNT];
"""

ORDERS = r"""
static void *remove_device(void *data) { sde_rsc_unpublish(data); return NULL; }
int main(void) {
    struct sde_rsc_priv old = {.client_lock = PTHREAD_MUTEX_INITIALIZER, .rsc_vsync_wait = 1};
    struct sde_rsc_priv next = {.client_lock = PTHREAD_MUTEX_INITIALIZER, .rsc_vsync_wait = 2};
    INIT_LIST_HEAD(&old.client_list);
    INIT_LIST_HEAD(&old.event_list);
    INIT_LIST_HEAD(&next.client_list);
    INIT_LIST_HEAD(&next.event_list);
    assert(!sem_init(&entered, 0, 0));
    assert(!is_sde_rsc_available(-1) && sde_rsc_publish(MAX_RSC_COUNT, &next) == -EINVAL);
    for (int i = 0; i < 128; ++i) {
        struct sde_rsc_client *client = calloc(1, sizeof(*client));
        struct sde_rsc_event *event = calloc(1, sizeof(*event));
        pthread_t t;
        list_add(&client->list, &old.client_list);
        list_add(&event->list, &old.event_list);
        old.primary_client = client;
        assert(!sde_rsc_publish(0, &old));
        assert(sde_rsc_publish(0, &next) == -EBUSY);
        assert(is_sde_rsc_available(0) && sde_rsc_client_get_vsync_refcount(client) == 1);
        assert(!pthread_rwlock_rdlock(&rsc_users));
        assert(sde_rsc_lookup(0) == &old);
        assert(!pthread_create(&t, NULL, remove_device, &old));
        assert(!sem_wait(&entered));
        assert(!sde_rsc_lookup(0) && old.primary_client == client);
        assert(!pthread_rwlock_unlock(&rsc_users));
        assert(!pthread_join(t, NULL));
        assert(!old.primary_client && list_empty(&old.event_list) && list_empty(&old.client_list));
        assert(!sde_rsc_publish(0, &next));
        sde_rsc_unpublish(&old);
        assert(is_sde_rsc_available(0) && sde_rsc_client_get_vsync_refcount(client) == -EINVAL);
        sde_rsc_client_destroy(client);
        sde_rsc_unregister_event(event);
        sde_rsc_unpublish(&next);
        assert(!sem_wait(&entered));
    }
    assert(!sem_destroy(&entered));
    assert(syncs == 512);
    puts("128 RSC reader/unbind interleavings, duplicate registration and same-index rebind");
}
"""


class RscRelease(unittest.TestCase):
    def test_registry(self):
        remove = functions(RSC, "sde_rsc_remove")
        self.assertLess(remove.index("component_del"), remove.index("sde_rsc_deinit"))
        free = functions(RSC, "sde_rsc_deinit")
        self.assertLess(free.index("sde_rsc_unpublish"), free.index("kfree"))
        run(STUBS + functions(RSC, "sde_rsc_lookup", "sde_rsc_publish", "sde_rsc_unpublish",
                              "sde_rsc_client_destroy", "sde_rsc_unregister_event",
                              "is_sde_rsc_available", "sde_rsc_client_get_vsync_refcount") + ORDERS)
