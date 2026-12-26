// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2023 Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/completion.h>
#include <linux/device.h>
#include <linux/dma-mapping.h>
#include <linux/list.h>
#include <linux/module.h>
#include <linux/refcount.h>
#include <linux/rpmsg/qcom_glink.h>
#include <linux/slab.h>
#include <linux/types.h>

#include "qcom_glink_memshare.h"

struct qcom_glink_mem_entry {
	struct device *dev;
	void *va;
	dma_addr_t dma;
	size_t len;
	u32 da;
	struct list_head node;
};

struct glink_mem_region {
	struct qcom_glink_mem_entry entry;
	struct module *owner;
	refcount_t refs;
	struct completion idle;
};

static DEFINE_SPINLOCK(qcom_glink_mem_entry_lock);
static LIST_HEAD(qcom_glink_mem_entries);

struct qcom_glink_mem_entry *
qcom_glink_mem_entry_init(struct device *dev, void *va, dma_addr_t dma, size_t len, u32 da)
{
	struct qcom_glink_mem_entry *mem;
	struct glink_mem_region *region;
	unsigned long flags;

	if (!dev || !va || !len || len - 1 > DMA_MAPPING_ERROR - dma)
		return NULL;

	region = kzalloc(sizeof(*region), GFP_KERNEL);
	if (!region)
		return NULL;
	refcount_set(&region->refs, 1);
	init_completion(&region->idle);
	if (dev->driver)
		region->owner = dev->driver->owner;
	mem = &region->entry;
	mem->dev = get_device(dev);
	mem->va = va;
	mem->dma = dma;
	mem->da = da;
	mem->len = len;
	INIT_LIST_HEAD(&mem->node);

	spin_lock_irqsave(&qcom_glink_mem_entry_lock, flags);
	list_add_tail(&mem->node, &qcom_glink_mem_entries);
	spin_unlock_irqrestore(&qcom_glink_mem_entry_lock, flags);

	return mem;
}
EXPORT_SYMBOL_GPL(qcom_glink_mem_entry_init);

void qcom_glink_mem_entry_free(struct qcom_glink_mem_entry *mem)
{
	struct glink_mem_region *region;
	struct qcom_glink_mem_entry *entry;
	unsigned long flags;

	spin_lock_irqsave(&qcom_glink_mem_entry_lock, flags);
	list_for_each_entry(entry, &qcom_glink_mem_entries, node) {
		if (entry != mem)
			continue;
		list_del(&entry->node);
		spin_unlock_irqrestore(&qcom_glink_mem_entry_lock, flags);

		region = container_of(entry, struct glink_mem_region, entry);
		if (!refcount_dec_and_test(&region->refs))
			wait_for_completion(&region->idle);
		put_device(entry->dev);
		kfree(region);
		return;
	}
	spin_unlock_irqrestore(&qcom_glink_mem_entry_lock, flags);
}
EXPORT_SYMBOL_GPL(qcom_glink_mem_entry_free);

void *qcom_glink_mem_get(u64 da, size_t len, struct qcom_glink_mem_entry **borrowed)
{
	struct qcom_glink_mem_entry *mem;
	struct glink_mem_region *region;
	unsigned long flags;
	void *ptr = NULL;

	if (borrowed)
		*borrowed = NULL;
	if (!len)
		return NULL;

	spin_lock_irqsave(&qcom_glink_mem_entry_lock, flags);
	list_for_each_entry(mem, &qcom_glink_mem_entries, node) {
		u64 base = mem->da;
		u64 offset;

		/* Memshare can report the full DMA address for identity mappings. */
		if (da > U32_MAX && lower_32_bits(mem->dma) == mem->da)
			base = mem->dma;
		if (da < base || len > mem->len)
			continue;
		offset = da - base;
		if (offset > mem->len - len)
			continue;
		if (borrowed) {
			region = container_of(mem, struct glink_mem_region, entry);
			if (!try_module_get(region->owner))
				break;
			refcount_inc(&region->refs);
			*borrowed = mem;
		}

		dma_sync_single_range_for_cpu(mem->dev, mem->dma, offset, len, DMA_FROM_DEVICE);
		ptr = mem->va + offset;
		break;
	}
	spin_unlock_irqrestore(&qcom_glink_mem_entry_lock, flags);
	return ptr;
}

void qcom_glink_mem_put(struct qcom_glink_mem_entry *mem, void *data, size_t len)
{
	struct glink_mem_region *region = container_of(mem, struct glink_mem_region, entry);
	struct module *owner = region->owner;

	dma_sync_single_range_for_device(mem->dev, mem->dma, data - mem->va, len, DMA_FROM_DEVICE);
	if (refcount_dec_and_test(&region->refs))
		complete(&region->idle);
	module_put(owner);
}

void *qcom_glink_prepare_da_for_cpu(u64 da, size_t len)
{
	return qcom_glink_mem_get(da, len, NULL);
}
EXPORT_SYMBOL_GPL(qcom_glink_prepare_da_for_cpu);
