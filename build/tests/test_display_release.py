# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the display resources that must retire before the last DRM close."""
import unittest

from test_charging import BASE, PRELUDE, check
from test_lpm import functions

MSM = BASE / "qcom/opensource/display-drivers/msm"
SDE = MSM / "sde"
WB = (SDE / "sde_encoder_phys_wb.c").read_text()
ENC = (SDE / "sde_encoder.c").read_text()
KMS = (SDE / "sde_kms.c").read_text()
CRTC = (SDE / "sde_crtc.c").read_text()

SHIM = PRELUDE + r"""
#include <stdlib.h>
#define SDE_IOMMU_DOMAIN_UNSECURE 0
#define SDE_MAX_PLANES 4
#define SDE_ERROR(...)
#define SDE_DEBUG(...)
#define IS_ERR_OR_NULL(p) (!(p) || (uintptr_t)(p) >= (uintptr_t)-4095)
#define PTR_ERR(p) ((intptr_t)(p))
#define mutex_lock(p) assert(!(*(p))++)
#define mutex_unlock(p) assert((*(p))-- == 1)
#define to_sde_encoder_virt(p) ((struct sde_encoder_virt *)(p))
#define to_sde_encoder_phys_wb(p) ((struct sde_encoder_phys_wb *)(p))
#define to_sde_crtc(p) ((struct sde_crtc *)(p))
struct drm_device { int unused; };
struct drm_crtc { int unused; };
struct sde_crtc {
    struct drm_crtc base;
    int *sysfs_dev, *vsync_event_sf, *retire_frame_event_sf;
};
struct drm_encoder;
struct funcs { void (*destroy)(struct drm_encoder *); };
struct drm_encoder { struct funcs *funcs; };
struct msm_gem_address_space { int pins; };
struct sde_kms { struct msm_gem_address_space *aspace[1]; struct drm_device *dev; };
struct sde_encoder_phys {
    struct { void (*destroy)(struct sde_encoder_phys *); } ops;
    struct drm_encoder *parent;
    struct sde_kms *sde_kms;
};
struct sde_encoder_virt {
    struct drm_encoder base;
    struct sde_encoder_phys *phys_encs[3];
    int *rsc_client;
    int enc_lock;
};
struct msm_drm_private {
    unsigned num_crtcs, num_encoders;
    struct drm_crtc *crtcs[1];
    struct drm_encoder *encoders[2];
};
struct drm_framebuffer { int refs, registered; };
struct drm_gem_object { int refs; };
struct sde_encoder_phys_wb {
    struct sde_encoder_phys base;
    struct msm_gem_address_space *wb_aspace, *old_aspace;
    struct drm_framebuffer *fb_disable, *old_fb, *wb_fb;
    struct drm_gem_object *bo_disable[4];
};
struct drm_mode_fb_cmd2 { uint32_t pixel_format, width, height, pitches[4], modifier[4]; };
struct drm_format_info { int num_planes, cpp[4]; };
static struct drm_format_info rgb = {1,{3}};
static struct drm_framebuffer private_fb;
static struct drm_gem_object gem;
static int live, fail;
#define sde_format_get_framebuffer_size(f,w,h,p,m) ((w)*(h)*3)
#define drm_get_format_info(d,f,m) (assert(phys_enc->sde_kms->dev == (d)), &rgb)
#define msm_gem_new(d,n,f) (fail == 1 ? NULL : (++gem.refs, &gem))
static void drm_gem_object_put(struct drm_gem_object *g) { assert(live && g->refs-- == 1); }
static struct drm_framebuffer *msm_framebuffer_init(struct drm_device *d, struct drm_mode_fb_cmd2 *m,
                                                    struct drm_gem_object **obj) {
    assert(live && d && m->pitches[0] == 6 && obj[0] == &gem && gem.refs == 1);
    if (fail == 2) return NULL;
    assert(!private_fb.refs && !private_fb.registered);
    private_fb = (struct drm_framebuffer){1,1};
    return &private_fb;
}
static int msm_framebuffer_prepare(struct drm_framebuffer *fb, struct msm_gem_address_space *a) {
    assert(live && fb->refs);
    if (fail == 3) return -EIO;
    ++a->pins;
    return 0;
}
static void msm_framebuffer_cleanup(struct drm_framebuffer *fb, struct msm_gem_address_space *a) {
    assert(live && fb->refs && a->pins-- > 0);
}
static void drm_framebuffer_unregister_private(struct drm_framebuffer *fb) {
    assert(live && fb == &private_fb && fb->registered-- == 1);
}
static void drm_framebuffer_put(struct drm_framebuffer *fb) {
    assert(live && fb->refs-- > 0);
    if (!fb->refs && fb == &private_fb) {
        assert(!fb->registered);
        drm_gem_object_put(&gem);
    }
}
static void drop(int *p) { assert(live && p && (*p)-- == 1); }
#define device_unregister drop
#define sysfs_put drop
#define sde_rsc_client_destroy drop
static void sde_encoder_destroy(struct drm_encoder *e) { (void)e; abort(); }
#define kfree free
"""

CHECK = r"""
int main(void) {
    struct drm_device dev = {};
    struct msm_gem_address_space a = {};
    struct sde_kms kms = {{&a}, &dev};
    struct funcs main_ops = {sde_encoder_destroy}, other_ops = {};
    struct drm_encoder other = {&other_ops};
    for (unsigned mask = 0; mask < 64; ++mask) {
        for (fail = 0; fail < 4; ++fail) {
            live = 1;
            int held[4] = {!!(mask & 1), !!(mask & 2), !!(mask & 4), !!(mask & 8)};
            struct sde_crtc c = { .sysfs_dev = held[0] ? held : NULL,
                .vsync_event_sf = held[1] ? held+1 : NULL,
                .retire_frame_event_sf = held[2] ? held+2 : NULL };
            struct sde_encoder_virt e = { .base = {&main_ops}, .rsc_client = held[3] ? held+3 : NULL };
            struct sde_encoder_phys ordinary = {};
            struct sde_encoder_phys_wb *w = calloc(1, sizeof(*w));
            w->base = (struct sde_encoder_phys){{sde_encoder_phys_wb_destroy}, &e.base, &kms};
            e.phys_encs[0] = &ordinary;
            e.phys_encs[2] = &w->base;
            struct msm_drm_private priv = {1,2,{&c.base},{&e.base,&other}};
            int rc = _sde_encoder_phys_wb_init_internal_fb(w, 1, 2, 1, 6);
            assert(rc == (!fail ? 0 : fail == 3 ? -EIO : -ENOMEM));
            if (!fail && (mask & 16)) {
                w->old_fb = &private_fb;
                w->old_aspace = &a;
                ++private_fb.refs;
                ++a.pins;
            }
            if (!fail && (mask & 32)) {
                w->wb_fb = &private_fb;
                w->wb_aspace = &a;
                ++private_fb.refs;
                ++a.pins;
            }
            sde_kms_release_mode_resources(&priv);
            for (int i = 0; i < 4; ++i) assert(!held[i]);
            assert(!a.pins && !private_fb.refs && !private_fb.registered && !gem.refs);
            live = 0;
            w->base.sde_kms = NULL;
            sde_crtc_release_sysfs(&c.base);
            sde_encoder_release_resources(&e.base);
            sde_encoder_phys_wb_destroy(&w->base);
        }
    }
    puts("256 partial sysfs, RSC, writeback and delayed DRM close combinations");
}
"""


class DisplayRelease(unittest.TestCase):
    def test_release_order(self):
        drv = functions((MSM / "msm_drv.c").read_text(), "msm_drm_uninit")
        self.assertLess(drv.index("msm_display_workers_stop"), drv.index("msm_irq_uninstall"))
        self.assertLess(drv.index("msm_irq_uninstall"), drv.index("kms->funcs->destroy"))
        self.assertLess(drv.index("kms->funcs->destroy"), drv.index("component_unbind_all"))
        destroy = functions(KMS, "sde_kms_destroy")
        self.assertLess(destroy.index("sde_kms_release_mode_resources"),
                        destroy.index("_sde_kms_hw_destroy"))
        check(SHIM + functions(CRTC, "sde_crtc_release_sysfs") +
              functions(WB, "sde_wb_put_fb", "_sde_encoder_phys_wb_init_internal_fb",
                        "_sde_encoder_phys_wb_destroy_internal_fb",
                        "sde_encoder_phys_wb_destroy", "sde_encoder_phys_wb_release_fb") +
              functions(ENC, "sde_encoder_release_resources") +
              functions(KMS, "sde_kms_release_mode_resources") + CHECK, "-Wno-sign-compare")
