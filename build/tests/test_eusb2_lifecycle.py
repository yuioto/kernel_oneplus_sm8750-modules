# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the M31 platform callbacks with deterministic publication and removal hooks."""
import unittest

from test_charging import BASE, check, declaration
from test_eusb2 import MODULES, USB, translation_unit
from test_lpm import functions

TYPES = r"""
#include <pthread.h>
#include <stdlib.h>
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x,v) ((x) = (v))
#define ARRAY_SIZE(a) (sizeof(a) / sizeof(*(a)))
#define IS_ERR(x) ((uintptr_t)(x) >= (uintptr_t)-4095)
#define PTR_ERR(x) ((int)(intptr_t)(x))
#define GFP_KERNEL 0
#define IORESOURCE_MEM 0
#define EUD_SPOOF_DISCONNECT BIT(2)
#define PHY_SUS_OVERRIDE BIT(8)
#define USB_PHY_TYPE_USB2 2
#define POWER_SUPPLY_PROP_INPUT_CURRENT_LIMIT 1
#define __iomem
#define GENMASK(h, l) ((BIT((h) + 1) - 1) & ~(BIT(l) - 1))
#define U8_MAX UINT8_MAX
#define __ffs(v) __builtin_ctz(v)
typedef uint64_t phys_addr_t;
enum usb_device_speed { SPEED_HIGH };
struct device { int of_node; };
struct platform_device { struct device dev; void *data; };
struct resource { int start; };
struct clk { int refs; };
struct usb_phy {
    struct device *dev;
    unsigned int flags, type;
    const char *label;
    int (*init)(struct usb_phy *);
    int (*set_suspend)(struct usb_phy *, int);
    int (*set_power)(struct usb_phy *, unsigned int);
    int (*notify_connect)(struct usb_phy *, enum usb_device_speed);
    int (*notify_disconnect)(struct usb_phy *, enum usb_device_speed);
};
struct work_struct { void (*fn)(struct work_struct *); bool pending, disabled; };
struct mutex { pthread_mutex_t m; };
#define mutex_init(p) assert(!pthread_mutex_init(&(p)->m, NULL))
static inline struct mutex *take(struct mutex *m)
{
    assert(!pthread_mutex_lock(&m->m));
    return m;
}
static inline void drop(struct mutex **m) { assert(!pthread_mutex_unlock(&(*m)->m)); }
#define guard(name) struct mutex *locked __attribute__((cleanup(drop))) = take
struct power_supply { int refs, last, writes; };
union power_supply_propval { int intval; };
struct dentry { bool live; };
"""


STUBS = r"""
static struct clk src, ref;
static struct platform_device pdev;
static struct resource resource;
static struct power_supply psy;
static struct dentry entry;
static u32 mmio[0x29c / 4];
static int configs, fail_at, mismatches, ref_hz, gate_drops;
static bool after_write;
#define clk_get_rate(c) ((c) == &src ? (unsigned long)ref_hz : 0UL)
#define pr_err(...) (++mismatches)
static u32 readl_relaxed(void *addr)
{
    u32 *p = addr;
    assert(p >= mmio && p < mmio + ARRAY_SIZE(mmio));
    bool fail = after_write && fail_at && configs == fail_at;
    after_write = false;
    if (fail) fail_at = 0;
    return *p ^ (fail ? 0xff : 0);
}
static void writel_relaxed(u32 val, void *addr)
{
    u32 *p = addr;
    assert(p >= mmio && p < mmio + ARRAY_SIZE(mmio));
    *p = val;
    after_write = true;
    ++configs;
}
static int clk_calls, fail_clk, no_ref, keepalive, add_error, lookup_error, property_error;
static int on_publish, on_remove, on_put, published, phy_resets, issue;
static int work_bad, clk_bad, late_work, stale_vote, early_init, cold_leak, wrong_ret, suspend_leak;
static int failed_lookup, supply_gets, supply_puts;
static inline int clk_prepare_enable(struct clk *c)
{
    if (!c) return 0;
    if (++clk_calls == fail_clk) return -EIO;
    ++c->refs;
    return 0;
}
static void clk_disable_unprepare(struct clk *c)
{
    if (!c) return;
    if (!c->refs) ++clk_bad;
    else if (!--c->refs && c == &ref) ++gate_drops;
}
static void init_work(struct work_struct *w, void (*fn)(struct work_struct *))
{
    assert(!w->fn);
    w->fn = fn;
}
#define INIT_WORK(w,fn) init_work(w,fn)
static bool schedule_work(struct work_struct *w)
{
    if (!w->fn) { ++work_bad; return false; }
    if (w->disabled || w->pending) return false;
    w->pending = true;
    return true;
}
static void flush_work(struct work_struct *w)
{
    if (w->pending) {
        w->pending = false;
        w->fn(w);
    }
    if (issue) {
        issue = 0;
        phy.phy.set_power(&phy.phy, 320);
    }
}
static inline void disable_work_sync(struct work_struct *w)
{
    w->disabled = true;
    w->pending = false;
}
static struct power_supply *power_supply_get_by_name(const char *name)
{
    assert(!strcmp(name, "usb") && !psy.refs);
    if (lookup_error) { ++failed_lookup; return NULL; }
    ++supply_gets;
    ++psy.refs;
    return &psy;
}
static int power_supply_set_property(struct power_supply *p, int prop,
                                     const union power_supply_propval *v)
{
    assert(p == &psy && p->refs == 1 && prop == POWER_SUPPLY_PROP_INPUT_CURRENT_LIMIT);
    p->last = v->intval;
    ++p->writes;
    return property_error;
}
static void power_supply_put(struct power_supply *p)
{
    assert(p == &psy && p->refs-- == 1);
    ++supply_puts;
    if (on_put) phy.phy.set_power(&phy.phy, 420);
}
static void platform_set_drvdata(struct platform_device *d, void *v) { d->data = v; }
static void *platform_get_drvdata(struct platform_device *d) { return d->data; }
static void *devm_kzalloc(void *d, size_t n, int f) { return &phy; }
#define of_device_get_match_data(d) (&m31_eusb_phy_cfg)
#define devm_usb_get_repeater_by_phandle(d,p,i) (&er.ur)
#define platform_get_resource_byname(p,t,n) (&resource)
#define devm_ioremap_resource(d,r) ((void *)mmio)
#define devm_clk_get(d,n) (&src)
#define devm_clk_get_optional(d,n) (no_ref ? NULL : &ref)
#define devm_reset_control_get(d,n) NULL
#define devm_regulator_get(d,n) (&rails[!strcmp(n,"vdd") ? 1 : !strcmp(n,"vdda12") ? 2 : 0])
static int vdd_cells, tune_bytes, tune_error;
static u32 tuning[260];
static bool no_mem;
#define of_property_count_u8_elems(node,name) tune_bytes
#define devm_kcalloc(d,n,sz,g) (no_mem ? NULL : (void *)tuning)
static int of_property_read_variable_u32_array(int node, const char *name,
                                                void *buf, int min, int max)
{
    if (!strcmp(name, "qcom,vdd-voltage-level")) {
        const u32 levels[] = { 0, 880000, 880000 };
        assert(max == 3);
        if (vdd_cells < 0) return vdd_cells;
        if (vdd_cells < min || vdd_cells > max) return -EOVERFLOW;
        memcpy(buf, levels, vdd_cells * sizeof(u32));
        return vdd_cells;
    }
    assert(!strcmp(name, "qcom,param-override-seq") || !strcmp(name, "qcom,host-param-override-seq"));
    if (tune_error) return tune_error;
    assert(tune_bytes == max * 4 && max <= 260);
    for (int i = 0; i < max; ++i) ((u32 *)buf)[i] = i;
    return max;
}
#define dev_name(dev) "88e3000.hsphy"
#define debugfs_create_dir(n,p) (entry.live = true, &entry)
#define debugfs_create_x8(...) ((void)0)
static void debugfs_remove_recursive(struct dentry *d) { assert(d->live); d->live = false; }
#define is_eud_debug_mode_active(p) (keepalive)
#define qcom_scm_io_writel(a,b) ((void)0)
static int reset_step, deasserts;
static int reset_control_assert(struct reset_control *r)
{
    ++phy_resets;
    return reset_step == 1 ? -EREMOTEIO : 0;
}
static int reset_control_deassert(struct reset_control *r)
{
    ++deasserts;
    return reset_step == 2 ? -ETIMEDOUT : 0;
}
static int usb_add_phy_dev(struct usb_phy *u)
{
    assert(!published && u == &phy.phy);
    if (add_error) return add_error;
    published = 1;
    if (on_publish) {
        if (phy.xcfgi_39_32 != 255 || phy.xcfgi_71_64 != 255 ||
            phy.xcfgi_31_24 != 255 || phy.xcfgi_7_0 != 255) ++early_init;
        if (keepalive && (!phy.power_enabled || !er.power_enabled || !src.refs)) ++early_init;
        assert(!u->set_power(u, 240));
    }
    return 0;
}
static void usb_remove_phy(struct usb_phy *u)
{
    assert(published && u == &phy.phy);
    if (on_remove) u->set_power(u, 0);
    published = 0;
}
"""


CASES = r"""
static void setup(void)
{
    start();
    configs = fail_at = mismatches = 0;
    after_write = false;
    memset(mmio, 0, sizeof(mmio));
    ref_hz = 38400000;
    vdd_cells = 3;
    tune_bytes = -EINVAL;
    tune_error = no_mem = 0;
    src = ref = (struct clk){};
    pdev = (struct platform_device){};
    entry = (struct dentry){};
    psy = (struct power_supply){};
    clk_calls = fail_clk = no_ref = keepalive = add_error = lookup_error = property_error = 0;
    on_publish = on_remove = on_put = published = phy_resets = issue = 0;
}
static struct usb_phy *bind_phy(void)
{
    assert(!msm_m31_eusb2_phy_probe(&pdev));
    assert(published && pdev.data == &phy && entry.live);
    return &phy.phy;
}
static void unbind(void)
{
    msm_m31_eusb2_phy_remove(&pdev);
    if (phy.vbus_draw_work.pending) ++late_work;
    if (src.refs || ref.refs || enables != disables || phy.power_enabled || er.power_enabled) ++stale_vote;
    assert(!published && !entry.live && !psy.refs);
#ifdef SERIALIZED
    assert(!pthread_mutex_destroy(&phy.lock.m));
#endif
}
static void work_paths(void)
{
    for (int active = 0; active <= 1; ++active) {
        setup();
        on_publish = 1;
        keepalive = active;
        bind_phy();
        flush_work(&phy.vbus_draw_work);
        if (psy.last != 240000) ++work_bad;
        unbind();
    }
    for (int mask = 0; mask < 8; ++mask) {
        setup();
        struct usb_phy *u = bind_phy();
        lookup_error = 1;
        u->set_power(u, 100);
        flush_work(&phy.vbus_draw_work);
        assert(!psy.refs && !psy.writes);
        lookup_error = 0;
        property_error = -EIO;
        u->notify_connect(u, SPEED_HIGH);
        u->set_power(u, 100);
        u->set_power(u, 500);
        u->set_power(u, 0);
        flush_work(&phy.vbus_draw_work);
        assert(psy.last == 500000 && psy.refs == 1 && psy.writes == 1);
        property_error = 0;
        u->notify_disconnect(u, SPEED_HIGH);
        u->set_power(u, 0);
        on_remove = mask & 1;
        on_put = mask & 2;
        issue = mask & 4;
        unbind();
        if (psy.last || psy.writes != 2) ++work_bad;
    }
    assert(supply_gets == supply_puts && failed_lookup == 8);
}
static void clk_paths(void)
{
    for (int optional = 0; optional < 2; ++optional) {
        for (int state = 0; state < 5; ++state) {
            setup();
            no_ref = optional;
            struct usb_phy *u = bind_phy();
            if (state) {
                assert(!u->init(u));
                assert(src.refs == 1 && ref.refs == !optional && enables == 5);
            }
            if (state >= 2) {
                u->notify_connect(u, SPEED_HIGH);
                assert(!u->set_suspend(u, 1));
                assert(!u->set_suspend(u, 1));
                assert(!src.refs && ref.refs == !optional && enables == 5);
            }
            if (state >= 3) {
                assert(!u->set_suspend(u, 0));
                assert(src.refs == 1 && ref.refs == 2 * !optional);
            }
            if (state == 4) {
                u->notify_disconnect(u, SPEED_HIGH);
                assert(!u->set_suspend(u, 1));
                assert(!u->set_suspend(u, 1));
                released();
                assert(!src.refs && !ref.refs);
            }
            unbind();
        }
    }
    setup();
    struct usb_phy *u = bind_phy();
    assert(!u->init(u));
    u->notify_connect(u, SPEED_HIGH);
    gate_drops = 0;
    fail_clk = clk_calls + 1;
    if (u->set_suspend(u, 1) != -EIO || phy.ref_clk_enable ||
        src.refs != 1 || ref.refs != 1 || !phy.clocks_enabled) ++wrong_ret;
    fail_clk = 0;
    if (u->set_suspend(u, 1) || ref.refs != 1 || !phy.ref_clk_enable) ++wrong_ret;
    assert(!gate_drops && !src.refs && ref.refs == 1);
    fail_clk = clk_calls + 2;
    if (u->set_suspend(u, 0) != -EIO || src.refs || ref.refs != 1) ++wrong_ret;
    unbind();
}
static void write_failure_lifecycle(void)
{
    for (int active = 0; active <= 1; ++active) {
        for (int i = 1; i <= 4; ++i) {
            setup();
            struct usb_phy *u = bind_phy();
            keepalive = active;
            bad_write = i;
            assert(u->init(u) == -EREMOTEIO);
            assert(!phy_resets && !reads && !src.refs && !ref.refs && !phy.repeater_powered);
            released();
            clear_io();
            assert(!u->init(u));
            int clocks = src.refs + ref.refs, refs = enables, old = phy_resets;
            clear_io();
            bad_write = i;
            assert(u->init(u) == -EREMOTEIO && !reads && old == phy_resets);
            assert(phy.power_enabled && phy.repeater_powered && er.power_enabled);
            assert(enables == refs && enables - disables == 5 && src.refs + ref.refs == clocks);
            clear_io();
            assert(!u->init(u));
            unbind();
            released();
        }
    }
    puts("cold and repeated register write failures passed");
}
static void reset_paths(void)
{
    for (int mode = 0; mode < 4; ++mode) {
        for (int step = 1; step <= 2; ++step) {
            setup();
            struct usb_phy *u = bind_phy();
            if (mode == 1 || mode == 2) {
                assert(!u->init(u));
                if (mode == 2) {
                    assert(!u->notify_connect(u, SPEED_HIGH));
                    assert(!u->set_suspend(u, 1));
                }
            } else if (mode == 3) {
                assert(!u->set_suspend(u, 0));
            }
            int votes = enables - disables, s = src.refs, r = ref.refs;
            int old = deasserts, cfg = configs;
            bool clocks = phy.clocks_enabled;
            clear_io();
            reset_step = step;
            assert(u->init(u) == (step == 1 ? -EREMOTEIO : -ETIMEDOUT));
            assert(configs == cfg && deasserts == old + (step == 2));
            assert(src.refs == s && ref.refs == r && phy.clocks_enabled == clocks);
            assert(enables - disables == votes && phy.power_enabled == !!votes);
            assert(phy.repeater_powered == !!votes);
            reset_step = 0;
            clear_io();
            assert(!u->init(u) && configs == cfg + 18);
            unbind();
            released();
        }
    }
    puts("8 M31 reset failure paths passed");
}
static void readback_paths(void)
{
    int bad = 0, tested = 0, invalid = 0;
    const int rates[] = { 19200000, 38400000 };
    for (int rate = 0; rate < 2; ++rate)
    for (int host = 0; host < 2; ++host)
    for (int tuning = 0; tuning < 2; ++tuning)
    for (int mode = 0; mode < 4; ++mode) {
        int total = tuning ? 22 : 18;
        for (int step = 1; step <= total; ++step) {
            setup();
            ref_hz = rates[rate];
            struct usb_phy *u = bind_phy();
            u->flags = host ? PHY_HOST_MODE : 0;
            if (tuning) {
                phy.xcfgi_39_32 = 1;
                phy.xcfgi_71_64 = 11;
                phy.xcfgi_31_24 = 7;
                phy.xcfgi_7_0 = 3;
            }
            if (mode == 1 || mode == 2) {
                assert(!u->init(u));
                if (mode == 2) {
                    assert(!u->notify_connect(u, SPEED_HIGH));
                    assert(!u->set_suspend(u, 1));
                }
            } else if (mode == 3) {
                assert(!u->set_suspend(u, 0));
            }
            int votes = enables - disables, s = src.refs, r = ref.refs;
            bool clocks = phy.clocks_enabled;
            clear_io();
            fail_at = step;
            configs = mismatches = 0;
            int ret = u->init(u);
            assert(!fail_at && mismatches == 1);
            if (!ret) bad++;
            else {
                assert(ret == -EIO && configs == step);
                assert(src.refs == s && ref.refs == r && phy.clocks_enabled == clocks);
                assert(enables - disables == votes && phy.power_enabled == !!votes);
                assert(phy.repeater_powered == !!votes);
            }
            clear_io();
            configs = mismatches = 0;
            assert(!u->init(u) && configs == total && !mismatches);
            assert((mmio[0x54 / 4] & 0x70) == (rate ? 0x60 : 0x40));
            unbind();
            released();
            tested++;
        }
    }
    const int unsupported[] = { 0, 24000000, 76800000 };
    for (int i = 0; i < 3; ++i) {
        setup();
        struct usb_phy *u = bind_phy();
        ref_hz = unsupported[i];
        int ret = u->init(u);
        if (!ret) invalid++;
        else {
            assert(ret == -EINVAL && !src.refs && !ref.refs);
            released();
        }
        clear_io();
        ref_hz = 38400000;
        assert(!u->init(u) && (mmio[0x54 / 4] & 0x70) == 0x60);
        unbind();
        released();
    }
    printf("M31 accepted readback=%d/%d unsupported=%d/3\n", bad, tested, invalid);
}
static void probe_properties(void)
{
    for (int cells = -1; cells <= 4; ++cells) {
        setup();
        vdd_cells = cells < 0 ? -ENODATA : cells;
        if (cells == 3) {
            bind_phy();
            assert(phy.vdd_levels[1] == 880000 && phy.vdd_levels[2] == 880000);
            assert(!phy.param_override_seq_cnt && !phy.param_override_seq);
            unbind();
        } else {
            assert(msm_m31_eusb2_phy_probe(&pdev) == (cells < 0 ? -ENODATA : -EOVERFLOW));
            assert(!entry.live && !published);
        }
    }
    for (int bytes = 1; bytes <= 16; ++bytes) {
        setup();
        tune_bytes = bytes;
        if (bytes % 8) {
            assert(msm_m31_eusb2_phy_probe(&pdev) == -EINVAL);
            assert(!published && !phy.param_override_seq);
        } else {
            bind_phy();
            assert(phy.param_override_seq_cnt == bytes/4);
            assert(phy.param_override_seq[bytes/4-1] == (u32)(bytes/4-1));
            unbind();
        }
    }
    for (int i = 0; i < 3; ++i) {
        setup();
        tune_bytes = 8;
        no_mem = i == 0;
        tune_error = i == 1 ? -EINVAL : -EIO;
        assert(msm_m31_eusb2_phy_probe(&pdev) == (no_mem ? -ENOMEM : tune_error));
        assert(!published && !phy.param_override_seq_cnt && !phy.param_override_seq);
    }
    setup();
    tune_bytes = 256 * 4;
    assert(!msm_eusb2_read_overrides(&pdev.dev, "qcom,host-param-override-seq",
                                     &er.host_param_override_seq, &er.host_param_override_seq_cnt));
    assert(er.host_param_override_seq_cnt == 256 && er.host_param_override_seq[255] == 255);
    puts("26 USB DT property cases passed");
}
static void supply_errors(void)
{
    for (int step = 1; step <= 15; ++step) {
        for (int mode = 0; mode <= 2; ++mode) {
            setup();
            struct usb_phy *u = bind_phy();
            assert(!u->init(u));
            fail_release = step;
            if (mode != 2) {
                assert(u->set_suspend(u, 1) == -EREMOTEIO);
                assert(!src.refs && !ref.refs && !phy.detect);
                clear_io();
                if (mode == 1) {
                    assert(!u->set_suspend(u, 1));
                    released();
                }
                assert(!u->init(u) && enables - disables == 5);
                assert(!u->set_suspend(u, 1));
                released();
            }
            unbind();
            assert(releases >= step && !phy.repeater_cleanup);
            released();
        }
        for (int fail = 1; fail < step; ++fail) {
            setup();
            struct usb_phy *u = bind_phy();
            fail_op = step;
            fail_release = fail;
            assert(u->init(u) == -EIO && releases >= fail);
            assert(!phy.detect && !src.refs && !ref.refs);
            clear_io();
            assert(!u->init(u) && enables - disables == 5);
            unbind();
            released();
        }
    }
    puts("45 release retries and 105 failed activation and rollback combinations passed");
}
static void errors(void)
{
    for (int i = 1; i <= 19; ++i) {
        setup();
        struct usb_phy *u = bind_phy();
        if (i <= 15) fail_op = i;
        if (i == 16) reset_error = -EREMOTEIO;
        if (i == 17) ready_on = 0;
        if (i > 17) fail_clk = i - 17;
        if (u->init(u) >= 0 || phy_resets) ++wrong_ret;
        if (enables != disables || src.refs || ref.refs) ++cold_leak;
        clear_io();
        fail_clk = 0;
        assert(!u->init(u));
        assert(enables - disables == 5);
        clear_io();
        reset_error = -EIO;
        assert(u->init(u) == -EIO);
        assert(phy.power_enabled && er.power_enabled && enables - disables == 5);
        clear_io();
        assert(!u->init(u));
        unbind();
    }
    for (int i = 1; i <= 19; ++i) {
        setup();
        struct usb_phy *u = bind_phy();
        keepalive = 1;
        if (i <= 15) fail_op = i;
        if (i == 16) reset_error = -EREMOTEIO;
        if (i == 17) ready_on = 0;
        if (i > 17) fail_clk = i - 17;
        assert(u->init(u) < 0);
        assert(!phy.power_enabled && !phy.clocks_enabled && !phy.repeater_powered);
        assert(!src.refs && !ref.refs && enables == disables);
        clear_io();
        fail_clk = 0;
        assert(!u->init(u));
        int old_src = src.refs, old_ref = ref.refs;
        reset_error = -EIO;
        assert(u->init(u) == -EIO);
        assert(phy.power_enabled && phy.clocks_enabled && phy.repeater_powered);
        assert(src.refs == old_src && ref.refs == old_ref && enables - disables == 5);
        clear_io();
        assert(!u->init(u));
        unbind();
    }
    for (int i = 0; i <= 19; ++i) {
        setup();
        add_error = -EAGAIN;
        keepalive = 1;
        if (i <= 15) fail_op = i;
        if (i == 16) reset_error = -EIO;
        if (i == 17) ready_on = 0;
        if (i > 17) fail_clk = i - 17;
        assert(msm_m31_eusb2_phy_probe(&pdev) == -EAGAIN);
        assert(!published && !entry.live && !src.refs && !ref.refs);
        released();
#ifdef SERIALIZED
        assert(!pthread_mutex_destroy(&phy.lock.m));
#endif
    }
}
static void suspend_after_reinit(void)
{
    setup();
    struct usb_phy *u = bind_phy();
    assert(!u->init(u));
    u->notify_connect(u, SPEED_HIGH);
    assert(!u->set_suspend(u, 1) && !src.refs && ref.refs == 1);
    clear_io();
    assert(!u->init(u) && src.refs == 1 && ref.refs == 2);
    assert(!u->set_suspend(u, 1));
    if (src.refs || ref.refs != 1) ++suspend_leak;
    unbind();
}
static void suspended_detach(void)
{
    for (int spoof = 0; spoof <= 1; ++spoof) {
        setup();
        struct usb_phy *u = bind_phy();
        assert(!u->init(u));
        if (spoof) u->flags = EUD_SPOOF_DISCONNECT;
        else u->notify_connect(u, SPEED_HIGH);
        assert(!u->set_suspend(u, 1) && er.power_enabled);
        if (spoof) u->flags = PHY_SUS_OVERRIDE;
        else u->notify_disconnect(u, SPEED_HIGH);
        assert(!u->set_suspend(u, 1));
        if (src.refs || ref.refs || enables != disables) ++suspend_leak;
        unbind();
    }
}
#ifdef SERIALIZED
static pthread_barrier_t barrier;
static int init_result;
static void *run_init(void *data)
{
    struct usb_phy *u = data;
    pthread_barrier_wait(&barrier);
    init_result = u->init(u);
    return NULL;
}
static void remove_races(void)
{
    for (int i = 0; i < 128; ++i) {
        setup();
        struct usb_phy *u = bind_phy();
        pthread_t thread;
        assert(!pthread_barrier_init(&barrier, NULL, 2));
        assert(!pthread_create(&thread, NULL, run_init, u));
        pthread_barrier_wait(&barrier);
        msm_m31_eusb2_phy_remove(&pdev);
        assert(!pthread_join(thread, NULL));
        assert(!pthread_barrier_destroy(&barrier));
        assert(!init_result || init_result == -ENODEV);
        /* The fixture retains the object only until the final devres release. */
        assert(u->init(u) == -ENODEV && u->set_suspend(u, 0) == -ENODEV);
        u->set_power(u, 900);
        assert(!phy.vbus_draw_work.pending && !psy.refs && !src.refs && !ref.refs);
        assert(!published && !entry.live);
        released();
        assert(!pthread_mutex_destroy(&phy.lock.m));
    }
    puts("128 init/remove races passed");
}
#endif

int main(void)
{
#ifdef SERIALIZED
    remove_races();
#endif
    work_paths();
    clk_paths();
    errors();
    reset_paths();
    readback_paths();
    supply_errors();
    probe_properties();
    write_failure_lifecycle();
    suspended_detach();
    suspend_after_reinit();
    printf("unready=%d bad_work=%d after_drain=%d unmatched_clock=%d active_on_remove=%d "
           "bad_status=%d cold_leak=%d suspended_detach=%d\n",
           early_init, work_bad, late_work, clk_bad, stale_vote, wrong_ret, cold_leak, suspend_leak);
    return 0;
}
"""


def lifecycle(source, modules):
    phy = (source / USB / 'phy/phy-msm-m31-eusb2.c').read_text()
    code = translation_unit(source, modules).split('static void power_paths(void)')[0]
    real_phy = declaration(phy, "struct m31_eusb2_phy")
    real_phy = real_phy.removesuffix("};") + "bool detect;\n};"
    tables = phy[phy.index('#define USB_PHY_UTMI_CTRL0'):phy.index('struct m31_eusb2_phy {')]
    code = code.replace(declaration(code, 'struct m31_eusb2_phy'), TYPES + tables + real_phy)
    code = code.replace('assert(lo == 10 && hi == 20);',
                        'if ((lo == 1500 && hi == 2000) || (lo == 100 && hi == 150)) return;\n    assert(lo == 10 && hi == 20);')
    callbacks = ['phy_reset', 'phy_clocks', 'repeater_powerdown', 'phy_keepalive', 'phy_powerdown', 'phy_init',
                 'phy_set_suspend', 'phy_notify_connect', 'phy_notify_disconnect',
                 'phy_vbus_draw_work', 'phy_set_power', 'phy_create_debugfs',
                 'phy_probe', 'phy_remove']
    names = ['msm_m31_eusb2_' + fn for fn in callbacks if 'msm_m31_eusb2_' + fn + '(' in phy]
    names[:0] = ['msm_m31_eusb2_write_readback', 'eusb2_phy_write_seq', 'msm_m31_eusb2_tune_field',
                 'msm_m31_eusb2_parameter_override', 'msm_m31_eusb2_ref_clk_init',
                 'msm_m31_eusb2_phy_write_configs']
    params = (source / USB / 'msm-eusb2-params.h').read_text()
    read_pairs = functions(params, 'msm_eusb2_read_overrides')
    return '\n'.join([code, STUBS, read_pairs, functions(phy, *names), CASES])


class M31Lifecycle(unittest.TestCase):
    def test_lifetime(self):
        code = lifecycle(MODULES, BASE)
        for oplus in (False, True):
            with self.subTest(oplus=oplus):
                flags = ["-DOPLUS_FEATURE_CHG_BASIC"] if oplus else []
                result = check(code, "-Wno-unused-parameter", "-Wno-unused-function",
                               "-DSERIALIZED", "-pthread", *flags)
                self.assertIn("128 init/remove races passed", result)
                self.assertIn("8 M31 reset failure paths passed", result)
                self.assertIn("M31 accepted readback=0/640 unsupported=0/3", result)
                self.assertIn("26 USB DT property cases passed", result)
                self.assertIn("45 release retries and 105 failed activation and rollback combinations passed", result)
                self.assertIn("unready=0 bad_work=0 after_drain=0 unmatched_clock=0 "
                              "active_on_remove=0 bad_status=0 cold_leak=0 suspended_detach=0", result)
