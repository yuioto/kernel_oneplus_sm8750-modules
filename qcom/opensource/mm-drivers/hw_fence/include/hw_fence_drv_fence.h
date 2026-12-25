/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * Copyright (c) 2022-2023 Qualcomm Innovation Center, Inc. All rights reserved.
 */

#ifndef __HW_FENCE_DRV_HW_DMA_FENCE
#define __HW_FENCE_DRV_HW_DMA_FENCE

#define HW_FENCE_NAME_SIZE 64

/**
 * struct hw_dma_fence - fences internally created by hw-fence driver.
 * @base: base dma-fence structure, this must remain at beginning of the struct.
 * @name: name of each fence.
 * @lock: protects the base DMA fence for its whole RCU lifetime
 * @dma_fence_key: key for the dma-fence hash table.
 * @is_internal: true if this fence is initialized internally by hw-fence driver, false otherwise
 * @signal_cb: drv_data, hash, and signal_cb of hw_fence
 * @node: node for fences held in the dma-fences hash table linked lists
 */
struct hw_dma_fence {
	struct dma_fence base;
	char name[HW_FENCE_NAME_SIZE];
	spinlock_t lock;
	u32 dma_fence_key;
	bool is_internal;
	struct hw_fence_signal_cb signal_cb;
	struct hlist_node node;
};

static inline struct hw_dma_fence *to_hw_dma_fence(struct dma_fence *fence)
{
	return container_of(fence, struct hw_dma_fence, base);
}

extern const struct dma_fence_ops hw_fence_dbg_ops;

static inline bool dma_fence_is_hw_dma(struct dma_fence *fence)
{
	return rcu_access_pointer(fence->ops) == &hw_fence_dbg_ops;
}

#endif /* __HW_FENCE_DRV_HW_DMA_FENCE */
