# SPDX-License-Identifier: GPL-2.0-only
"""Check provider lifetimes for managed PHY and temporary controller users."""
from pathlib import Path
import unittest

from test_charging import check, declaration
from test_lpm import functions

USB = Path(__file__).resolve().parents[2] / "qcom-soc/drivers/usb"
REPEATER = (USB / "repeater/repeater.c").read_text()
DWC = (USB / "dwc3/dwc3-msm-core.c").read_text()


STUBS = r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define EPROBE_DEFER 517
#define GFP_KERNEL 0
#define DL_FLAG_AUTOREMOVE_CONSUMER 1
#define dev_dbg(...) ((void)0)
#define IS_ERR(p) ((uintptr_t)(p) >= (uintptr_t)-4095)
#define ERR_PTR(n) ((void *)(intptr_t)(n))
#include <stddef.h>
#include <pthread.h>
#include <semaphore.h>
#define pr_err(...) ((void)0)
#define WARN_ON_ONCE(x) (x)
#define kzalloc(size, flags) (fault == 10 ? NULL : calloc(1, size))
#define kfree free
struct list_head { struct list_head *next; };
static struct list_head repeater_list;
#define list_add_tail(e, head) do { (e)->next = (head)->next; (head)->next = (e); } while (0)
#define list_del(e) do { assert(repeater_list.next == (e)); repeater_list.next = (e)->next; } while (0)
#define list_for_each_entry(it, head, member) \
    for (struct list_head *h = (head)->next; \
         h && ((it) = (void *)((char *)h - offsetof(__typeof__(*(it)), member))); h = h->next)
static pthread_mutex_t state = PTHREAD_MUTEX_INITIALIZER;
struct completion { int done; };
static sem_t waiting, released;
#define init_completion(c) ((c)->done = 0)
#define complete(c) do { assert(locked && !(c)->done++); assert(!sem_post(&released)); } while (0)
#define wait_for_completion(c) do { assert(!locked); assert(!sem_post(&waiting)); \
    assert(!sem_wait(&released)); assert((c)->done); } while (0)
#define spin_lock_irqsave(lock, flags) do { assert(!pthread_mutex_lock(&state)); assert(!locked); locked = 1; flags = 17; } while (0)
#define spin_unlock_irqrestore(lock, flags) do { assert(locked && flags == 17); locked = 0; assert(!pthread_mutex_unlock(&state)); } while (0)
typedef uint8_t u8;
struct module { int refs; };
struct device_driver { struct module *owner; };
struct device_node { int refs; };
struct device {
    struct device_node *of_node;
    struct device_driver *driver;
    int refs;
    void *res;
    void (*release)(struct device *, void *);
};
struct usb_repeater { struct device *dev; };
struct usb_phy { struct device *dev; };
struct dwc3_msm { struct usb_phy *hs_phy; int repeater_rev; };
static struct module mod;
static struct device_driver drv = { &mod };
static struct device_node node;
static struct device provider = { &node, &drv, 0, NULL, NULL };
static struct device consumer = { .of_node = &node };
static struct usb_repeater item = { &provider };
static _Thread_local int locked;
static int allocated, fault, version, links, supplier;

void usb_remove_repeater_dev(struct usb_repeater *);
static bool of_device_is_available(struct device_node *n)
{
    assert(!locked && n == &node);
    return fault != 9;
}
static bool device_trylock(struct device *p)
{
    assert(!locked && !supplier && p == &provider);
    if (fault == 8) return false;
    if (fault == 4) {
        usb_remove_repeater_dev(&item);
        p->driver = NULL;
        item.dev = NULL;
    }
    supplier++;
    return true;
}
static bool device_is_bound(struct device *p)
{
    assert(supplier && p == &provider);
    return p->driver && fault != 6;
}
static void device_unlock(struct device *p)
{
    assert(supplier-- == 1 && p == &provider);
}
static struct device *get_device(struct device *dev)
{
    assert(locked && dev == &provider);
    dev->refs++;
    return dev;
}
static void put_device(struct device *dev)
{
    assert(!locked && dev == &provider && dev->refs > 0);
    if (!--dev->refs)
        dev->driver = NULL;
}
static bool try_module_get(struct module *m)
{
    assert(locked && m == &mod);
    if (fault == 2) return false;
    ++m->refs;
    return true;
}
static void module_put(struct module *m)
{
    assert(!locked && m == &mod && m->refs > 0);
    --m->refs;
}
static void *devres_alloc(void (*release)(struct device *, void *), size_t n, int flags)
{
    assert(!locked && !flags && !allocated);
    if (fault == 1) return NULL;
    ++allocated;
    consumer.release = release;
    return calloc(1, n);
}
static void devres_free(void *r)
{
    assert(!locked && allocated == 1 && r);
    --allocated;
    free(r);
}
static void devres_add(struct device *dev, void *r)
{
    assert(!locked && dev == &consumer && r && !dev->res);
    dev->res = r;
}
static void release_all(void)
{
    assert(consumer.res && allocated);
    consumer.release(&consumer, consumer.res);
    devres_free(consumer.res);
    consumer.res = NULL;
}
static void *device_link_add(struct device *c, struct device *p, int flags)
{
    assert(!locked && c == &consumer && p == &provider && p->refs && mod.refs);
    assert(supplier && flags == DL_FLAG_AUTOREMOVE_CONSUMER);
    if (fault == 3) return NULL;
    ++links;
    return c;
}
static struct device_node *of_parse_phandle(struct device_node *n, const char *name, int index)
{
    assert(n == &node && !index && !strcmp(name, "usb-repeater"));
    if (fault == 5) return NULL;
    ++n->refs;
    return n;
}
static void of_node_put(struct device_node *n) { assert(n == &node && n->refs-- == 1); }
static int usb_repeater_get_version(struct usb_repeater *r)
{
    assert(r == &item && r->dev == &provider && provider.refs && mod.refs);
    return version;
}
"""


CASES = r"""
static void idle(void)
{
    assert(!locked && !supplier && !allocated && !consumer.res && !provider.refs && !mod.refs && !node.refs);
}
static void setup(int f)
{
    idle();
    fault = f;
    provider.driver = &drv;
    item.dev = &provider;
    assert(!repeater_list.next);
    if (fault != 7 && fault != 10) assert(!usb_add_repeater_dev(&item));
}
static void *unregister(void *arg)
{
    usb_remove_repeater_dev(arg);
    return NULL;
}
static void overlap(void)
{
    pthread_t removal;
    setup(0);
    struct usb_repeater *a = usb_get_repeater_by_node(&node);
    struct usb_repeater *b = usb_get_repeater_by_node(&node);
    assert(a == &item && b == a && mod.refs == 2 && provider.refs == 2);
    assert(!pthread_create(&removal, NULL, unregister, &item));
    assert(!sem_wait(&waiting));
    assert(usb_get_repeater_by_node(&node) == ERR_PTR(-EPROBE_DEFER));
    provider.driver = NULL;
    assert(usb_repeater_get_version(a) == version);
    usb_put_repeater(a);
    assert(mod.refs == 1 && provider.refs == 1 && repeater_list.next);
    assert(usb_repeater_get_version(b) == version);
    item.dev = NULL;
    usb_put_repeater(b);
    assert(!pthread_join(removal, NULL));
    assert(!repeater_list.next);
    idle();
}
int main(void)
{
    struct usb_phy phy = { &consumer };
    struct dwc3_msm core = { &phy, 0 };
    static const int errors[] = { 0, -ENOMEM, -ENODEV, -EINVAL, -EPROBE_DEFER,
                                  -ENODEV, -EPROBE_DEFER, -EPROBE_DEFER,
                                  -EPROBE_DEFER, -ENODEV };
    setup(10);
    assert(usb_add_repeater_dev(&item) == -ENOMEM);
    setup(0);
    assert(usb_add_repeater_dev(&item) == -EEXIST);
    usb_remove_repeater_dev(&item);
    assert(!sem_init(&waiting, 0, 0) && !sem_init(&released, 0, 0));
    for (int i = 0; i < 128; ++i) overlap();
    assert(!sem_destroy(&waiting) && !sem_destroy(&released));

    for (int f = 1; f <= 9; ++f) {
        setup(f);
        struct usb_repeater *r = devm_usb_get_repeater_by_phandle(&consumer, "usb-repeater", 0);
        assert(r == ERR_PTR(errors[f]) && !links);
        usb_remove_repeater_dev(&item);
        idle();
    }
    for (int i = 0; i < 4096; ++i) {
        setup(0);
        assert(devm_usb_get_repeater_by_phandle(&consumer, "usb-repeater", 0) == &item);
        assert(consumer.res && provider.refs == 1 && mod.refs == 1);
        version = (i & 1) ? 42 : -EIO;
        assert(dwc3_msm_get_repeater_ver(&core) == ((i & 1) ? 0 : -EIO));
        assert(core.repeater_rev == version && provider.refs == 1 && mod.refs == 1);
        /* Deferred teardown cannot rely on the provider's private memory. */
        item.dev = NULL;
        provider.driver = NULL;
        usb_remove_repeater_dev(&item);
        release_all();
        idle();

        setup(0);
        assert(dwc3_msm_get_repeater_ver(&core) == ((i & 1) ? 0 : -EIO));
        usb_remove_repeater_dev(&item);
        idle();
    }
    assert(links == 4096);
    usb_put_repeater(NULL);
    puts("repeater lookup failures=9 overlap=128 managed teardown=4096 revision reads=8192");
    return 0;
}
"""


class RepeaterReferences(unittest.TestCase):
    def test_managed_and_temporary_users(self):
        code = "\n".join([
            STUBS,
            declaration(REPEATER, "struct usb_repeater_ref"),
            declaration(REPEATER, "struct usb_repeater_entry"),
            functions(REPEATER, "usb_repeater_find", "usb_add_repeater_dev",
                      "usb_remove_repeater_dev", "usb_put_repeater", "usb_repeater_acquire",
                      "devm_usb_repeater_release_by_node", "devm_usb_get_repeater_by_node",
                      "devm_usb_get_repeater_by_phandle", "usb_get_repeater_by_node",
                      "usb_get_repeater_by_phandle"),
            functions(DWC, "dwc3_msm_get_repeater_ver"), CASES])
        self.assertIn("managed teardown=4096", check(code, "-pthread", "-Wno-unused-parameter"))
