# SPDX-License-Identifier: GPL-2.0-only
"""Check the actual fastmap retry paths with both bitmap failure conventions."""
from pathlib import Path
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[2] / "qcom-soc/drivers/iommu/dma-mapping-fast.c"

PRELUDE = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#define FAST_PAGE_SHIFT 12
#define DMA_ATTR_SKIP_CPU_SYNC 1
#define DMA_MAPPING_ERROR UINT64_MAX
#define unlikely(x) (x)
typedef uint64_t dma_addr_t;
struct iommu_domain { int flushes; };
struct dma_fast_smmu_mapping {
    unsigned long *bitmap, *clean_bitmap, next_start, num_4k_pages;
    struct iommu_domain *domain;
    unsigned long base, size;
    bool have_stale_tlbs;
    void *pgtbl_ops;
};
static int miss_extra, clears;
static int get_order(size_t size) {
    int order = 0;
    while ((4096ul << order) < size) ++order;
    return order;
}
static unsigned long mask(unsigned long pos, unsigned long nr) {
    return ((1ul << nr) - 1) << pos;
}
static unsigned long bitmap_find_next_zero_area(unsigned long *map, unsigned long size,
        unsigned long start, unsigned long nr, unsigned long align) {
    for (unsigned long i = start; i + nr <= size; ++i)
        if (!(i & align) && !(*map & mask(i, nr))) return i;
    return size + miss_extra;
}
#define bitmap_copy(to, from, n) (*(to) = *(from))
#define bitmap_clear(map, i, n) (*(map) &= ~mask(i, n))
#define bitmap_set(map, i, n) do { assert((i) + (n) <= 6); *(map) |= mask(i, n); } while (0)
#define iommu_flush_iotlb_all(d) ((d)->flushes++)
#define av8l_fast_clear_stale_ptes(ops, begin, end, skip) do { assert(skip); ++clears; } while (0)
"""

TEST = r"""
struct result {
    dma_addr_t addr;
    unsigned long active, used, next;
    bool stale;
    int flushes;
};
static struct result run(unsigned long active, unsigned long used, int start, int nr, int extra) {
    struct iommu_domain d = {0};
    struct dma_fast_smmu_mapping m = {
        .bitmap = &active, .clean_bitmap = &used, .next_start = start,
        .num_4k_pages = 6, .base = 4096, .size = 6*4096,
        .domain = &d, .have_stale_tlbs = (active != used),
    };
    unsigned long initial = active;
    miss_extra = extra;
    clears = 0;
    dma_addr_t addr = __fast_smmu_alloc_iova(&m, DMA_ATTR_SKIP_CPU_SYNC, nr * 4096ul);
    assert(d.flushes == clears && clears <= 1);
    if (addr != DMA_MAPPING_ERROR) {
        assert(addr >= m.base && addr+nr*4096 <= m.base+m.size);
        assert(!(initial & mask((addr - m.base) >> FAST_PAGE_SHIFT, nr)));
        assert(active == (initial | mask((addr - m.base) >> FAST_PAGE_SHIFT, nr)));
        __fast_smmu_free_iova(&m, addr, nr * 4096ul);
        assert(active == initial && m.have_stale_tlbs);
    } else {
        assert(active == initial);
    }
    return (struct result){addr, active, used, m.next_start, m.have_stale_tlbs, d.flushes};
}
int main(void) {
    int cases = 0;
    for (unsigned long a=0; a<64; ++a) for (unsigned long u=0; u<64; ++u) {
        if (a & ~u) continue;
        for (int start=0; start<6; ++start) for (int nr=1; nr<=6; ++nr) {
            struct result x=run(a,u,start,nr,0), y=run(a,u,start,nr,1);
            assert(x.addr==y.addr && x.active==y.active && x.used==y.used);
            assert(x.next==y.next && x.stale==y.stale && x.flushes==y.flushes);
            ++cases;
        }
    }
    assert(cases==26244);
    assert(run(0,0,4,2,0).addr==5*4096);
    assert(run(48,48,4,2,0).addr==4096);
    assert(run(0,63,0,1,0).flushes==1);
    assert(run(63,63,0,1,0).addr==DMA_MAPPING_ERROR);
    assert(run(21,63,0,2,0).addr==DMA_MAPPING_ERROR);
    printf("PASS %d fastmap cases\n", cases);
}
"""


class FastIovaTest(unittest.TestCase):
    def test_bitmap_misses(self):
        source = SOURCE.read_text()
        start = source.index("static dma_addr_t __fast_smmu_alloc_iova(")
        end = source.index("static dma_addr_t fast_smmu_map_page(", start)
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / "test"
            subprocess.run(["cc", "-std=c11", "-Wall", "-Werror", "-x", "c", "-", "-o", binary],
                           input=PRELUDE + source[start:end] + TEST, text=True, check=True)
            subprocess.run([binary], check=True)


if __name__ == "__main__":
    unittest.main()
