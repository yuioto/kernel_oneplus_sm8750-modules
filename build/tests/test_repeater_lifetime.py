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
#define READ_ONCE(x) (x)
#define spin_lock_irqsave(lock, flags) do { assert(!locked); locked = 1; flags = 17; } while (0)
#define spin_unlock_irqrestore(lock, flags) do { assert(locked && flags == 17); locked = 0; } while (0)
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
static struct usb_repeater item = { &provider }, *live;
static int locked, allocated, fault, version, links;

static struct usb_repeater *of_usb_find_repeater(struct device_node *n)
{
    assert(locked && n == &node);
    return live ? live : ERR_PTR(-EPROBE_DEFER);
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
    assert(flags == DL_FLAG_AUTOREMOVE_CONSUMER);
    if (fault == 3) return NULL;
    ++links;
    if (fault == 4) {
        live = NULL;
        p->driver = NULL;
    }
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
    assert(!locked && !allocated && !consumer.res && !provider.refs && !mod.refs && !node.refs);
}
static void setup(int f)
{
    idle();
    fault = f;
    provider.driver = fault == 6 ? NULL : &drv;
    item.dev = &provider;
    live = fault == 7 ? NULL : &item;
}
int main(void)
{
    struct usb_phy phy = { &consumer };
    struct dwc3_msm core = { &phy, 0 };
    static const int errors[] = { 0, -ENOMEM, -ENODEV, -EINVAL, -EPROBE_DEFER,
                                  -ENODEV, -ENODEV, -EPROBE_DEFER };

    for (int f = 1; f <= 7; ++f) {
        setup(f);
        struct usb_repeater *r = devm_usb_get_repeater_by_phandle(&consumer, "usb-repeater", 0);
        assert(r == ERR_PTR(errors[f]));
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
        live = NULL;
        release_all();
        idle();

        setup(0);
        assert(dwc3_msm_get_repeater_ver(&core) == ((i & 1) ? 0 : -EIO));
        idle();
    }
    assert(links == 4097);
    usb_put_repeater(NULL);
    puts("repeater lookup failures=7 managed teardown=4096 revision reads=8192");
    return 0;
}
"""


class RepeaterReferences(unittest.TestCase):
    def test_managed_and_temporary_users(self):
        code = "\n".join([
            STUBS,
            declaration(REPEATER, "struct usb_repeater_ref"),
            functions(REPEATER, "usb_put_repeater", "usb_repeater_acquire",
                      "devm_usb_repeater_release_by_node", "devm_usb_get_repeater_by_node",
                      "devm_usb_get_repeater_by_phandle", "usb_get_repeater_by_node",
                      "usb_get_repeater_by_phandle"),
            functions(DWC, "dwc3_msm_get_repeater_ver"), CASES])
        self.assertIn("managed teardown=4096", check(code, "-Wno-unused-parameter"))
