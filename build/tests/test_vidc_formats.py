# SPDX-License-Identifier: GPL-2.0-only
"""Exercise Sun's encoder negotiation and frame-size enumeration."""
from pathlib import Path
import re
import unittest

from test_trikey import check, functions

ROOT = Path(__file__).resolve().parents[2] / "qcom/opensource/video-driver"
VIDC = ROOT / "driver/vidc"
PLATFORM = ROOT / "driver/platform"
SUN = (PLATFORM / "sun/src/msm_vidc_sun.c").read_text()
INTERNAL = (VIDC / "inc/msm_vidc_internal.h").read_text()
EXT = (ROOT / "include/uapi/vidc/media/v4l2_vidc_extensions.h").read_text()
PREAMBLE = r"""
#include <assert.h>
#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <linux/videodev2.h>
typedef uint32_t u32;
#define ARRAY_SIZE(a) (sizeof(a)/sizeof(*(a)))
#define BIT(n) (1u << (n))
#define i_vpr_e(...)
#define d_vpr_e(...)
#define i_vpr_h(...)
#define d_vpr_h(...)
#define strscpy(dst, src, n) snprintf((char *)(dst), (n), "%s", (src))
#define INPUT_PORT 0
#define OUTPUT_PORT 1
#define INPUT_META_PORT 2
#define OUTPUT_META_PORT 3
#define PIX_FMTS 0
#define ENC_CODECS 1
#define v4l2_colorformat_from_driver(...) 0u
#define v4l2_colorformat_to_driver(inst, fcc, fn) ((fcc) == V4L2_PIX_FMT_NV12)
#define DEC_CODECS 2
#define FRAME_WIDTH 1
#define FRAME_HEIGHT 2
enum msm_vidc_colorformat_type { MSM_VIDC_FMT_NONE, MSM_VIDC_FMT_META };
#define is_encode_session(inst) ((inst)->encoding)
#ifndef V4L2_PIX_FMT_AV1
#define V4L2_PIX_FMT_AV1 v4l2_fourcc('A', 'V', '0', '1')
#endif
"""
DEVICES = r"""
struct formats { const struct codec_info *codec_info; u32 codec_info_size; };
struct platform { struct { struct formats *format_data; } data; };
struct cap { u32 value, step_or_mask, min, max; };
struct msm_vidc_core { struct platform *platform; struct cap capabilities[3]; };
struct msm_vidc_inst {
    void *core;
    int encoding;
    struct cap capabilities[3];
    struct v4l2_format fmts[4];
};
static u32 changed;
static int msm_venc_codec_change(struct msm_vidc_inst *inst, u32 codec)
{
    assert(inst);
    changed = codec;
    return 0;
}
"""
TEST = r"""
int main(void)
{
    struct formats formats = {table, ARRAY_SIZE(table)};
    struct platform platform = { .data.format_data = &formats };
    struct msm_vidc_core core = { .platform = &platform };
    struct msm_vidc_inst inst = { .core = &core, .encoding = 1 };
    core.capabilities[ENC_CODECS].value = PACKED_ENCODERS;
    assert(PACKED_ENCODERS == (MSM_VIDC_H264 | MSM_VIDC_HEVC | MSM_VIDC_HEIC));
    assert(ARRAY_SIZE(table) == 6 && table[3].v4l2_codec != table[4].v4l2_codec);
    unsigned int invalid = 0;
    for (unsigned int i = 0; i <= 32; ++i) {
        struct v4l2_fmtdesc item = { .type = OUTPUT_MPLANE, .index = i };
        if (i < 2) {
            assert(!msm_venc_enum_fmt(&inst, &item));
            assert(item.pixelformat == (i ? V4L2_PIX_FMT_HEVC : V4L2_PIX_FMT_H264));
            assert(item.flags == V4L2_FMT_FLAG_COMPRESSED);
        } else {
            assert(msm_venc_enum_fmt(&inst, &item) == -EINVAL);
        }
    }
    for (unsigned int i = 0; i < ARRAY_SIZE(table); ++i) {
        if (!(PACKED_ENCODERS & table[i].vidc_codec))
            continue;
        const u32 active = table[i].v4l2_codec;
        struct v4l2_pix_format_mplane *current = &inst.fmts[OUTPUT_PORT].fmt.pix_mp;
        current->pixelformat = active;
        current->width = 1920;
        current->height = 1080;
        for (unsigned int j = 0; j <= ARRAY_SIZE(table); ++j) {
            int known = j < ARRAY_SIZE(table);
            u32 wanted = known ? table[j].v4l2_codec : UINT_MAX;
            int allowed = known && (PACKED_ENCODERS & table[j].vidc_codec);
            struct v4l2_format request = { .type = OUTPUT_MPLANE };
            request.fmt.pix_mp.pixelformat = wanted;
            request.fmt.pix_mp.width = 1280;
            request.fmt.pix_mp.height = 720;
            changed = 0;
            assert(!try_then_change(&inst, &request));
            int fallback = !allowed;
            assert(request.fmt.pix_mp.pixelformat == (fallback ? active : wanted));
            assert(request.fmt.pix_mp.width == (fallback ? 1920u : 1280u));
            assert(request.fmt.pix_mp.height == (fallback ? 1080u : 720u));
            assert(changed == (!fallback && wanted != active ? wanted : 0));
            if (changed && !allowed)
                ++invalid;
            if (known && !allowed) {
                core.capabilities[ENC_CODECS].value |= table[j].vidc_codec;
                request.fmt.pix_mp.pixelformat = wanted;
                assert(!msm_venc_try_fmt(&inst, &request));
                assert(request.fmt.pix_mp.pixelformat == wanted);
                core.capabilities[ENC_CODECS].value = PACKED_ENCODERS;
            }
        }
    }
    assert(!invalid);
    for (int encode = 0; encode < 2; ++encode) {
        inst.encoding = encode;
        for (int mask = 0; mask < 32; ++mask) {
            core.capabilities[encode ? ENC_CODECS : DEC_CODECS].value = mask;
            for (int i = 0; i < (int)ARRAY_SIZE(table); i++) {
                struct v4l2_frmsizeenum sizes = { .pixel_format = table[i].v4l2_codec };
                int rc = msm_vidc_enum_framesizes(&inst, &sizes);
                assert(rc == ((mask & table[i].vidc_codec) ? 0 : -EINVAL));
            }
            struct v4l2_frmsizeenum raw = { .pixel_format = V4L2_PIX_FMT_NV12 };
            assert(!msm_vidc_enum_framesizes(&inst, &raw));
            raw.index = 1;
            assert(msm_vidc_enum_framesizes(&inst, &raw) == -EINVAL);
            raw.index = 0;
            raw.pixel_format = UINT_MAX;
            assert(msm_vidc_enum_framesizes(&inst, &raw) == -EINVAL);
        }
    }
    puts("Sun encoder negotiation and 384 session-specific frame-size cases OK");
}
"""


def block(text, start):
    i = text.index(start)
    return text[i:text.index("\n};", i) + 3] + "\n"


def codecs():
    platform = (PLATFORM / "common/inc/msm_vidc_platform.h").read_text()
    definitions = []
    for src, names in ((INTERNAL, "(INPUT|OUTPUT)_(MPLANE|META_PLANE)"),
                       (EXT, "V4L2_PIX_FMT_VIDC_(AV1|HEIC)"), (SUN, "(H264|HEVC|HEIC|AV1|VP9)")):
        definitions.extend(line for line in src.splitlines() if re.match(r"#define " + names + r"\s", line))
    mask = re.search(r"\{ENC_CODECS,\s*([^}]+)\}", SUN)[1]
    return ("\n".join(definitions) + "\n" +
            block(INTERNAL, "enum msm_vidc_codec_type {") + block(platform, "struct codec_info {") +
            block(SUN, "static struct codec_info codec_data_sun[] = {") +
            f"#define PACKED_ENCODERS ({mask})\n#define table codec_data_sun\n")


class VidcFormats(unittest.TestCase):
    def test_sun(self):
        common = (VIDC / "src/msm_vidc_driver.c").read_text()
        enc = (VIDC / "src/msm_venc.c").read_text()
        io = (VIDC / "src/msm_vidc.c").read_text()
        change = functions(enc, "msm_venc_s_fmt_output")
        begin = change.index("msm_venc_try_fmt(inst, f);")
        end = change.index("fmt->type = OUTPUT_MPLANE;")
        check(PREAMBLE + codecs() + DEVICES +
              functions(common, "v4l2_codec_to_driver", "v4l2_codec_from_driver") +
              functions(enc, "msm_venc_enum_fmt", "msm_venc_try_fmt") +
              functions(io, "msm_vidc_enum_framesizes") +
              "static int try_then_change(struct msm_vidc_inst *inst, struct v4l2_format *f) {\n"
              "int rc; struct v4l2_format *fmt;\n" + change[begin:end] + "return 0;\n}\n" + TEST)


if __name__ == "__main__":
    unittest.main()
