// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2012-2019, 2021, The Linux Foundation. All rights reserved.
 * Copyright (c) 2022-2024, Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <dt-bindings/soc/qcom,ipcc.h>
#include <linux/file.h>
#include <linux/module.h>
#include <linux/refcount.h>
#include <linux/slab.h>
#include <linux/sync_file.h>

#include "kgsl_device.h"
#include "kgsl_gmu_core.h"
#include "kgsl_sync.h"

static const struct dma_fence_ops kgsl_sync_fence_ops;
/* Only allow a single log in a second */
static DEFINE_RATELIMIT_STATE(_rs, HZ, 1);

#ifdef CONFIG_QCOM_KGSL_SYNX
#include <synx_api.h>
#elif KERNEL_VERSION(6, 3, 0) <= LINUX_VERSION_CODE
#include <msm_hw_fence.h>
#else
#include <linux/soc/qcom/msm_hw_fence.h>
#endif

/* A sync_file can keep a fence alive after the GPU closes or reopens its client. */
struct kgsl_hw_fence_client {
	refcount_t refs;
	struct work_struct release;
	bool release_pinned;
	void *handle;
	void *queue;
	phys_addr_t phys;
	u64 size;
};

static struct kgsl_hw_fence_client __rcu *kgsl_fence_client;

static void kgsl_hw_client_destroy(struct kgsl_hw_fence_client *client)
{
#ifdef CONFIG_QCOM_KGSL_SYNX
	synx_uninitialize(client->handle);
#else
	msm_hw_fence_deregister(client->handle);
#endif
	kfree(client);
}

static void kgsl_hw_client_release(struct work_struct *work)
{
	struct kgsl_hw_fence_client *client =
		container_of(work, struct kgsl_hw_fence_client, release);
	bool pinned = client->release_pinned;

	kgsl_hw_client_destroy(client);
	if (pinned)
		module_put(THIS_MODULE);
}

static struct kgsl_hw_fence_client *kgsl_hw_client_get(void)
{
	struct kgsl_hw_fence_client *client;

	rcu_read_lock();
	client = rcu_dereference(kgsl_fence_client);
	if (client)
		refcount_inc(&client->refs);
	rcu_read_unlock();
	return client;
}

static void kgsl_hw_client_put(struct kgsl_hw_fence_client *client)
{
	/* The final fence can be released while holding a spinlock. */
	if (refcount_dec_and_test(&client->refs)) {
		/* During module exit kgsl_core_exit() drains the private queue. */
		client->release_pinned = try_module_get(THIS_MODULE);
		kgsl_schedule_work(&client->release);
	}
}

int kgsl_hw_fence_init(struct kgsl_device *device)
{
	struct kgsl_hw_fence_client *client;
#ifdef CONFIG_QCOM_KGSL_SYNX
	struct synx_queue_desc desc = {};
	struct synx_initialization_params params = {
		.id = (enum synx_client_id)SYNX_CLIENT_HW_FENCE_GFX_CTX0,
		.ptr = &desc,
	};
#else
	struct msm_hw_fence_mem_addr desc = {};
#endif

	client = kzalloc(sizeof(*client), GFP_KERNEL);
	if (!client)
		return -ENOMEM;

#ifdef CONFIG_QCOM_KGSL_SYNX
	client->handle = synx_initialize(&params);
	client->phys = desc.dev_addr;
	client->queue = desc.vaddr;
#else
	client->handle = msm_hw_fence_register(HW_FENCE_CLIENT_ID_CTX0, &desc);
	client->phys = desc.device_addr;
	client->queue = desc.virtual_addr;
#endif
	if (IS_ERR_OR_NULL(client->handle)) {
		int ret = client->handle ? PTR_ERR(client->handle) : -ENODEV;

		dev_err(device->dev, "HW fences not supported: %d\n", ret);
		kfree(client);
		return ret;
	}

	if (!client->queue || !desc.size) {
		kgsl_hw_client_destroy(client);
		return -EINVAL;
	}
	client->size = desc.size;
	refcount_set(&client->refs, 1);
	INIT_WORK(&client->release, kgsl_hw_client_release);
	rcu_assign_pointer(kgsl_fence_client, client);
	return 0;
}

void kgsl_hw_fence_close(struct kgsl_device *device)
{
	struct kgsl_hw_fence_client *client;

	client = rcu_replace_pointer(kgsl_fence_client, NULL, 1);
	if (!client)
		return;

	synchronize_rcu();
	if (refcount_dec_and_test(&client->refs))
		kgsl_hw_client_destroy(client);
}

void kgsl_hw_fence_populate_md(struct kgsl_device *device, struct kgsl_memdesc *md)
{
	struct kgsl_hw_fence_client *client;

	rcu_read_lock();
	client = rcu_dereference(kgsl_fence_client);
	if (client) {
		md->physaddr = client->phys;
		md->size = client->size;
		md->hostptr = client->queue;
	}
	rcu_read_unlock();
}

int kgsl_hw_fence_create(struct kgsl_device *device, struct kgsl_sync_fence *kfence)
{
	struct kgsl_hw_fence_client *client = kgsl_hw_client_get();
	int ret;
#ifdef CONFIG_QCOM_KGSL_SYNX
	u32 handle;
	struct synx_create_params params = {
		.fence = &kfence->fence,
		.h_synx = &handle,
		.flags = SYNX_CREATE_DMA_FENCE,
	};
#else
	struct msm_hw_fence_create_params params = {
		.fence = &kfence->fence,
		.handle = &kfence->hw_fence_index,
	};
#endif

	if (!client)
		return -ENODEV;

#ifdef CONFIG_QCOM_KGSL_SYNX
	ret = synx_create(client->handle, &params);
	if (!ret)
		kfence->hw_fence_index = handle;
#else
	ret = msm_hw_fence_create(client->handle, &params);
#endif
	if (ret) {
		if (__ratelimit(&_rs))
			dev_err(device->dev, "Failed to create ctx:%d ts:%d hardware fence:%d\n",
				kfence->context_id, kfence->timestamp, ret);
		kgsl_hw_client_put(client);
		return ret;
	}

	kfence->hw_client = client;
	return 0;
}

int kgsl_hw_fence_add_waiter(struct kgsl_device *device, struct dma_fence *fence, u32 *hash_index)
{
	struct kgsl_hw_fence_client *client = kgsl_hw_client_get();
	int ret;
#ifdef CONFIG_QCOM_KGSL_SYNX
	struct synx_import_params params = {};
	u32 handle = 0;
#else
	u64 handle = 0;
#endif

	if (!client)
		return -ENODEV;

#ifdef CONFIG_QCOM_KGSL_SYNX
	params.indv.fence = fence;
	params.type = SYNX_IMPORT_INDV_PARAMS;
	params.indv.new_h_synx = &handle;
	params.indv.flags = SYNX_IMPORT_DMA_FENCE;

	ret = synx_import(client->handle, &params);
	if (!ret)
		ret = synx_release(client->handle, handle);
#else
	ret = msm_hw_fence_wait_update_v2(client->handle, &fence, &handle, NULL, 1, true);
#endif
	kgsl_hw_client_put(client);
	if (ret)
		dev_err_ratelimited(device->dev,
			"Failed to add GMU waiter ret:%d fence ctx:%llu ts:%llu\n",
			ret, fence->context, fence->seqno);
	else if (hash_index)
		*hash_index = handle;

	return ret;
}

void kgsl_hw_fence_destroy(struct kgsl_sync_fence *kfence)
{
	struct kgsl_hw_fence_client *client = xchg(&kfence->hw_client, NULL);

	if (!client)
		return;

#ifdef CONFIG_QCOM_KGSL_SYNX
	synx_release(client->handle, kfence->hw_fence_index);
	clear_bit(SYNX_HW_FENCE_FLAG_ENABLED_BIT, &kfence->fence.flags);
#else
	msm_hw_fence_destroy(client->handle, &kfence->fence);
#endif
	kgsl_hw_client_put(client);
}

#ifdef CONFIG_QCOM_KGSL_SYNX
void kgsl_hw_fence_trigger_cpu(struct kgsl_device *device, struct kgsl_sync_fence *kfence)
{
	if (kfence->hw_client)
		synx_signal(kfence->hw_client->handle, (u32)kfence->hw_fence_index,
			SYNX_STATE_SIGNALED_SUCCESS);
}

bool kgsl_hw_fence_signaled(struct dma_fence *fence)
{
	return test_bit(SYNX_HW_FENCE_FLAG_SIGNALED_BIT, &fence->flags);
}

bool kgsl_is_hw_fence(struct dma_fence *fence)
{
	return test_bit(SYNX_HW_FENCE_FLAG_ENABLED_BIT, &fence->flags);
}
#else
#define IPCC_GPU_PHYS_ID 4
void kgsl_hw_fence_trigger_cpu(struct kgsl_device *device, struct kgsl_sync_fence *kfence)
{
	struct kgsl_hw_fence_client *client = kfence->hw_client;
	int ret;

	if (!client)
		return;
	ret = msm_hw_fence_update_txq(client->handle, kfence->hw_fence_index, 0, 0);
	if (ret) {
		dev_err_ratelimited(device->dev,
			"Failed to trigger hw fence via cpu: ctx:%d ts:%d ret:%d\n",
			kfence->context_id, kfence->timestamp, ret);
		return;
	}

	msm_hw_fence_trigger_signal(client->handle, IPCC_GPU_PHYS_ID, IPCC_CLIENT_APSS, 0);
}

bool kgsl_hw_fence_signaled(struct dma_fence *fence)
{
	return test_bit(MSM_HW_FENCE_FLAG_SIGNALED_BIT, &fence->flags);
}

bool kgsl_is_hw_fence(struct dma_fence *fence)
{
	return test_bit(MSM_HW_FENCE_FLAG_ENABLED_BIT, &fence->flags);
}
#endif

static bool kgsl_hw_fence_has_room(const void *queue, u64 len, const atomic_t *hw_fence_count)
{
#ifdef CONFIG_QCOM_KGSL_SYNX
	const struct synx_hw_fence_hfi_queue_table_header *table = queue;
	const struct synx_hw_fence_hfi_queue_header *hdr;
#else
	const struct msm_hw_fence_hfi_queue_table_header *table = queue;
	const struct msm_hw_fence_hfi_queue_header *hdr;
#endif
	u32 offset, header_size, size, packet, read_idx, write_idx, free_dwords;
	int reserved;

	if (!table || len < sizeof(*table))
		return false;

	offset = READ_ONCE(table->qhdr0_offset);
	header_size = READ_ONCE(table->qhdr_size);
	if (offset < sizeof(*table) || !IS_ALIGNED(offset, sizeof(u32)) ||
	    offset > len || header_size > len - offset)
		return false;

	if (header_size == sizeof(*hdr)) {
		hdr = (const void *)table + offset;
		size = READ_ONCE(hdr->queue_size);
		packet = READ_ONCE(hdr->pkt_size);
		read_idx = READ_ONCE(hdr->read_index);
		write_idx = READ_ONCE(hdr->write_index);
#if !defined(CONFIG_QCOM_KGSL_SYNX) && LINUX_VERSION_CODE >= KERNEL_VERSION(6, 3, 0)
	} else if (header_size == sizeof(struct msm_hw_fence_hfi_queue_header_v2)) {
		const struct msm_hw_fence_hfi_queue_header_v2 *v2;

		if (offset < sizeof(struct msm_hw_fence_hfi_queue_table_header_v2))
			return false;
		v2 = (const void *)table + offset;
		size = READ_ONCE(v2->queue_size);
		packet = READ_ONCE(v2->pkt_size);
		read_idx = READ_ONCE(v2->read_index);
		write_idx = READ_ONCE(v2->write_index);
#endif
	} else {
		return false;
	}

	if (!packet || !IS_ALIGNED(size | packet, sizeof(u32)) ||
	    size > len - offset - header_size)
		return false;

	size /= sizeof(u32);
	packet /= sizeof(u32);
	reserved = atomic_read(hw_fence_count);
	if (read_idx >= size || write_idx >= size || reserved < 0)
		return false;

	free_dwords = read_idx <= write_idx ? size - (write_idx - read_idx) : read_idx - write_idx;

	/* Leave a gap between the producer and the consumer even after reservations. */
	return ((u64)reserved + 1) * packet < free_dwords;
}

bool kgsl_hw_fence_tx_slot_available(struct kgsl_device *device, const atomic_t *hw_fence_count)
{
	struct kgsl_hw_fence_client *client;
	bool available;

	rcu_read_lock();
	client = rcu_dereference(kgsl_fence_client);
	available = client && kgsl_hw_fence_has_room(client->queue, client->size, hw_fence_count);
	rcu_read_unlock();
	return available;
}

static struct kgsl_sync_fence *kgsl_sync_fence_create(
					struct kgsl_context *context,
					unsigned int timestamp)
{
	struct kgsl_sync_fence *kfence;
	struct kgsl_sync_timeline *ktimeline = context->ktimeline;
	unsigned long flags;

	/* Get a refcount to the timeline. Put when released */
	if (!kref_get_unless_zero(&ktimeline->kref))
		return NULL;

	kfence = kzalloc(sizeof(*kfence), GFP_KERNEL);
	if (kfence == NULL) {
		kgsl_sync_timeline_put(ktimeline);
		return NULL;
	}

	kfence->parent = ktimeline;
	kfence->context_id = context->id;
	kfence->timestamp = timestamp;

	dma_fence_init(&kfence->fence, &kgsl_sync_fence_ops, &ktimeline->lock,
		ktimeline->fence_context, timestamp);

	/*
	 * sync_file_create() takes a refcount to the fence. This refcount is
	 * put when the fence is signaled.
	 */
	kfence->sync_file = sync_file_create(&kfence->fence);

	if (kfence->sync_file == NULL) {
		kgsl_sync_timeline_put(ktimeline);
		dev_err(context->device->dev, "Create sync_file failed\n");
		kfree(kfence);
		return NULL;
	}

	/* sync_file can outlive the KGSL file that pins these fence operations. */
	__module_get(THIS_MODULE);
	spin_lock_irqsave(&ktimeline->lock, flags);
	list_add_tail(&kfence->child_list, &ktimeline->child_list_head);
	spin_unlock_irqrestore(&ktimeline->lock, flags);

	return kfence;
}

static void kgsl_sync_fence_release(struct dma_fence *fence)
{
	struct kgsl_sync_fence *kfence = (struct kgsl_sync_fence *)fence;

	if (kfence->hw_client)
		kgsl_hw_fence_destroy(kfence);

	kgsl_sync_timeline_put(kfence->parent);
	dma_fence_free(fence);
	module_put(THIS_MODULE);
}

/* Called with ktimeline->lock held */
static bool kgsl_sync_fence_has_signaled(struct dma_fence *fence)
{
	struct kgsl_sync_fence *kfence = (struct kgsl_sync_fence *)fence;
	struct kgsl_sync_timeline *ktimeline = kfence->parent;
	unsigned int ts = kfence->timestamp;

	return (timestamp_cmp(ktimeline->last_timestamp, ts) >= 0);
}

static bool kgsl_enable_signaling(struct dma_fence *fence)
{
	return !kgsl_sync_fence_has_signaled(fence);
}

struct kgsl_sync_fence_event_priv {
	struct kgsl_context *context;
	unsigned int timestamp;
};

/**
 * kgsl_sync_fence_event_cb - Event callback for a fence timestamp event
 * @device - The KGSL device that expired the timestamp
 * @context- Pointer to the context that owns the event
 * @priv: Private data for the callback
 * @result - Result of the event (retired or canceled)
 *
 * Signal a fence following the expiration of a timestamp
 */

static void kgsl_sync_fence_event_cb(struct kgsl_device *device,
		struct kgsl_event_group *group, void *priv, int result)
{
	struct kgsl_sync_fence_event_priv *ev = priv;

	kgsl_sync_timeline_signal(ev->context->ktimeline, ev->timestamp);
	kgsl_context_put(ev->context);
	kfree(ev);
}

static int _add_fence_event(struct kgsl_device *device,
	struct kgsl_context *context, unsigned int timestamp)
{
	struct kgsl_sync_fence_event_priv *event;
	int ret;

	event = kmalloc(sizeof(*event), GFP_KERNEL);
	if (event == NULL)
		return -ENOMEM;

	/*
	 * Increase the refcount for the context to keep it through the
	 * callback
	 */
	if (!_kgsl_context_get(context)) {
		kfree(event);
		return -ENOENT;
	}

	event->context = context;
	event->timestamp = timestamp;

	ret = kgsl_add_event(device, &context->events, timestamp,
		kgsl_sync_fence_event_cb, event);

	if (ret) {
		kgsl_context_put(context);
		kfree(event);
	}

	return ret;
}

/* Only to be used if creating a related event failed */
static void kgsl_sync_cancel(struct kgsl_sync_fence *kfence)
{
	spin_lock(&kfence->parent->lock);
	if (!list_empty(&kfence->child_list)) {
		list_del_init(&kfence->child_list);
		dma_fence_put(&kfence->fence);
	}
	spin_unlock(&kfence->parent->lock);
}

/**
 * kgsl_add_fence_event - Create a new fence event
 * @device - KGSL device to create the event on
 * @timestamp - Timestamp to trigger the event
 * @data - Return fence fd stored in struct kgsl_timestamp_event_fence
 * @len - length of the fence event
 * @owner - driver instance that owns this event
 * @returns 0 on success or error code on error
 *
 * Create a fence and register an event to signal the fence when
 * the timestamp expires
 */

int kgsl_add_fence_event(struct kgsl_device *device,
	u32 context_id, u32 timestamp, void __user *data, int len,
	struct kgsl_device_private *owner)
{
	struct kgsl_timestamp_event_fence priv;
	struct kgsl_context *context;
	struct kgsl_sync_fence *kfence = NULL;
	int ret = -EINVAL;
	unsigned int cur;
	bool retired = false;

	priv.fence_fd = -1;

	if (len != sizeof(priv))
		return -EINVAL;

	context = kgsl_context_get_owner(owner, context_id);

	if (context == NULL)
		return -EINVAL;

	if (test_bit(KGSL_CONTEXT_PRIV_INVALID, &context->priv))
		goto out;

	kfence = kgsl_sync_fence_create(context, timestamp);
	if (kfence == NULL) {
		ret = -ENOMEM;
		goto out;
	}

	priv.fence_fd = get_unused_fd_flags(0);
	if (priv.fence_fd < 0) {
		dev_crit_ratelimited(device->dev,
					"Unable to get a file descriptor: %d\n",
					priv.fence_fd);
		ret = priv.fence_fd;
		goto out;
	}

	/*
	 * If the timestamp hasn't expired yet create an event to trigger it.
	 * Otherwise, just signal the fence - there is no reason to go through
	 * the effort of creating a fence we don't need.
	 */

	kgsl_readtimestamp(device, context, KGSL_TIMESTAMP_RETIRED, &cur);

	retired = timestamp_cmp(cur, timestamp) >= 0;

	if (retired) {
		ret = 0;
		kgsl_sync_timeline_signal(context->ktimeline, cur);
	} else {
		ret = _add_fence_event(device, context, timestamp);
		if (ret)
			goto out;
	}

	if (copy_to_user(data, &priv, sizeof(priv))) {
		ret = -EFAULT;
		goto out;
	}

	if (!retired)
		device->ftbl->create_hw_fence(device, kfence);

	fd_install(priv.fence_fd, kfence->sync_file->file);

out:
	kgsl_context_put(context);
	if (ret) {
		if (priv.fence_fd >= 0)
			put_unused_fd(priv.fence_fd);

		if (kfence) {
			kgsl_sync_cancel(kfence);
			/*
			 * Put the refcount of sync file. This will release
			 * kfence->fence as well.
			 */
			fput(kfence->sync_file->file);
		}
	}
	return ret;
}

static const char *kgsl_sync_fence_driver_name(struct dma_fence *fence)
{
	return "kgsl-timeline";
}

static const char *kgsl_sync_timeline_name(struct dma_fence *fence)
{
	struct kgsl_sync_fence *kfence = (struct kgsl_sync_fence *)fence;
	struct kgsl_sync_timeline *ktimeline = kfence->parent;

	return ktimeline->name;
}

int kgsl_sync_timeline_create(struct kgsl_context *context)
{
	struct kgsl_sync_timeline *ktimeline;

	/* Put context at detach time */
	if (!_kgsl_context_get(context))
		return -ENOENT;

	ktimeline = kzalloc(sizeof(*ktimeline), GFP_KERNEL);
	if (ktimeline == NULL) {
		kgsl_context_put(context);
		return -ENOMEM;
	}

	kref_init(&ktimeline->kref);
	snprintf(ktimeline->name, sizeof(ktimeline->name),
		"%s_%u-%.15s(%d)-%.15s(%d)",
		context->device->name, context->id,
		current->group_leader->comm, current->group_leader->pid,
		current->comm, current->pid);

	ktimeline->fence_context = dma_fence_context_alloc(1);
	ktimeline->last_timestamp = 0;
	INIT_LIST_HEAD(&ktimeline->child_list_head);
	spin_lock_init(&ktimeline->lock);
	ktimeline->device = context->device;

	/*
	 * The context pointer is valid till detach time, where we put the
	 * refcount on the context
	 */
	ktimeline->context = context;

	context->ktimeline = ktimeline;

	return 0;
}

void kgsl_sync_timeline_signal(struct kgsl_sync_timeline *ktimeline,
					unsigned int timestamp)
{
	unsigned long flags;
	struct kgsl_sync_fence *kfence, *next;

	if (!kref_get_unless_zero(&ktimeline->kref))
		return;

	spin_lock_irqsave(&ktimeline->lock, flags);
	if (timestamp_cmp(timestamp, ktimeline->last_timestamp) > 0)
		ktimeline->last_timestamp = timestamp;

	list_for_each_entry_safe(kfence, next, &ktimeline->child_list_head,
				child_list) {
		if (dma_fence_is_signaled_locked(&kfence->fence)) {
			list_del_init(&kfence->child_list);
			dma_fence_put(&kfence->fence);
		}
	}

	spin_unlock_irqrestore(&ktimeline->lock, flags);
	kgsl_sync_timeline_put(ktimeline);
}

void kgsl_sync_timeline_detach(struct kgsl_sync_timeline *ktimeline)
{
	unsigned long flags;
	struct kgsl_context *context = ktimeline->context;

	/* Set context pointer to NULL and drop our refcount on the context */
	spin_lock_irqsave(&ktimeline->lock, flags);
	ktimeline->context = NULL;
	spin_unlock_irqrestore(&ktimeline->lock, flags);
	kgsl_context_put(context);
}

static void kgsl_sync_timeline_destroy(struct kref *kref)
{
	struct kgsl_sync_timeline *ktimeline =
		container_of(kref, struct kgsl_sync_timeline, kref);

	kfree(ktimeline);
}

void kgsl_sync_timeline_put(struct kgsl_sync_timeline *ktimeline)
{
	if (ktimeline)
		kref_put(&ktimeline->kref, kgsl_sync_timeline_destroy);
}

static const struct dma_fence_ops kgsl_sync_fence_ops = {
	.get_driver_name = kgsl_sync_fence_driver_name,
	.get_timeline_name = kgsl_sync_timeline_name,
	.enable_signaling = kgsl_enable_signaling,
	.signaled = kgsl_sync_fence_has_signaled,
	.wait = dma_fence_default_wait,
	.release = kgsl_sync_fence_release,
};

static void kgsl_sync_fence_callback(struct dma_fence *fence,
					 struct dma_fence_cb *cb)
{
	struct kgsl_sync_fence_cb *kcb = (struct kgsl_sync_fence_cb *)cb;

	kcb->func(kcb->priv);
}

bool is_kgsl_fence(struct dma_fence *f)
{
	if (f->ops == &kgsl_sync_fence_ops)
		return true;

	return false;
}

static void kgsl_count_hw_fences(struct kgsl_drawobj_sync_event *event, struct dma_fence *fence)
{
	struct kgsl_drawobj_sync *syncobj = event->syncobj;
	u32 max_hw_fence = event->device->max_syncobj_hw_fence_count;

	if (syncobj->flags & KGSL_SYNCOBJ_SW)
		return;

	if (!kgsl_is_hw_fence(fence)) {
		/*
		 * Ignore software fences that are already signaled. Even one unsignaled sw-only
		 * fence in this sync object means we can't send this sync object to the hardware
		 */
		if (!dma_fence_is_signaled(fence))
			syncobj->flags |= KGSL_SYNCOBJ_SW;
		return;
	}

	if (!syncobj->hw_fences) {
		syncobj->hw_fences = kcalloc(max_hw_fence, sizeof(*syncobj->hw_fences), GFP_KERNEL);
		if (!syncobj->hw_fences) {
			syncobj->flags |= KGSL_SYNCOBJ_SW;
			return;
		}
	}

	if (syncobj->num_hw_fence < max_hw_fence)
		syncobj->hw_fences[syncobj->num_hw_fence++].fence = fence;
	else
		syncobj->flags |= KGSL_SYNCOBJ_SW;
}

void kgsl_get_fence_name(struct dma_fence *f, char *name, u32 max_size)
{
	scnprintf(name, max_size, "%s %s: %llu", f->ops->get_driver_name(f),
			f->ops->get_timeline_name(f), f->seqno);
}
void kgsl_get_fence_info(struct kgsl_drawobj_sync_event *event)
{
	unsigned int num_fences;
	struct dma_fence *fence, **fences;
	struct dma_fence_array *array;
	struct event_fence_info *info_ptr = event->priv;
	int i;

	fence = event->handle->fence;

	array = to_dma_fence_array(fence);
	if (array != NULL) {
		num_fences = array->num_fences;
		fences = array->fences;
	} else {
		num_fences = 1;
		fences = &fence;
	}

	if (!info_ptr)
		goto count;

	info_ptr->fences = kcalloc(num_fences, sizeof(struct fence_info),
			GFP_KERNEL);
	if (info_ptr->fences == NULL)
		goto count;

	info_ptr->num_fences = num_fences;

	for (i = 0; i < num_fences; i++) {
		struct dma_fence *f = fences[i];
		struct fence_info *fi = &info_ptr->fences[i];

		kgsl_get_fence_name(f, fi->name, sizeof(fi->name));

		kgsl_count_hw_fences(event, f);
	}

	return;
count:
	for (i = 0; i < num_fences; i++)
		kgsl_count_hw_fences(event, fences[i]);
}

struct kgsl_sync_fence_cb *kgsl_sync_fence_async_wait(int fd,
	bool (*func)(void *priv), void *priv)
{
	struct kgsl_sync_fence_cb *kcb;
	struct dma_fence *fence;
	int status;

	fence = sync_file_get_fence(fd);
	if (fence == NULL)
		return ERR_PTR(-EINVAL);

	/* create the callback */
	kcb = kzalloc(sizeof(*kcb), GFP_KERNEL);
	if (kcb == NULL) {
		dma_fence_put(fence);
		return ERR_PTR(-ENOMEM);
	}

	kcb->fence = fence;
	kcb->priv = priv;
	kcb->func = func;

	/* if status then error or signaled */
	status = dma_fence_add_callback(fence, &kcb->fence_cb,
				kgsl_sync_fence_callback);

	if (status) {
		kfree(kcb);
		if (!dma_fence_is_signaled(fence))
			kcb = ERR_PTR(status);
		else
			kcb = NULL;
		dma_fence_put(fence);
	}

	return kcb;
}

/*
 * Cancel the fence async callback.
 */
void kgsl_sync_fence_async_cancel(struct kgsl_sync_fence_cb *kcb)
{
	if (kcb == NULL)
		return;

	dma_fence_remove_callback(kcb->fence, &kcb->fence_cb);
}

struct kgsl_syncsource {
	struct kref refcount;
	char name[32];
	int id;
	struct kgsl_process_private *private;
	struct list_head child_list_head;
	spinlock_t lock;
};

struct kgsl_syncsource_fence {
	struct dma_fence fence;
	struct kgsl_syncsource *parent;
	struct list_head child_list;
};

static const struct dma_fence_ops kgsl_syncsource_fence_ops;

long kgsl_ioctl_syncsource_create(struct kgsl_device_private *dev_priv,
					unsigned int cmd, void *data)
{
	struct kgsl_syncsource *syncsource = NULL;
	struct kgsl_syncsource_create *param = data;
	int ret = -EINVAL;
	int id = 0;
	struct kgsl_process_private *private = dev_priv->process_priv;

	if (!kgsl_process_private_get(private))
		return ret;

	syncsource = kzalloc(sizeof(*syncsource), GFP_KERNEL);
	if (syncsource == NULL) {
		ret = -ENOMEM;
		goto out;
	}

	kref_init(&syncsource->refcount);
	snprintf(syncsource->name, sizeof(syncsource->name),
		"kgsl-syncsource-pid-%d", current->group_leader->pid);
	syncsource->private = private;
	INIT_LIST_HEAD(&syncsource->child_list_head);
	spin_lock_init(&syncsource->lock);

	idr_preload(GFP_KERNEL);
	spin_lock(&private->syncsource_lock);
	id = idr_alloc(&private->syncsource_idr, syncsource, 1, 0, GFP_NOWAIT);
	if (id > 0) {
		syncsource->id = id;
		param->id = id;
		ret = 0;
	} else {
		ret = id;
	}

	spin_unlock(&private->syncsource_lock);
	idr_preload_end();

out:
	if (ret) {
		kgsl_process_private_put(private);
		kfree(syncsource);
	}

	return ret;
}

static struct kgsl_syncsource *
kgsl_syncsource_get(struct kgsl_process_private *private, int id)
{
	int result = 0;
	struct kgsl_syncsource *syncsource = NULL;

	spin_lock(&private->syncsource_lock);

	syncsource = idr_find(&private->syncsource_idr, id);
	if (syncsource)
		result = kref_get_unless_zero(&syncsource->refcount);

	spin_unlock(&private->syncsource_lock);

	return result ? syncsource : NULL;
}

static void kgsl_syncsource_destroy(struct kref *kref)
{
	struct kgsl_syncsource *syncsource = container_of(kref,
						struct kgsl_syncsource,
						refcount);

	struct kgsl_process_private *private = syncsource->private;

	/* Done with process private. Release the refcount */
	kgsl_process_private_put(private);

	kfree(syncsource);
}

void kgsl_syncsource_put(struct kgsl_syncsource *syncsource)
{
	if (syncsource)
		kref_put(&syncsource->refcount, kgsl_syncsource_destroy);
}

static void kgsl_syncsource_cleanup(struct kgsl_process_private *private,
				struct kgsl_syncsource *syncsource)
{
	struct kgsl_syncsource_fence *sfence, *next;
	unsigned long flags;

	/* Signal all fences to release any callbacks */
	spin_lock_irqsave(&syncsource->lock, flags);

	list_for_each_entry_safe(sfence, next, &syncsource->child_list_head,
				child_list) {
		dma_fence_signal_locked(&sfence->fence);
		list_del_init(&sfence->child_list);
	}

	spin_unlock_irqrestore(&syncsource->lock, flags);

	/* put reference from syncsource creation */
	kgsl_syncsource_put(syncsource);
}

long kgsl_ioctl_syncsource_destroy(struct kgsl_device_private *dev_priv,
					unsigned int cmd, void *data)
{
	struct kgsl_syncsource_destroy *param = data;
	struct kgsl_syncsource *syncsource = NULL;
	struct kgsl_process_private *private = dev_priv->process_priv;

	spin_lock(&private->syncsource_lock);
	syncsource = idr_find(&private->syncsource_idr, param->id);

	if (syncsource == NULL) {
		spin_unlock(&private->syncsource_lock);
		return -EINVAL;
	}

	if (syncsource->id != 0) {
		idr_remove(&private->syncsource_idr, syncsource->id);
		syncsource->id = 0;
	}
	spin_unlock(&private->syncsource_lock);

	kgsl_syncsource_cleanup(private, syncsource);
	return 0;
}

long kgsl_ioctl_syncsource_create_fence(struct kgsl_device_private *dev_priv,
					unsigned int cmd, void *data)
{
	struct kgsl_syncsource_create_fence *param = data;
	struct kgsl_syncsource *syncsource = NULL;
	int ret = -EINVAL;
	struct kgsl_syncsource_fence *sfence = NULL;
	struct sync_file *sync_file = NULL;
	int fd = -1;
	unsigned long flags;

	/*
	 * Take a refcount that is released when the fence is released
	 * (or if fence can't be added to the syncsource).
	 */
	syncsource = kgsl_syncsource_get(dev_priv->process_priv,
					param->id);
	if (syncsource == NULL)
		goto out;

	sfence = kzalloc(sizeof(*sfence), GFP_KERNEL);
	if (sfence == NULL) {
		ret = -ENOMEM;
		goto out;
	}
	sfence->parent = syncsource;

	/* Even a failed sync_file_create() drops the fence via its release op. */
	__module_get(THIS_MODULE);
	dma_fence_init(&sfence->fence, &kgsl_syncsource_fence_ops,
		&syncsource->lock, dma_fence_context_alloc(1), 1);

	sync_file = sync_file_create(&sfence->fence);

	if (sync_file == NULL) {
		dev_err(dev_priv->device->dev,
			     "Create sync_file failed\n");
		ret = -ENOMEM;
		goto out;
	}

	fd = get_unused_fd_flags(0);
	if (fd < 0) {
		ret = -EBADF;
		goto out;
	}
	ret = 0;

	fd_install(fd, sync_file->file);

	param->fence_fd = fd;

	spin_lock_irqsave(&syncsource->lock, flags);
	list_add_tail(&sfence->child_list, &syncsource->child_list_head);
	spin_unlock_irqrestore(&syncsource->lock, flags);
out:
	/*
	 * We're transferring ownership of the fence to the sync file.
	 * The sync file takes an extra refcount when it is created, so put
	 * our refcount.
	 */
	if (sync_file)
		dma_fence_put(&sfence->fence);

	if (ret) {
		if (sync_file)
			fput(sync_file->file);
		else if (sfence)
			dma_fence_put(&sfence->fence);
		else
			kgsl_syncsource_put(syncsource);
	}

	return ret;
}

static int kgsl_syncsource_signal(struct kgsl_syncsource *syncsource,
					struct dma_fence *fence)
{
	struct kgsl_syncsource_fence *sfence, *next;
	int ret = -EINVAL;
	unsigned long flags;

	spin_lock_irqsave(&syncsource->lock, flags);

	list_for_each_entry_safe(sfence, next, &syncsource->child_list_head,
				child_list) {
		if (fence == &sfence->fence) {
			dma_fence_signal_locked(fence);
			list_del_init(&sfence->child_list);

			ret = 0;
			break;
		}
	}

	spin_unlock_irqrestore(&syncsource->lock, flags);

	return ret;
}

long kgsl_ioctl_syncsource_signal_fence(struct kgsl_device_private *dev_priv,
					unsigned int cmd, void *data)
{
	int ret = -EINVAL;
	struct kgsl_syncsource_signal_fence *param = data;
	struct kgsl_syncsource *syncsource = NULL;
	struct dma_fence *fence = NULL;

	syncsource = kgsl_syncsource_get(dev_priv->process_priv,
					param->id);
	if (syncsource == NULL)
		goto out;

	fence = sync_file_get_fence(param->fence_fd);
	if (fence == NULL) {
		ret = -EBADF;
		goto out;
	}

	ret = kgsl_syncsource_signal(syncsource, fence);
out:
	if (fence)
		dma_fence_put(fence);
	if (syncsource)
		kgsl_syncsource_put(syncsource);
	return ret;
}

static void kgsl_syncsource_fence_release(struct dma_fence *fence)
{
	struct kgsl_syncsource_fence *sfence =
			(struct kgsl_syncsource_fence *)fence;

	/* Signal if it's not signaled yet */
	kgsl_syncsource_signal(sfence->parent, fence);

	/* Release the refcount on the syncsource */
	kgsl_syncsource_put(sfence->parent);
	dma_fence_free(fence);
	module_put(THIS_MODULE);
}

void kgsl_syncsource_process_release_syncsources(
		struct kgsl_process_private *private)
{
	struct kgsl_syncsource *syncsource;
	int next = 0;

	while (1) {
		spin_lock(&private->syncsource_lock);
		syncsource = idr_get_next(&private->syncsource_idr, &next);

		if (syncsource == NULL) {
			spin_unlock(&private->syncsource_lock);
			break;
		}

		if (syncsource->id != 0) {
			idr_remove(&private->syncsource_idr, syncsource->id);
			syncsource->id = 0;
		}
		spin_unlock(&private->syncsource_lock);

		kgsl_syncsource_cleanup(private, syncsource);
		next = next + 1;
	}
}

static const char *kgsl_syncsource_get_timeline_name(struct dma_fence *fence)
{
	struct kgsl_syncsource_fence *sfence =
			(struct kgsl_syncsource_fence *)fence;
	struct kgsl_syncsource *syncsource = sfence->parent;

	return syncsource->name;
}

static bool kgsl_syncsource_enable_signaling(struct dma_fence *fence)
{
	return true;
}

static const char *kgsl_syncsource_driver_name(struct dma_fence *fence)
{
	return "kgsl-syncsource-timeline";
}

static const struct dma_fence_ops kgsl_syncsource_fence_ops = {
	.get_driver_name = kgsl_syncsource_driver_name,
	.get_timeline_name = kgsl_syncsource_get_timeline_name,
	.enable_signaling = kgsl_syncsource_enable_signaling,
	.wait = dma_fence_default_wait,
	.release = kgsl_syncsource_fence_release,
};

