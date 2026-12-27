# SPDX-License-Identifier: GPL-2.0-only
"""Run the HW fence table and batch API against simulated DMA fences."""
import unittest

from test_charging import BASE, PRELUDE, check, declaration
from test_lpm import functions

HW = BASE / "qcom/opensource/mm-drivers/hw_fence"
PRIV = (HW / "src/hw_fence_drv_priv.c").read_text()
API = (HW / "src/msm_hw_fence.c").read_text()
HEADER = (HW / "include/hw_fence_drv_priv.h").read_text()

PRE = PRELUDE + r"""
#include <stdlib.h>
typedef uint32_t u32;
typedef uint64_t u64;
#define BIT(n) (1U << (n))
#define BIT_ULL(n) (1ULL << (n))
#define IS_ERR_OR_NULL(p) (!(p))
#define HWFNC_DBG_L(...)
#define HWFNC_DBG_H(...)
#define HWFNC_DBG_LUT(...)
#define HWFNC_ERR(...) ((void)0)
#define HW_FENCE_HASH_A_MULT 4969
#define HW_FENCE_HASH_C_MULT 907
#define HW_FENCE_FIND_THRESHOLD 10
#define MSM_HW_FENCE_FLAG_CREATE_SIGNALED BIT(1)
#define MSM_HW_FENCE_FLAG_SIGNAL BIT(0)
#define MSM_HW_FENCE_MAX_JOIN_PARENTS 3
#define HW_FENCE_INVALID_PARENT_FENCE (~0ULL)
#define HW_FENCE_HLOS_REFCOUNT_MASK (BIT(30)-1)
#define HW_FENCE_FCTL_REFCOUNT BIT(31)
#define HW_FENCE_JOIN_FENCE_CLIENT_ID (~0u)
#define MSM_HW_FENCE_FLAG_INTERNAL_OWNED BIT(4)
#define hw_fence_get_qtime(d) 10203
#define wmb()
static int held;
#define GLOBAL_ATOMIC_STORE(d,l,v) do { assert(*(l)!=(v)); *(l)=(v); held+=(v)?1:-1; } while(0)
struct msm_hw_fence {
    u32 valid, lock, parents_cnt, pending_child_cnt, refcount, error;
    u32 fence_allocator, fence_signal_client;
    u64 flags, ctx_id, seq_id, client_data[1], h_synx, fence_create_time;
    u64 fence_trigger_time, fence_wait_time, wait_client_mask, parent_list[3];
};
struct msm_hw_fence_client { u32 client_id, client_id_ext; };
#define hw_fence_dma_fence_table_del(...) (abort(),0)
#include <limits.h>
#define min_t(t,a,b) ((t)(a)<(t)(b)?(a):(b))
#define MSM_HW_FENCE_FLAG_ENABLED_BIT 7
#define MSM_HW_FENCE_FLAG_SIGNALED_BIT 8
#define test_bit(n,p) ((*(p)&BIT(n))!=0)
#define set_bit(n,p) (*(p)|=BIT(n))
#define to_dma_fence_array(f) ((f)->array)
#define hw_fence_get_client_data_id(c) ((c)==1?0:1)
enum hw_fence_client_data_id { GPU=0, HW_FENCE_MAX_CLIENTS_WITH_DATA=1 };
struct dma_fence { u64 context, seqno, flags; u32 error; bool done; struct dma_fence_array *array; };
struct dma_fence_array { struct dma_fence base; struct dma_fence **fences; u32 num_fences; };
#define dma_fence_is_signaled(f) ((f)->done)
#define _create_signaled_hw_fence(d,id,f,h) (abort(),(void*)0)
#define _fence_ctl_signal(d,c,h,k,v,data,e,i) ((void)(e),assert(!held),0)
#define kcalloc(n,s,g) calloc(n,s)
#define kfree free
#define hw_fence_check_valid_fctl(d,c) ((d)&&(c)?0:-EINVAL)
"""

TABLE = r"""
struct hw_fence_driver_data {
    struct msm_hw_fence hw_fences_tbl[32];
    u32 hw_fences_tbl_cnt, hw_fence_table_entries;
    struct hw_fence_local local[32];
};
static struct hw_fence_driver_data d = { .hw_fences_tbl_cnt=32, .hw_fence_table_entries=32 };
static struct hw_fence_driver_data *hw_fence_drv_data = &d;
"""

CASES = r"""
static struct msm_hw_fence_client owner = {1,1}, other = {2,2};

static void batch(unsigned signaled, unsigned flags) {
    struct dma_fence fs[6] = {0}, *children[6];
    struct dma_fence_array a = {.fences=children, .num_fences=6};
    struct dma_fence *list[] = {&a.base, NULL};
    u64 key[6], handles[] = {~0ULL, ~0ULL};
    bool rollback = flags & 1, keep = flags & 2, inflight = flags & 4;
    a.base = (struct dma_fence){.context=88, .seqno=33, .array=&a};
    for (int i = 0; i < 6; i++) {
        fs[i] = (struct dma_fence){.context=20+i, .seqno=i, .flags=BIT(7), .done=signaled&BIT(i)};
        children[i] = &fs[i];
        assert(_hw_fence_lookup_and_create(&d,2,(u64)children[i],fs[i].context,i,0,&key[i]));
        d.hw_fences_tbl[key[i]].parents_cnt = 1;
        d.hw_fences_tbl[key[i]].parent_list[0] = 77;
    }
    int rc = msm_hw_fence_wait_update_v2(&owner, list, keep ? handles : NULL, NULL,
                                         rollback ? 2 : 1, true);
    if (rollback) {
        assert(rc == -EINVAL && handles[0] == ~0ULL);
    } else if (signaled != 63 || keep) {
        assert(!rc);
        u64 k;
        struct msm_hw_fence *j = msm_hw_fence_find(&d,&owner,(u64)&a,88,33,&k);
        assert(j && (!keep || k == handles[0]));
        assert(!hw_fence_destroy_with_hash(&d,&owner,k));
        assert(msm_hw_fence_wait_update_v2(&owner,list,NULL,NULL,2,false) == -EINVAL);
        assert(!msm_hw_fence_wait_update_v2(&other,list,NULL,NULL,1,false));
        assert(j->wait_client_mask == BIT(1));
        d.local[k].joining = true;
        assert(msm_hw_fence_wait_update_v2(&owner,list,NULL,NULL,1,false) == -EAGAIN);
        d.local[k].joining = false;
        if (inflight && signaled != 63) {
            int i = __builtin_ctz(~signaled);
            struct msm_hw_fence *c = &d.hw_fences_tbl[key[i]];
            assert(c->parents_cnt == 2 && c->parent_list[1] == k);
            c->parents_cnt--;
        }
        list[1] = list[0];
        assert(!msm_hw_fence_wait_update_v2(&owner,list,NULL,NULL,2,false));
        if (inflight && signaled != 63) {
            u64 mask = ~0ULL;
            assert(j->pending_child_cnt == 1 && j->refcount == BIT(31) + keep);
            assert(_update_and_get_join_fence_signal_status(&d,j,0,&mask) && !mask);
            assert(!hw_fence_destroy_refcount(&d,k,BIT(31)));
        }
        if (keep) {
            assert(j->valid && j->refcount == 1 && !j->wait_client_mask);
            assert(!hw_fence_destroy_with_hash(&d,&owner,k));
        }
        assert(!j->valid);
    } else {
        assert(!rc);
    }
    for (int i = 0; i < 6; i++) {
        struct msm_hw_fence *c = &d.hw_fences_tbl[key[i]];
        assert(c->parents_cnt == 1 && c->parent_list[0] == 77 && c->refcount == BIT(31)+1);
        assert(!hw_fence_destroy_refcount(&d,key[i],BIT(31)));
        assert(!hw_fence_destroy_with_hash(&d,&other,key[i]));
    }
    for (int i = 0; i < 32; i++) assert(!d.hw_fences_tbl[i].valid && !held);
}

static void control(bool initial, bool parent, bool waiter, bool cancel_first) {
    struct dma_fence f = {.context=100, .seqno=8, .flags=BIT(7)}, *list[] = {&f};
    struct hw_fence_wait saved = {0};
    u64 k;
    struct msm_hw_fence *h = _hw_fence_lookup_and_create(&d,1,(u64)&f,100,8,0,&k);
    assert(h);
    if (!initial) assert(!hw_fence_destroy_refcount(&d,k,BIT(31)));
    h->parents_cnt = parent;
    assert(!hw_fence_process_fence(&d,&owner,&f,&saved,0));
    if (waiter) assert(!msm_hw_fence_wait_update_v2(&other,list,NULL,NULL,1,true));
    if (cancel_first) assert(!msm_hw_fence_wait_update_v2(&owner,list,NULL,NULL,1,false));
    assert(!msm_hw_fence_wait_update_v2(&owner,list,NULL,NULL,1,true));
    hw_fence_rollback_wait(&d,&owner,&saved);
    assert(h->refcount == 1+BIT(31));
    assert(!msm_hw_fence_wait_update_v2(&owner,list,NULL,NULL,1,false));
    assert(h->refcount == 1+(initial || waiter || parent ? BIT(31) : 0));
    if (waiter) assert(!msm_hw_fence_wait_update_v2(&other,list,NULL,NULL,1,false));
    assert(h->refcount == 1+(initial || parent ? BIT(31) : 0));
    h->parents_cnt = 0;
    hw_fence_drop_wait_control(&d,h,k);
    if (initial) assert(!hw_fence_destroy_refcount(&d,k,BIT(31)));
    assert(h->refcount == 1 && !hw_fence_destroy_with_hash(&d,&owner,k));
    assert(!h->valid && !held);
}

int main(void) {
    for (int i = 0; i < 64; i++)
        for (int j = 0; j < 8; j++) batch(i,j);
    for (int j = 0; j < 16; j++) control(j&1,j&2,j&4,j&8);
    puts("512 array batches and 16 controller ownership schedules");
}
"""


class FenceWait(unittest.TestCase):
    def test_wait_update(self):
        start = PRIV.index("#define for_each_hw_fence(")
        code = PRE + declaration(HEADER, "struct hw_fence_local") + "\n"
        code += declaration(HEADER, "struct hw_fence_wait") + TABLE
        code += PRIV[start:PRIV.index("\n\n", start)] + "\n"
        code += functions(PRIV,
                          "_calculate_hash", "_get_hw_fence", "_hw_fence_lookup_next",
                          "_hw_fence_iterator_init", "_hw_fence_iterator_next", "_hw_fence_match",
                          "_cleanup_hw_fence", "hw_fence_destroy_refcount", "_reserve_hw_fence",
                          "_fence_found", "_hw_fence_lookup_and_create_range",
                          "_hw_fence_lookup_and_create", "_hw_fence_lookup_and_process_range",
                          "_hw_fence_lookup_and_process", "hw_fence_put_and_unlock",
                          "hw_fence_destroy_with_hash", "msm_hw_fence_find",
                          "hw_fence_find_with_dma_fence", "hw_fence_drop_wait_control",
                          "_cleanup_join_and_child_fences", "_update_and_get_join_fence_signal_status",
                          "hw_fence_process_fence_array", "hw_fence_pin_wait", "hw_fence_rollback_wait",
                          "hw_fence_register_wait_client", "hw_fence_process_fence")
        code += "\n" + functions(API, "msm_hw_fence_wait_update_v2")
        check(code + CASES, "-Wno-unused-parameter", "-Wno-unused-variable",
              "-Wno-unused-but-set-variable", "-Wno-sign-compare")
