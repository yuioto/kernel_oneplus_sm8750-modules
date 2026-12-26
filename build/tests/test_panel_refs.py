# SPDX-License-Identifier: GPL-2.0-only
"""Exercise DSI publication and Hummer panel users during registration and removal."""
import unittest

from test_charging import BASE, check
from test_lpm import functions

DSI = (BASE / "qcom/opensource/display-drivers/msm/dsi/dsi_panel.c").read_text()
CHARGE = (BASE / "oplus/kernel/charger/v2/oplus_chg_comm.c").read_text()
DISPLAY = (BASE / "oplus/secure/biometrics/fingerprints/bsp/uff/driver/fp_driver.c").read_text()

PRELUDE = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <errno.h>
#include <string.h>
#define IS_ENABLED(x) (x)
#define ERR_PTR(x) ((void *)(intptr_t)(x))
#define PTR_ERR(p) ((long)(intptr_t)(p))
#define IS_ERR(p) ((uintptr_t)(p) >= (uintptr_t)-4095)
#define IS_ERR_OR_NULL(p) (!(p) || IS_ERR(p))
#define PTR_ERR_OR_ZERO(p) (IS_ERR(p) ? (int)PTR_ERR(p) : 0)
#define EPROBE_DEFER 517
"""

PROVIDER = PRELUDE + r"""
struct device_node { int id; };
struct device { struct device_node *of_node; };
struct drm_panel { struct device *dev; int refs; void *container; };
struct dsi_panel {
    struct device *parent;
    int panel_lock, esd_config;
    struct { void *avr_step_fps_list; } avr_caps;
    struct { struct device dev; } mipi_device;
    struct drm_panel drm_panel;
};
static struct drm_panel *published;
static struct dsi_panel *owner;
static void (*release_action)(void *);
static int live, cleaned, fault;
static struct dsi_panel *alloc_panel(struct device *dev) {
    if (fault == 1) return ERR_PTR(-ENOMEM);
    assert(!owner && !live);
    owner = calloc(1, sizeof(*owner));
    owner->drm_panel.dev = dev;
    owner->drm_panel.refs = 1;
    owner->drm_panel.container = owner;
    live++;
    return owner;
}
#define devm_drm_panel_alloc(dev, type, member, funcs, kind) alloc_panel(dev)
#define mutex_init(p) assert(++*(p) == 1)
#define kfree free
static void drm_panel_add(struct drm_panel *p) {
    assert(!published && owner->panel_lock && p->dev->of_node && p->refs == 1);
    published = p;
    ++p->refs;
}
static void drm_panel_put(struct drm_panel *p) {
    assert(p->refs > 0);
    if (!--p->refs) { assert(!published && --live == 0); free(p->container); }
}
static void drm_panel_remove(struct drm_panel *p) {
    assert(published == p);
    published = NULL;
    drm_panel_put(p);
}
static void dsi_panel_esd_config_deinit(int *p) {
    assert(!published && ++*p == 1 && ++cleaned == 1);
}
static int devm_add_action_or_reset(struct device *dev, void (*fn)(void *), void *p) {
    assert(dev == owner->parent && !release_action && p == owner);
    if (fault == 2) { fn(p); return -ENOMEM; }
    release_action = fn;
    return 0;
}
static void devm_release_action(struct device *dev, void (*fn)(void *), void *p) {
    assert(dev == owner->parent && fn == release_action && p == owner);
    release_action = NULL;
    fn(p);
}
static void detach_parent(void) {
    if (release_action) devm_release_action(owner->parent, release_action, owner);
    drm_panel_put(&owner->drm_panel);
    owner = NULL;
}
"""

ORDERS = r"""
static int cases, order[6];
static void exercise(void) {
    struct device dev = {};
    struct device_node node = {};
    for (int automatic = 0; automatic < 2; ++automatic) {
        cleaned = 0;
        struct dsi_panel *p = publish(&dev, &node);
        assert(p == owner && published->dev->of_node == &node);
        struct drm_panel *clients[5];
        for (int i = 0; i < 5; ++i) {
            clients[i] = published;
            ++published->refs;
        }
        for (int i = 0; i < 6; ++i) {
            int actor = order[i];
            if (actor == 5) {
                if (!automatic) dsi_panel_put(p);
                detach_parent();
                assert(!published && !release_action && cleaned == 1);
            } else {
                assert(clients[actor]->dev->of_node == &node);
                drm_panel_put(clients[actor]);
            }
            assert(live == (i < 5));
        }
        ++cases;
    }
}
static void permute(int at, int used) {
    if (at == 6) { exercise(); return; }
    for (int i = 0; i < 6; ++i) if (!(used & (1 << i))) {
        order[at] = i;
        permute(at + 1, used | (1 << i));
    }
}
int main(void) {
    struct device dev = {};
    struct device_node node = {};
    for (fault = 1; fault <= 2; ++fault) {
        assert(PTR_ERR(publish(&dev, &node)) == -ENOMEM);
        if (owner) detach_parent();
        assert(!published && !owner && !live && !release_action);
    }
    fault = 0;
    permute(0, 0);
    printf("panel release orders=%d live=%d\n", cases, live);
}
"""


def provider_source():
    get = functions(DSI, "dsi_panel_get")
    alloc = get[get.index("panel = devm_drm_panel_alloc("):get.index("dsi_panel_setup_vm_ops(")]
    publish = get[get.index("panel->drm_panel.dev ="):]
    return (PROVIDER + functions(DSI, "dsi_panel_unregister", "dsi_panel_put") + """
static struct dsi_panel *publish(struct device *parent, struct device_node *of_node) {
    int rc;
    struct dsi_panel *panel;
    char *new_panel_name = NULL;
""" + alloc + "panel->parent = parent;\n" + publish + ORDERS)


CONSUMER = PRELUDE + r"""
#define CONFIG_OPLUS_CHG_DRM_PANEL_NOTIFY 1
#define CONFIG_QCOM_PANEL_EVENT_NOTIFIER 1
#define pr_err(...) ((void)0)
#define pr_info(...) ((void)0)
#define msleep(t) assert(t == 200)
enum panel_event_notifier_client {
    PANEL_EVENT_NOTIFIER_CLIENT_PRIMARY_CHG, PANEL_EVENT_NOTIFIER_CLIENT_SECONDARY_CHG,
    PANEL_EVENT_NOTIFIER_CLIENT_PRIMARY_ONSCREENFINGERPRINT,
};
enum { PANEL_EVENT_NOTIFICATION_PRIMARY, PANEL_EVENT_NOTIFICATION_SECONDARY };
struct device_node { int refs, side; };
struct device { struct device_node *of_node; };
struct drm_panel { int refs; };
struct oplus_chg_comm {
    struct device *dev;
    struct { bool dual_panel_support; } config;
    struct drm_panel *active_panel, *active_panel_sec;
    void *notifier_cookie, *notifier_cookie_sec;
};
struct fp_dev { struct drm_panel *active_panel; void *notifier_cookie; bool is_panel_registered; };
static struct device_node nodes[3] = {{0,0},{0,0},{0,1}};
static struct drm_panel panels[2];
static int fault, registered[3];
static struct device_node *take(struct device_node *np) { ++np->refs; return np; }
static void of_node_put(struct device_node *np) { assert(--np->refs >= 0); }
static struct device_node *of_find_node_by_name(void *root, const char *s) {
    assert(!root && !strcmp(s, "oplus,dsi-display-dev"));
    return fault == 1 ? NULL : take(nodes);
}
#if CONFIG_DRM_PANEL_NOTIFY
static struct device_node *oplus_get_node_by_type(struct device_node *base) {
    return fault == 1 ? base : take(nodes);
}
#endif
static int of_count_phandle_with_args(struct device_node *np, const char *s, void *unused) {
    assert(np && !unused);
    return fault == 2 || (fault == 3 && strstr(s,"secondary")) ? 0 : 2;
}
static struct device_node *of_parse_phandle(struct device_node *np, const char *s, int i) {
    assert(np && i < 2);
    if (!i || fault == 4) return NULL;
    return take(&nodes[strstr(s,"secondary") ? 2 : 1]);
}
static struct drm_panel *of_drm_find_panel(struct device_node *np) {
    assert(np->refs);
    if (fault == 5 + np->side) return ERR_PTR(-EPROBE_DEFER);
    struct drm_panel *p = &panels[np->side];
    ++p->refs;
    return p;
}
static void drm_panel_put(struct drm_panel *p) {
    if (p) assert(--p->refs >= 0);
}
static int oplus_comm_panel_notifier_callback, fp_panel_notifier_callback;
static void *panel_event_notifier_register(int tag, int id, struct drm_panel *p, void *cb, void *d) {
    assert(p == &panels[tag] && p->refs && d && cb && !registered[id]);
    if (fault == 7 + tag) return ERR_PTR(-EEXIST);
    if (fault == 9 + tag) return NULL;
    ++registered[id];
    return &registered[id];
}
static void panel_event_notifier_unregister(void *cookie) {
    int *n = cookie;
    assert(panels[n == &registered[1]].refs && --*n == 0);
}
static void clean(void) {
    for (int i = 0; i < 3; ++i) assert(!nodes[i].refs && !registered[i]);
    assert(!panels[0].refs && !panels[1].refs);
}
"""

RETRIES = r"""
int main(void) {
    struct device_node base = {};
    struct device dev = { &base };
    struct oplus_chg_comm c = { .dev = &dev };
    struct fp_dev f = {};
    for (int i = 0; i <= 10; ++i) {
        for (int dual = 0; dual <= 1; ++dual) {
            fault = i;
            c.config.dual_panel_support = dual;
            int r = oplus_comm_register_lcd_notify(&c);
            if (i == 5) assert(r == -EPROBE_DEFER);
            if (i == 7) assert(r == -EEXIST);
            if (i == 9) assert(r == -EINVAL);
#if !CONFIG_DRM_PANEL_NOTIFY
            if (dual && i == 6) assert(r == -EPROBE_DEFER);
            if (dual && i == 8) assert(r == -EEXIST);
            if (dual && i == 10) assert(r == -EINVAL);
#endif
            if (r < 0) clean();
            oplus_comm_unregister_panels(&c);
            clean();
            fault = 0;
            assert(!oplus_comm_register_lcd_notify(&c));
            assert(registered[0] && registered[1] == (dual && !CONFIG_DRM_PANEL_NOTIFY));
            oplus_comm_unregister_panels(&c);
            clean();
        }
        fault = i;
        int status = fp_panel_event_notifier_register(&f);
        if (i == 4 || i == 5 || i == 7 || i == 9) {
            assert(status < 0 && !f.is_panel_registered);
            clean();
        }
        fp_panel_event_notifier_unregister(&f);
        clean();
        fault = 0;
        assert(!fp_panel_event_notifier_register(&f) && registered[2]);
        assert(!fp_panel_event_notifier_register(&f) && panels[0].refs == 1);
        fp_panel_event_notifier_unregister(&f);
        clean();
    }
    puts("display notification retries=33 live=0");
}
"""


class PanelRefs(unittest.TestCase):
    def test_provider(self):
        self.assertEqual(check(provider_source()), "panel release orders=1440 live=0")

    def test_consumers(self):
        code = CONSUMER + functions(CHARGE, "oplus_comm_find_panel", "oplus_comm_unregister_panels",
                                    "oplus_comm_register_lcd_notify")
        code += functions(DISPLAY, "fp_check_panel_dt", "fp_panel_event_notifier_unregister",
                          "fp_panel_event_notifier_register") + RETRIES
        for mode in (0, 1):
            with self.subTest(mode=mode):
                self.assertEqual(check(code, f"-DCONFIG_DRM_PANEL_NOTIFY={mode}"),
                                 "display notification retries=33 live=0")
