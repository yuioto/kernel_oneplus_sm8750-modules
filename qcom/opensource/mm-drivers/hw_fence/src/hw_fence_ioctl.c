// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2022-2024 Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/file.h>
#include <linux/fs.h>
#include <linux/ioctl.h>
#include <linux/types.h>
#include <linux/sync_file.h>
#include <linux/xarray.h>

#include "hw_fence_drv_priv.h"
#include "hw_fence_drv_utils.h"
#include "hw_fence_drv_ipc.h"
#include "hw_fence_drv_debug.h"
#include "hw_fence_drv_fence.h"

#define HW_SYNC_IOCTL_COUNT		ARRAY_SIZE(hw_sync_debugfs_ioctls)
#define HW_FENCE_ARRAY_SIZE		10
#define HW_SYNC_IOC_MAGIC		'W'
#define HW_SYNC_IOC_REG_CLIENT	_IOWR(HW_SYNC_IOC_MAGIC, 10, unsigned long)
#define HW_SYNC_IOC_UNREG_CLIENT	_IOWR(HW_SYNC_IOC_MAGIC, 11, unsigned long)
#define HW_SYNC_IOC_CREATE_FENCE	_IOWR(HW_SYNC_IOC_MAGIC, 12,\
						struct hw_fence_sync_create_data)
#define HW_SYNC_IOC_CREATE_FENCE_ARRAY	_IOWR(HW_SYNC_IOC_MAGIC, 14,\
						struct hw_fence_array_sync_create_data)
#define HW_SYNC_IOC_REG_FOR_WAIT	_IOWR(HW_SYNC_IOC_MAGIC, 16, int)
#define HW_SYNC_IOC_FENCE_SIGNAL	_IOWR(HW_SYNC_IOC_MAGIC, 17, unsigned long)
#define HW_SYNC_IOC_FENCE_WAIT	_IOWR(HW_SYNC_IOC_MAGIC, 18, int)
#define HW_SYNC_IOC_RESET_CLIENT	_IOWR(HW_SYNC_IOC_MAGIC, 19, unsigned long)
#define HW_FENCE_IOCTL_NR(n)			(_IOC_NR(n) - 2)
#define HW_IOCTL_DEF(ioctl, _func)	\
	[HW_FENCE_IOCTL_NR(ioctl)] = {		\
		.cmd = ioctl,			\
		.func = _func,			\
		.name = #ioctl			\
	}

/**
 * struct hw_sync_obj - per client hw sync object.
 * @lock: serialize file operations except for the wait itself
 * @pending: validation fences awaiting submission to the controller
 * @context: context id used to create fences.
 * @client_id: to uniquely represent client.
 * @client_handle: Pointer to the structure holding the resources
 *                 allocated to the client.
 * @mem_descriptor: Memory descriptor of the queue allocated by the
 *                  hardware fence driver for each client during register.
 */
struct hw_sync_obj {
	struct mutex lock;
	struct xarray pending;
	u64 context;
	int client_id;
	void *client_handle;
	struct msm_hw_fence_mem_addr mem_descriptor;
};

/**
 * struct hw_fence_sync_create_data - data used in creating fences.
 * @seqno: sequence number.
 * @incr_context: if set, then the context would be incremented.
 * @fence: returns the fd of the new sync_file with the created fence.
 * @hash: fence hash
 */
struct hw_fence_sync_create_data {
	u64 seqno;
	bool incr_context;
	__s32 fence;
	u64 hash;
};

/**
 * struct hw_fence_array_sync_create_data - data used in creating multiple fences.
 * @seqno: sequence number used to create fence array.
 * @num_fences: number of fence fds received.
 * @fences: array of fence fds.
 * @fence_array_fd: fd of fence array.
 */
struct hw_fence_array_sync_create_data {
	u64 seqno;
	int num_fences;
	u64 fences[HW_FENCE_ARRAY_SIZE];
	__s32 fence_array_fd;
};

/**
 * struct hw_fence_sync_signal_data - data used to signal fences.
 * @hash: hash of the fence.
 * @error_flag: error flag
 */
struct hw_fence_sync_signal_data {
	u64 hash;
	u32 error_flag;
};

/**
 * struct hw_fence_sync_wait_data - data used to wait on fences.
 * @fence: fence fd.
 * @timeout_ms: fence wait time out.
 */
struct hw_fence_sync_wait_data {
	__s32 fence;
	u64 timeout_ms;
};

/**
 * struct hw_fence_sync_reset_data - data used to reset client.
 * @client_id: client id.
 * @reset_flag: reset flag
 */
struct hw_fence_sync_reset_data {
	int client_id;
	u32 reset_flag;
};

typedef long hw_fence_ioctl_t(struct hw_sync_obj *obj, unsigned long arg);

/**
 * struct hw_sync_ioctl_def - hw_sync driver ioctl entry
 * @cmd: ioctl command number, without flags
 * @func: handler for this ioctl
 * @name: user-readable name for debug output
 */
struct hw_sync_ioctl_def {
	unsigned int cmd;
	hw_fence_ioctl_t *func;
	const char *name;
};

static bool _is_valid_client(struct hw_sync_obj *obj)
{
	if (!obj || !obj->client_handle)
		return false;

	if (obj->client_id < HW_FENCE_CLIENT_ID_VAL0 || obj->client_id > HW_FENCE_CLIENT_ID_VAL6) {
		HWFNC_ERR("invalid client_id:%d min:%d max:%d\n", obj->client_id,
				HW_FENCE_CLIENT_ID_VAL0, HW_FENCE_CLIENT_ID_VAL6);
		return false;
	}

	return true;
}

static int _get_client_id(struct hw_sync_obj *obj, unsigned long arg)
{
	int client_id;

	if (copy_from_user(&client_id, (void __user *)arg, sizeof(client_id)))
		return -EFAULT;

	if (!obj)
		return -EINVAL;

	if (client_id < HW_FENCE_CLIENT_ID_VAL0 || client_id > HW_FENCE_CLIENT_ID_VAL6) {
		HWFNC_ERR("invalid client_id:%d min:%d max:%d\n", client_id,
				HW_FENCE_CLIENT_ID_VAL0, HW_FENCE_CLIENT_ID_VAL6);
		return -EINVAL;
	}

	return client_id;
}

static struct dma_fence *_hw_sync_get_fence(int fd)
{
	return fd >= 0 ? sync_file_get_fence(fd) : NULL;
}

static int hw_sync_debugfs_open(struct inode *inode, struct file *file)
{
	struct hw_sync_obj *obj;

	obj = kzalloc(sizeof(*obj), GFP_KERNEL);
	if (!obj)
		return -ENOMEM;

	mutex_init(&obj->lock);
	xa_init(&obj->pending);
	obj->context = dma_fence_context_alloc(1);
	file->private_data = obj;

	return 0;
}

static void hw_sync_cancel(struct hw_sync_obj *obj, struct dma_fence *fence, u64 hash)
{
	struct msm_hw_fence_client *client = obj->client_handle;

	hw_fence_signal_fence(hw_fence_drv_data, fence, hash, MSM_HW_FENCE_ERROR_RESET,
			      !client->skip_fctl_ref);

	dma_fence_set_error(fence, -ECANCELED);
	dma_fence_signal(fence);
	dma_fence_put(fence);
}

static void hw_sync_cancel_pending(struct hw_sync_obj *obj)
{
	struct dma_fence *fence;
	unsigned long hash;

	if (!obj->client_handle)
		return;

	xa_for_each(&obj->pending, hash, fence) {
		xa_erase(&obj->pending, hash);
		hw_sync_cancel(obj, fence, hash);
	}
}

static void hw_sync_dispose(struct hw_sync_obj *obj)
{
	if (!obj->client_handle)
		return;

	hw_sync_cancel_pending(obj);
	msm_hw_fence_deregister(obj->client_handle);
	obj->client_handle = NULL;
	obj->client_id = 0;
}

static int hw_sync_debugfs_release(struct inode *inode, struct file *file)
{
	struct hw_sync_obj *obj = file->private_data;

	hw_sync_dispose(obj);
	xa_destroy(&obj->pending);
	kfree(obj);
	return 0;
}

static long hw_sync_ioctl_reg_client(struct hw_sync_obj *obj, unsigned long arg)
{
	int id = _get_client_id(obj, arg);
	void *handle;

	if (id < 0)
		return id;
	if (obj->client_handle)
		return -EALREADY;

	handle = msm_hw_fence_register(id, &obj->mem_descriptor);
	if (IS_ERR_OR_NULL(handle))
		return handle ? PTR_ERR(handle) : -ENODEV;

	obj->client_handle = handle;
	obj->client_id = id;
	return 0;
}

static long hw_sync_ioctl_unreg_client(struct hw_sync_obj *obj, unsigned long arg)
{
	int id = _get_client_id(obj, arg);

	if (id < 0)
		return id;
	if (!obj->client_handle || id != obj->client_id)
		return -EINVAL;

	hw_sync_dispose(obj);
	return 0;
}

/* The caller keeps its reference. Only a published sync file owns a new one. */
static int hw_sync_publish(struct dma_fence *fence, unsigned long arg, void *data, size_t size,
			   s32 *out_fd)
{
	struct sync_file *sync_file;
	int fd = get_unused_fd_flags(O_CLOEXEC);

	if (fd < 0)
		return fd;

	sync_file = sync_file_create(fence);
	if (!sync_file) {
		put_unused_fd(fd);
		return -ENOMEM;
	}

	*out_fd = fd;
	if (copy_to_user((void __user *)arg, data, size)) {
		fput(sync_file->file);
		put_unused_fd(fd);
		return -EFAULT;
	}

	fd_install(fd, sync_file->file);
	return 0;
}

static long hw_sync_ioctl_create_fence(struct hw_sync_obj *obj, unsigned long arg)
{
	struct msm_hw_fence_create_params params = {};
	struct hw_fence_sync_create_data data;
	struct dma_fence *fence;
	int ret;

	if (!_is_valid_client(obj))
		return -EINVAL;
	if (copy_from_user(&data, (void __user *)arg, sizeof(data)))
		return -EFAULT;

	fence = hw_dma_fence_init(obj->client_handle, obj->context, data.seqno);
	if (IS_ERR(fence))
		return PTR_ERR(fence);

	params.fence = fence;
	params.handle = &data.hash;
	ret = msm_hw_fence_create(obj->client_handle, &params);
	if (ret) {
		dma_fence_put(fence);
		return ret;
	}

	ret = xa_insert(&obj->pending, data.hash, fence, GFP_KERNEL);
	if (ret)
		goto cancel;
	ret = hw_sync_publish(fence, arg, &data, sizeof(data), &data.fence);
	if (ret) {
		xa_erase(&obj->pending, data.hash);
		goto cancel;
	}

	if (data.incr_context)
		obj->context = dma_fence_context_alloc(1);
	return 0;
cancel:
	hw_sync_cancel(obj, fence, data.hash);
	return ret;
}

static long hw_sync_ioctl_create_fence_array(struct hw_sync_obj *obj, unsigned long arg)
{
	struct hw_fence_array_sync_create_data data;
	struct dma_fence_array *array;
	struct dma_fence **fences;
	int i, ret = -EINVAL;

	if (!_is_valid_client(obj))
		return -EINVAL;
	if (copy_from_user(&data, (void __user *)arg, sizeof(data)))
		return -EFAULT;
	if (data.num_fences <= 0 || data.num_fences > HW_FENCE_ARRAY_SIZE)
		return -EINVAL;

	fences = kcalloc(data.num_fences, sizeof(*fences), GFP_KERNEL);
	if (!fences)
		return -ENOMEM;

	for (i = 0; i < data.num_fences; i++) {
		if (data.fences[i] > INT_MAX)
			goto put_children;
		fences[i] = _hw_sync_get_fence(data.fences[i]);
		if (!fences[i])
			goto put_children;
		if (dma_fence_is_container(fences[i])) {
			dma_fence_put(fences[i]);
			goto put_children;
		}
	}

	array = dma_fence_array_create(i, fences, obj->context, data.seqno);
	if (!array) {
		ret = -ENOMEM;
		goto put_children;
	}

	ret = hw_sync_publish(&array->base, arg, &data, sizeof(data), &data.fence_array_fd);
	dma_fence_put(&array->base);
	return ret;

put_children:
	while (i)
		dma_fence_put(fences[--i]);
	kfree(fences);
	return ret;
}

static long hw_sync_ioctl_reg_for_wait(struct hw_sync_obj *obj, unsigned long arg)
{
	struct dma_fence *fence;
	int ret, fd, num_fences = 1;

	if (!_is_valid_client(obj))
		return -EINVAL;

	if (copy_from_user(&fd, (void __user *)arg, sizeof(fd)))
		return -EFAULT;

	fence = (struct dma_fence *)_hw_sync_get_fence(fd);
	if (!fence) {
		HWFNC_ERR("Invalid fence fd: %d\n", fd);
		return -EINVAL;
	}

	ret = msm_hw_fence_wait_update(obj->client_handle, &fence, num_fences, 1);

	/* Decrement the refcount that hw_sync_get_fence increments */
	dma_fence_put(fence);

	return ret;
}

static long hw_sync_ioctl_fence_signal(struct hw_sync_obj *obj, unsigned long arg)
{
	struct msm_hw_fence_client *client = obj->client_handle;
	struct hw_fence_sync_signal_data data;
	struct dma_fence *fence;
	int ret, signal_id;

	if (!_is_valid_client(obj))
		return -EINVAL;
	if (copy_from_user(&data, (void __user *)arg, sizeof(data)))
		return -EFAULT;

	signal_id = dbg_out_clients_signal_map_no_dpu[obj->client_id].ipc_signal_id;
	if (signal_id < 0 || !xa_load(&obj->pending, data.hash))
		return -EINVAL;

	ret = msm_hw_fence_update_txq(client, data.hash, 0, data.error_flag);
	if (ret)
		return ret;

	fence = xa_erase(&obj->pending, data.hash);
	ret = msm_hw_fence_trigger_signal(client, client->ipc_client_pid, client->ipc_client_vid,
					  signal_id);
	if (ret || data.error_flag)
		dma_fence_set_error(fence, ret ?: -EIO);
	dma_fence_signal(fence);
	dma_fence_put(fence);
	return ret;
}

static long hw_sync_ioctl_fence_wait(struct hw_sync_obj *obj, unsigned long arg)
{
	struct msm_hw_fence_client *hw_fence_client;
	struct hw_fence_sync_wait_data data;
	struct dma_fence *fence;
	int fd, ret;
	u32 error;

	if (!_is_valid_client(obj))
		return -EINVAL;

	if (copy_from_user(&data, (void __user *)arg, sizeof(data)))
		return -EFAULT;

	fd = data.fence;
	fence = (struct dma_fence *)_hw_sync_get_fence(fd);
	if (!fence) {
		HWFNC_ERR("Invalid fence fd: %d\n", fd);
		return -EINVAL;
	}

	hw_fence_client = (struct msm_hw_fence_client *)obj->client_handle;
	if (!hw_fence_client) {
		HWFNC_ERR("invalid client handle for fd:%d\n", fd);
		/* Decrement the refcount that hw_sync_get_fence increments */
		dma_fence_put(fence);
		return -EINVAL;
	}

	ret = hw_fence_debug_wait_val(hw_fence_drv_data, hw_fence_client, fence, 0, 0,
		data.timeout_ms, &error);
	if (ret)
		HWFNC_ERR("failed to wait for hw-fence client:%d ctx:%llu seq:%llu\n",
			hw_fence_client->client_id, fence->context, fence->seqno);

	/* Decrement the refcount that hw_sync_get_fence increments */
	dma_fence_put(fence);

	return ret;
}

static long hw_sync_ioctl_reset_client(struct hw_sync_obj *obj, unsigned long arg)
{
	int ret;
	struct hw_fence_sync_reset_data data;

	if (!_is_valid_client(obj))
		return -EINVAL;

	if (copy_from_user(&data, (void __user *)arg, sizeof(data)))
		return -EFAULT;

	if (data.client_id != obj->client_id)
		return -EINVAL;
	hw_sync_cancel_pending(obj);
	ret = msm_hw_fence_reset_client(obj->client_handle, data.reset_flag);
	if (ret) {
		HWFNC_ERR("hw fence reset client has failed\n");
		return ret;
	}

	return 0;
}

static const struct hw_sync_ioctl_def hw_sync_debugfs_ioctls[] = {
	HW_IOCTL_DEF(HW_SYNC_IOC_REG_CLIENT, hw_sync_ioctl_reg_client),
	HW_IOCTL_DEF(HW_SYNC_IOC_UNREG_CLIENT, hw_sync_ioctl_unreg_client),
	HW_IOCTL_DEF(HW_SYNC_IOC_CREATE_FENCE, hw_sync_ioctl_create_fence),
	HW_IOCTL_DEF(HW_SYNC_IOC_CREATE_FENCE_ARRAY, hw_sync_ioctl_create_fence_array),
	HW_IOCTL_DEF(HW_SYNC_IOC_REG_FOR_WAIT, hw_sync_ioctl_reg_for_wait),
	HW_IOCTL_DEF(HW_SYNC_IOC_FENCE_SIGNAL, hw_sync_ioctl_fence_signal),
	HW_IOCTL_DEF(HW_SYNC_IOC_FENCE_WAIT, hw_sync_ioctl_fence_wait),
	HW_IOCTL_DEF(HW_SYNC_IOC_RESET_CLIENT, hw_sync_ioctl_reset_client)
};

static long hw_sync_debugfs_ioctl(struct file *file, unsigned int cmd, unsigned long arg)
{
	struct hw_sync_obj *obj = file->private_data;
	int num = HW_FENCE_IOCTL_NR(cmd);
	hw_fence_ioctl_t *func;

	if (num < 0 || num >= HW_SYNC_IOCTL_COUNT) {
		HWFNC_ERR("invalid ioctl num = %d\n", num);
		return -EINVAL;
	}

	func = (&hw_sync_debugfs_ioctls[num])->func;
	if (unlikely(!func || hw_sync_debugfs_ioctls[num].cmd != cmd)) {
		HWFNC_ERR("no function num = %d\n", num);
		return -ENOTTY;
	}

	if (func == hw_sync_ioctl_fence_wait) {
		struct hw_sync_obj snapshot = {};
		struct msm_hw_fence_client *client;
		long ret;

		scoped_guard(mutex, &obj->lock) {
			client = obj->client_handle;
			if (!client)
				return -EINVAL;
			snapshot.client_id = obj->client_id;
			snapshot.client_handle = client;
			kref_get(&client->kref);
		}

		/* Allow a concurrent signal or close without borrowing file state. */
		ret = func(&snapshot, arg);
		msm_hw_fence_deregister(client);
		return ret;
	}

	guard(mutex)(&obj->lock);
	return func(obj, arg);
}

const struct file_operations hw_sync_debugfs_fops = {
	.owner          = THIS_MODULE,
	.open           = hw_sync_debugfs_open,
	.release        = hw_sync_debugfs_release,
	.unlocked_ioctl = hw_sync_debugfs_ioctl,
};
