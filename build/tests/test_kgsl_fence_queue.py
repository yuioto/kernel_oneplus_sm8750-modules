# SPDX-License-Identifier: GPL-2.0-only
"""Compare KGSL TX capacity with the real v1, SOCCP and Synx layouts."""
import unittest

from test_charging import BASE, PRELUDE, check, declaration
from test_lpm import functions

QCOM = BASE / "qcom/opensource"
SRC = (QCOM / "graphics-kernel/kgsl_sync.c").read_text()
MSM = (QCOM / "mm-drivers/hw_fence/include/msm_hw_fence.h").read_text()
SYNX = (QCOM / "synx-kernel/msm/synx/synx_extension_api.h").read_text()

PRE = PRELUDE + r"""
typedef uint32_t u32;
typedef uint64_t u64;
typedef int atomic_t;
#define atomic_read(p) (*(p))
#define READ_ONCE(x) (x)
#define IS_ALIGNED(v,n) (!((v) % (n)))
#define KERNEL_VERSION(x,y,z) (((x)<<16)+((y)<<8)+(z))
#define LINUX_VERSION_CODE KERNEL_VERSION(7,3,0)
"""

CASES = r"""
int main(void) {
    struct { TABLE t; HEADER h; uint32_t data[256]; } q = {};
    q.t.qhdr0_offset = sizeof(q.t);
    q.t.qhdr_size = sizeof(q.h);
    q.h.queue_size = sizeof(q.data);
    q.h.pkt_size = 64;
    for (int i = 0; i < 16; ++i) for (int j = 0; j < 16; ++j) {
        q.h.read_index = 16*i;
        q.h.write_index = 16*j;
        for (int n = -1; n <= 17; ++n)
            assert(kgsl_hw_fence_has_room(&q, sizeof(q), &n) ==
                   (n >= 0 && n + 1 < 16 - (j + 16 - i) % 16));
    }
    for (size_t len = 0; len < sizeof(q); ++len)
        assert(!kgsl_hw_fence_has_room(&q, len, &(int){0}));
    q.t.qhdr0_offset -= 4;
    assert(!kgsl_hw_fence_has_room(&q, sizeof(q), &(int){0}));
    q.t.qhdr0_offset += 4;
    q.t.qhdr_size--;
    assert(!kgsl_hw_fence_has_room(&q, sizeof(q), &(int){0}));
    printf("table=%zu header=%zu reservations=4864\n", sizeof(q.t), sizeof(q.h));
}
"""


class KgslFenceQueue(unittest.TestCase):
    def test_queue_layouts(self):
        for synx, v2 in ((False, False), (False, True), (True, False)):
            src, name = (SYNX, "synx") if synx else (MSM, "msm")
            types = ["struct " + name + "_hw_fence_hfi_queue_" + kind
                     for kind in ("table_header", "header")]
            defs = [declaration(src, t) for t in types]
            if not synx:
                defs += [declaration(src, t + "_v2") for t in types]
            table, header = [t + ("_v2" if v2 else "") for t in types]
            code = PRE + "\n".join(defs) + "\n"
            if synx:
                code += "#define CONFIG_QCOM_KGSL_SYNX 1\n"
            with self.subTest(synx=synx, v2=v2):
                check(code + functions(SRC, "kgsl_hw_fence_has_room") +
                      CASES.replace("TABLE", table).replace("HEADER", header))
