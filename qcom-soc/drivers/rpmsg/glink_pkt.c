// SPDX-License-Identifier: GPL-2.0-only
/* Copyright (c) 2022-2024, Qualcomm Innovation Center, Inc. All rights reserved. */

#include <linux/platform_device.h>
#include <linux/ipc_logging.h>
#include <linux/refcount.h>
#include <linux/device.h>
#include <linux/module.h>
#include <linux/mm.h>
#include <linux/skbuff.h>
#include <linux/sched/mm.h>
#include <linux/rpmsg.h>
#include <linux/cdev.h>
#include <linux/slab.h>
#include <linux/poll.h>
#include <linux/of.h>
#include <linux/fs.h>
#include <linux/uaccess.h>
#include <linux/termios.h>
#include <linux/string.h>

#include "qcom_glink_native.h"

/* Define IPC Logging Macros */
#define GLINK_PKT_IPC_LOG_PAGE_CNT 32
static void *glink_pkt_ilctxt;

#define GLINK_PKT_INFO(x, ...)						     \
	ipc_log_string(glink_pkt_ilctxt, "[%s]: "x, __func__, ##__VA_ARGS__)

#define GLINK_PKT_ERR(x, ...)						     \
do {									     \
	printk_ratelimited("%s[%s]: " x, KERN_ERR, __func__, ##__VA_ARGS__); \
	ipc_log_string(glink_pkt_ilctxt, "%s[%s]: " x, "", __func__,         \
			##__VA_ARGS__);\
} while (0)

#define GLINK_PKT_IOCTL_MAGIC (0xC3)

#define GLINK_PKT_IOCTL_QUEUE_RX_INTENT \
	_IOW(GLINK_PKT_IOCTL_MAGIC, 0, unsigned int)

struct glink_pkt_zerocopy_receive {
	__u64 address;      /* in: address of mapping */
	__u32 length;       /* out: number of bytes to map/mapped */
	__u32 offset;   /* out: amount of bytes to skip */
};

#define GLINK_PKT_IOCTL_ZC_RECV \
	_IOWR(GLINK_PKT_IOCTL_MAGIC, 1, struct glink_pkt_zerocopy_receive)

#define GLINK_PKT_IOCTL_ZC_DONE \
	_IOWR(GLINK_PKT_IOCTL_MAGIC, 2, struct glink_pkt_zerocopy_receive)

#define MODULE_NAME "glink_pkt"
struct glink_pkt_ports {
	struct class *class;
	dev_t base;
	unsigned int count;
	unsigned int active;
	struct glink_pkt_device *port[];
};

/**
 * struct glink_pkt - driver context, relates rpdev to cdev
 * @dev:	glink pkt device
 * @cdev:	cdev for the glink pkt device
 * @lock:	synchronization of @rpdev and packet read state
 * @ch_open:	wait object for opening the glink channel
 * @refcount:	count how many userspace clients have handles
 * @rpdev:	underlaying rpmsg device
 * @rx_done:	cache whether rpdev can support external rx done
 * @queue_lock:	synchronization of @queue operations
 * @queue:	incoming message queue
 * @readq:	wait object for incoming queue
 * @sig_change:	flag to indicate serial signal change
 * @fragmented_read: set from dt node for partial read
 * @enable_ch_close: set from dt node for unregister driver on close syscall
 * @drv_lock:	lock to protect rpmsg driver variable
 * @drv:	rpmsg driver for registering to rpmsg bus
 * @drv_registered: status of rpmsg driver
 * @removed:	reject new opens after unbind
 * @dev_name:	/dev/@dev_name for glink_pkt device
 * @ch_name:	glink channel to match to
 * @edge:	glink edge to match to
 * @open_tout:	timeout for open syscall, configurable in sysfs
 * @rskb:       current skb being read
 * @rdata:      data pointer in current skb
 * @rdata_len:  remaining data to be read from skb
 */
struct glink_pkt_device {
	struct device dev;
	struct cdev cdev;

	struct mutex lock;
	struct completion ch_open;
	refcount_t refcount;
	struct rpmsg_device *rpdev;
	bool rx_done;

	spinlock_t queue_lock;
	struct sk_buff_head queue;
	struct sk_buff_head pending;
	wait_queue_head_t readq;
	int sig_change;
	bool fragmented_read;
	bool enable_ch_close;

	struct mutex drv_lock;
	struct rpmsg_driver drv;
	bool drv_registered;
	bool removed;

	const char *dev_name;
	const char *ch_name;
	const char *edge;
	int open_tout;

	struct sk_buff *rskb;
	unsigned char *rdata;
	size_t rdata_len;
};

#define dev_to_gpdev(_dev) container_of(_dev, struct glink_pkt_device, dev)
#define cdev_to_gpdev(_cdev) container_of(_cdev, struct glink_pkt_device, cdev)
#define drv_to_rpdrv(_drv) container_of(_drv, struct rpmsg_driver, drv)
#define rpdrv_to_gpdev(_rdrv) container_of(_rdrv, struct glink_pkt_device, drv)

static ssize_t open_timeout_store(struct device *dev,
				  struct device_attribute *attr,
				  const char *buf, size_t n)
{
	struct glink_pkt_device *gpdev = dev_to_gpdev(dev);
	unsigned int seconds;
	int ret;

	ret = kstrtouint(buf, 0, &seconds);
	if (ret)
		return ret;
	if (seconds > INT_MAX / MSEC_PER_SEC)
		return -ERANGE;

	WRITE_ONCE(gpdev->open_tout, seconds);
	return n;
}

static ssize_t open_timeout_show(struct device *dev,
				 struct device_attribute *attr,
				 char *buf)
{
	struct glink_pkt_device *gpdev = dev_to_gpdev(dev);
	return sysfs_emit(buf, "%d\n", READ_ONCE(gpdev->open_tout));
}

static DEVICE_ATTR_RW(open_timeout);

static void glink_pkt_kfree_skb(struct glink_pkt_device *gpdev, struct sk_buff *skb)
{
	int ret;

	if (gpdev->rx_done) {
		GLINK_PKT_INFO("channel:%s\n", gpdev->ch_name);
		ret = qcom_glink_rx_done(gpdev->rpdev->ept, skb->data);
		if (ret < 0)
			GLINK_PKT_INFO("Failed channel:%s ret:%d\n", gpdev->ch_name, ret);
		/*
		 * Data memory is freed by qcom_glink_rx_done(), reset the
		 * skb data pointers so kfree_skb() does not try to free
		 * a second time and originally allocated buffer is freed
		 * correctly.
		 */
		skb->data = skb->head;
	}
	kfree_skb(skb);
}

struct glink_pkt_zerocopy_cb {
	struct file *file;
	struct mm_struct *mm;
	unsigned long address;
	unsigned long length;
};

static void glink_pkt_purge_pending(struct glink_pkt_device *gpdev, struct file *file)
{
	struct address_space *last = NULL;
	struct sk_buff *skb, *tmp;

	lockdep_assert_held(&gpdev->lock);
	skb_queue_walk_safe(&gpdev->pending, skb, tmp) {
		struct glink_pkt_zerocopy_cb *cb = (void *)skb->cb;

		if (file && cb->file != file)
			continue;
		/* At final file release the VMAs are gone. Reset can precede unmap. */
		if (!file && cb->file->f_mapping != last) {
			last = cb->file->f_mapping;
			unmap_mapping_range(last, 0, 0, 1);
		}
		__skb_unlink(skb, &gpdev->pending);
		mmdrop(cb->mm);
		glink_pkt_kfree_skb(gpdev, skb);
	}
}

static void glink_pkt_clear_queues(struct glink_pkt_device *gpdev)
{
	struct sk_buff_head release;
	struct sk_buff *skb;
	unsigned long flags;

	lockdep_assert_held(&gpdev->lock);
	__skb_queue_head_init(&release);
	spin_lock_irqsave(&gpdev->queue_lock, flags);
	if (gpdev->rskb) {
		__skb_queue_tail(&release, gpdev->rskb);
		WRITE_ONCE(gpdev->rskb, NULL);
		gpdev->rdata = NULL;
		gpdev->rdata_len = 0;
	}
	skb_queue_splice_tail_init(&gpdev->queue, &release);
	spin_unlock_irqrestore(&gpdev->queue_lock, flags);

	/* A deferred RX_DONE can sleep while waiting for FIFO space. */
	while ((skb = __skb_dequeue(&release)))
		glink_pkt_kfree_skb(gpdev, skb);
	glink_pkt_purge_pending(gpdev, NULL);
}

static int glink_pkt_rpdev_cb(struct rpmsg_device *rpdev, void *buf, int len,
			       void *priv, u32 addr)
{
	struct glink_pkt_device *gpdev = dev_get_drvdata(&rpdev->dev);
	struct sk_buff *skb;
	unsigned long flags;
	bool defer;

	if (!gpdev)
		return -ENETRESET;
	if (len < 0 || (!buf && len))
		return -EINVAL;

	defer = gpdev->rx_done;
	skb = alloc_skb(defer ? 0 : len, GFP_ATOMIC);
	if (!skb)
		return -ENOMEM;
	if (defer) {
		skb->data = buf;
		skb_reset_tail_pointer(skb);
		skb->len = len;
	} else {
		skb_put_data(skb, buf, len);
	}

	spin_lock_irqsave(&gpdev->queue_lock, flags);
	skb_queue_tail(&gpdev->queue, skb);
	spin_unlock_irqrestore(&gpdev->queue_lock, flags);
	wake_up_interruptible(&gpdev->readq);

	return defer ? RPMSG_DEFER : 0;
}

static int glink_pkt_rpdev_sigs(struct rpmsg_device *rpdev, void *priv,
			       u32 old, u32 new)
{
	struct glink_pkt_device *gpdev = dev_get_drvdata(&rpdev->dev);
	unsigned long flags;

	if (!gpdev)
		return -ENETRESET;

	GLINK_PKT_INFO("Received signal new:0x%x old:0x%x on channel:%s\n",
			new, old, gpdev->ch_name);

	spin_lock_irqsave(&gpdev->queue_lock, flags);
	gpdev->sig_change = true;
	spin_unlock_irqrestore(&gpdev->queue_lock, flags);

	/* wake up any blocking processes, waiting for new data */
	wake_up_interruptible(&gpdev->readq);

	return 0;
}

static int glink_pkt_rpdev_probe(struct rpmsg_device *rpdev)
{
	struct device_driver *drv = rpdev->dev.driver;
	struct rpmsg_driver *rpdrv = drv_to_rpdrv(drv);
	struct glink_pkt_device *gpdev = rpdrv_to_gpdev(rpdrv);

	mutex_lock(&gpdev->lock);
	gpdev->rpdev = rpdev;
	gpdev->rx_done = qcom_glink_rx_done_supported(rpdev->ept);
	dev_set_drvdata(&rpdev->dev, gpdev);
	qcom_glink_register_signals_cb(rpdev->ept, glink_pkt_rpdev_sigs);
	complete_all(&gpdev->ch_open);
	mutex_unlock(&gpdev->lock);

	wake_up_interruptible(&gpdev->readq);
	return 0;
}

static void glink_pkt_rpdev_remove(struct rpmsg_device *rpdev)
{
	struct device_driver *drv = rpdev->dev.driver;
	struct rpmsg_driver *rpdrv = drv_to_rpdrv(drv);
	struct glink_pkt_device *gpdev = rpdrv_to_gpdev(rpdrv);

	mutex_lock(&gpdev->lock);
	glink_pkt_clear_queues(gpdev);
	gpdev->rpdev = NULL;
	dev_set_drvdata(&rpdev->dev, NULL);
	reinit_completion(&gpdev->ch_open);
	mutex_unlock(&gpdev->lock);
	wake_up_interruptible(&gpdev->readq);
}

static int glink_pkt_register_locked(struct glink_pkt_device *gpdev)
{
	int ret;

	lockdep_assert_held(&gpdev->drv_lock);
	if (gpdev->drv_registered)
		return 0;
	ret = register_rpmsg_driver(&gpdev->drv);
	if (!ret)
		gpdev->drv_registered = true;
	return ret;
}

static void glink_pkt_unregister_locked(struct glink_pkt_device *gpdev)
{
	lockdep_assert_held(&gpdev->drv_lock);
	if (gpdev->drv_registered) {
		unregister_rpmsg_driver(&gpdev->drv);
		gpdev->drv_registered = false;
	}
}

static void glink_pkt_put_user(struct glink_pkt_device *gpdev)
{
	mutex_lock(&gpdev->drv_lock);
	refcount_dec(&gpdev->refcount);
	if (refcount_read(&gpdev->refcount) == 1 && !gpdev->removed) {
		mutex_lock(&gpdev->lock);
		glink_pkt_clear_queues(gpdev);
		spin_lock_irq(&gpdev->queue_lock);
		gpdev->sig_change = false;
		spin_unlock_irq(&gpdev->queue_lock);
		mutex_unlock(&gpdev->lock);

		if (gpdev->enable_ch_close)
			glink_pkt_unregister_locked(gpdev);
	}
	mutex_unlock(&gpdev->drv_lock);
	put_device(&gpdev->dev);
}

static int glink_pkt_open(struct inode *inode, struct file *file)
{
	struct glink_pkt_device *gpdev = cdev_to_gpdev(inode->i_cdev);
	unsigned long timeout;
	long ret;

	mutex_lock(&gpdev->drv_lock);
	ret = gpdev->removed ? -ENODEV : glink_pkt_register_locked(gpdev);
	if (!ret) {
		get_device(&gpdev->dev);
		refcount_inc(&gpdev->refcount);
	}
	mutex_unlock(&gpdev->drv_lock);
	if (ret)
		return ret;

	timeout = msecs_to_jiffies(READ_ONCE(gpdev->open_tout) * MSEC_PER_SEC);
	ret = wait_event_interruptible_timeout(gpdev->readq,
					       completion_done(&gpdev->ch_open) ||
					       READ_ONCE(gpdev->removed), timeout);
	if (READ_ONCE(gpdev->removed))
		ret = -ENODEV;
	if (ret <= 0) {
		glink_pkt_put_user(gpdev);
		return ret ?: -ETIMEDOUT;
	}

	file->private_data = gpdev;
	return 0;
}

static int glink_pkt_release(struct inode *inode, struct file *file)
{
	struct glink_pkt_device *gpdev = file->private_data;

	mutex_lock(&gpdev->lock);
	glink_pkt_purge_pending(gpdev, file);
	mutex_unlock(&gpdev->lock);
	glink_pkt_put_user(gpdev);
	return 0;
}

/**
 * glink_pkt_read() - read() syscall for the glink_pkt device
 * file:	Pointer to the file structure.
 * buf:		Pointer to the userspace buffer.
 * count:	Number bytes to read from the file.
 * ppos:	Pointer to the position into the file.
 *
 * This function is used to Read the data from glink pkt device when
 * userspace client do a read() system call. All input arguments are
 * validated by the virtual file system before calling this function.
 */
static ssize_t glink_pkt_read(struct file *file, char __user *buf, size_t count, loff_t *ppos)
{
	struct glink_pkt_device *gpdev = file->private_data;
	struct sk_buff *skb = NULL;
	ssize_t ret;
	size_t use;

	if (!count)
		return 0;

	for (;;) {
		if (mutex_lock_interruptible(&gpdev->lock))
			return -ERESTARTSYS;
		if (!gpdev->rpdev || !completion_done(&gpdev->ch_open)) {
			ret = -ENETRESET;
			goto unlock;
		}

		spin_lock_irq(&gpdev->queue_lock);
		if (!gpdev->rskb) {
			WRITE_ONCE(gpdev->rskb, skb_dequeue(&gpdev->queue));
			if (gpdev->rskb) {
				gpdev->rdata = gpdev->rskb->data;
				gpdev->rdata_len = gpdev->rskb->len;
			}
		}
		spin_unlock_irq(&gpdev->queue_lock);
		if (gpdev->rskb)
			break;

		mutex_unlock(&gpdev->lock);
		if (file->f_flags & O_NONBLOCK)
			return -EAGAIN;

		ret = wait_event_interruptible(gpdev->readq,
					       !skb_queue_empty_lockless(&gpdev->queue) ||
					       READ_ONCE(gpdev->rskb) ||
					       !completion_done(&gpdev->ch_open));
		if (ret)
			return ret;
	}

	use = min(count, gpdev->rdata_len);
	if (copy_to_user(buf, gpdev->rdata, use)) {
		ret = -EFAULT;
		goto unlock;
	}

	gpdev->rdata += use;
	gpdev->rdata_len -= use;
	if (!gpdev->fragmented_read || !gpdev->rdata_len) {
		skb = gpdev->rskb;
		WRITE_ONCE(gpdev->rskb, NULL);
		gpdev->rdata = NULL;
		gpdev->rdata_len = 0;
		glink_pkt_kfree_skb(gpdev, skb);
	}
	ret = use;
unlock:
	mutex_unlock(&gpdev->lock);
	return ret;
}

/**
 * glink_pkt_write() - write() syscall for the glink_pkt device
 * file:	Pointer to the file structure.
 * buf:		Pointer to the userspace buffer.
 * count:	Number bytes to read from the file.
 * ppos:	Pointer to the position into the file.
 *
 * This function is used to write the data to glink pkt device when
 * userspace client do a write() system call. All input arguments are
 * validated by the virtual file system before calling this function.
 */
static ssize_t glink_pkt_write(struct file *file,
			const char __user *buf, size_t count, loff_t *ppos)
{
	struct glink_pkt_device *gpdev = file->private_data;
	void *kbuf;
	int ret;

	gpdev = file->private_data;
	if (!gpdev || refcount_read(&gpdev->refcount) == 1) {
		GLINK_PKT_ERR("invalid device handle\n");
		return -EINVAL;
	}

	GLINK_PKT_INFO("begin to %s buffer_size %zu\n", gpdev->ch_name, count);
	if (count > INT_MAX)
		return -EMSGSIZE;
	kbuf = vmemdup_user(buf, count);
	if (IS_ERR(kbuf))
		return PTR_ERR(kbuf);

	if (mutex_lock_interruptible(&gpdev->lock)) {
		ret = -ERESTARTSYS;
		goto free_kbuf;
	}
	if (!completion_done(&gpdev->ch_open) || !gpdev->rpdev) {
		GLINK_PKT_ERR("%s channel in reset\n", gpdev->ch_name);
		ret = -ENETRESET;
		goto unlock_ch;
	}

	if (file->f_flags & O_NONBLOCK)
		ret = rpmsg_trysend(gpdev->rpdev->ept, kbuf, count);
	else
		ret = rpmsg_send(gpdev->rpdev->ept, kbuf, count);

unlock_ch:
	mutex_unlock(&gpdev->lock);

free_kbuf:
	kvfree(kbuf);
	GLINK_PKT_INFO("finish to %s ret %d\n", gpdev->ch_name, ret);
	return ret < 0 ? ret : (ssize_t)count;
}

/**
 * glink_pkt_poll() - poll() syscall for the glink_pkt device
 * file:	Pointer to the file structure.
 * wait:	pointer to Poll table.
 *
 * This function is used to poll on the glink pkt device when
 * userspace client do a poll() system call. All input arguments are
 * validated by the virtual file system before calling this function.
 */
static __poll_t glink_pkt_poll(struct file *file, poll_table *wait)
{
	struct glink_pkt_device *gpdev = file->private_data;
	__poll_t mask = 0;
	unsigned long flags;

	gpdev = file->private_data;
	if (!gpdev || refcount_read(&gpdev->refcount) == 1) {
		GLINK_PKT_ERR("invalid device handle\n");
		return POLLERR;
	}
	if (!completion_done(&gpdev->ch_open)) {
		GLINK_PKT_ERR("%s channel in reset\n", gpdev->ch_name);
		return POLLHUP | POLLPRI;
	}

	GLINK_PKT_INFO("Wait for pkt on channel:%s\n", gpdev->ch_name);
	poll_wait(file, &gpdev->readq, wait);

	mutex_lock(&gpdev->lock);

	if (!completion_done(&gpdev->ch_open) || !gpdev->rpdev) {
		GLINK_PKT_ERR("%s channel reset after wait\n", gpdev->ch_name);
		mutex_unlock(&gpdev->lock);
		return POLLHUP;
	}

	spin_lock_irqsave(&gpdev->queue_lock, flags);
	if (!skb_queue_empty(&gpdev->queue) || gpdev->rskb)
		mask |= POLLIN | POLLRDNORM;

	if (gpdev->sig_change)
		mask |= POLLPRI;
	spin_unlock_irqrestore(&gpdev->queue_lock, flags);

	mask |= rpmsg_poll(gpdev->rpdev->ept, file, wait);

	mutex_unlock(&gpdev->lock);

	GLINK_PKT_INFO("Exit channel:%s\n", gpdev->ch_name);

	return mask;
}

/**
 * glink_pkt_tiocmset() - set the signals for glink_pkt device
 * devp:	Pointer to the glink_pkt device structure.
 * cmd:		IOCTL command.
 * arg:		Arguments to the ioctl call.
 *
 * This function is used to set the signals on the glink pkt device
 * when userspace client do a ioctl() system call with TIOCMBIS,
 * TIOCMBIC and TICOMSET.
 */
static int glink_pkt_tiocmset(struct glink_pkt_device *gpdev, unsigned int cmd,
			      int __user *arg)
{
	u32 set, clear, val;
	int ret;

	ret = get_user(val, arg);
	if (ret)
		return ret;
	set = clear = 0;
	switch (cmd) {
	case TIOCMBIS:
		set = val;
		break;
	case TIOCMBIC:
		clear = val;
		break;
	case TIOCMSET:
		set = val;
		clear = ~val;
		break;
	}

	set &= TIOCM_DTR | TIOCM_RTS | TIOCM_CD | TIOCM_RI;
	clear &= TIOCM_DTR | TIOCM_RTS | TIOCM_CD | TIOCM_RI;
	GLINK_PKT_INFO("set[0x%x] clear[0x%x]\n", set, clear);

	return qcom_glink_set_signals(gpdev->rpdev->ept, set, clear);
}

static const struct vm_operations_struct glink_pkt_vm_ops = {
};

static int glink_pkt_mmap(struct file *file, struct vm_area_struct *vma)
{
	if (vma->vm_flags & (VM_WRITE | VM_EXEC))
		return -EPERM;

	vm_flags_clear(vma, VM_MAYWRITE | VM_MAYEXEC);

	/* Instruct vm_insert_page() to not mmap_read_lock(mm) */
	vm_flags_set(vma, VM_MIXEDMAP | VM_DONTCOPY | VM_DONTEXPAND | VM_DONTDUMP);

	vma->vm_ops = &glink_pkt_vm_ops;
	return 0;
}

static int glink_pkt_zerocopy_done(struct file *file,
				   struct glink_pkt_zerocopy_receive *zc)
{
	struct glink_pkt_device *gpdev = file->private_data;
	unsigned long address = zc->address;
	struct vm_area_struct *vma;
	struct sk_buff *skb;

	lockdep_assert_held(&gpdev->lock);
	if (!gpdev->rx_done || !PAGE_ALIGNED(address) || address != zc->address)
		return -EINVAL;

	skb_queue_walk(&gpdev->pending, skb) {
		struct glink_pkt_zerocopy_cb *cb = (void *)skb->cb;

		if (cb->file != file || cb->mm != current->mm || cb->address != address)
			continue;
		mmap_read_lock(current->mm);
		vma = vma_lookup(current->mm, address);
		if (!vma || vma->vm_ops != &glink_pkt_vm_ops || vma->vm_file != file ||
		    cb->length > vma->vm_end - address) {
			mmap_read_unlock(current->mm);
			return -EINVAL;
		}
		zap_special_vma_range(vma, address, cb->length);
		mmap_read_unlock(current->mm);
		__skb_unlink(skb, &gpdev->pending);
		mmdrop(cb->mm);
		glink_pkt_kfree_skb(gpdev, skb);
		return 0;
	}
	return -EINVAL;
}

static struct page *glink_pkt_vaddr_to_page(void *cpu_addr)
{
	if (is_vmalloc_addr(cpu_addr))
		return vmalloc_to_page(cpu_addr);
	return virt_to_page(cpu_addr);
}

static int glink_pkt_insert_data(struct vm_area_struct *vma, unsigned long address,
				 void *data, unsigned int len)
{
	unsigned int offset = offset_in_page(data);
	unsigned int bytes;
	struct page *page;
	int ret;

	while (len) {
		bytes = min_t(unsigned int, PAGE_SIZE - offset, len);
		if (bytes == PAGE_SIZE) {
			page = glink_pkt_vaddr_to_page(data);
			if (!page)
				return -EFAULT;
			ret = vm_insert_page(vma, address, page);
		} else {
			ret = -EINVAL;
		}

		/* Copy partial pages and allocator pages that cannot be mapped directly. */
		if (ret == -EINVAL) {
			page = alloc_page(GFP_KERNEL | __GFP_ZERO);
			if (!page)
				return -ENOMEM;
			memcpy(page_address(page) + offset, data, bytes);
			ret = vm_insert_page(vma, address, page);
			put_page(page);
		}
		if (ret)
			return ret;
		offset = 0;
		len -= bytes;
		data += bytes;
		address += PAGE_SIZE;
	}
	return 0;
}

static int glink_pkt_zerocopy_receive(struct file *file,
				      struct glink_pkt_zerocopy_receive *zc)
{
	struct glink_pkt_device *gpdev = file->private_data;
	struct glink_pkt_zerocopy_cb *cb;
	unsigned long address = zc->address;
	unsigned long length, offset, flags;
	struct vm_area_struct *vma;
	struct sk_buff *skb, *pending;
	int ret = -EINVAL;

	BUILD_BUG_ON(sizeof(*cb) > sizeof(skb->cb));
	lockdep_assert_held(&gpdev->lock);
	zc->offset = 0;
	zc->length = 0;
	if (!gpdev->rx_done || !PAGE_ALIGNED(address) || address != zc->address)
		return -EINVAL;

	mmap_read_lock(current->mm);
	vma = vma_lookup(current->mm, address);
	if (!vma || vma->vm_ops != &glink_pkt_vm_ops || vma->vm_file != file)
		goto unlock;

	spin_lock_irqsave(&gpdev->queue_lock, flags);
	skb = skb_dequeue(&gpdev->queue);
	spin_unlock_irqrestore(&gpdev->queue_lock, flags);
	if (!skb) {
		ret = -EIO;
		goto unlock;
	}

	if (!skb->len)
		goto requeue;
	offset = offset_in_page(skb->data);
	length = PAGE_ALIGN(skb->len + offset);
	if (length > vma->vm_end - address) {
		ret = -ENOSPC;
		goto requeue;
	}
	skb_queue_walk(&gpdev->pending, pending) {
		cb = (void *)pending->cb;
		if (cb->mm == current->mm && address < cb->address + cb->length &&
		    cb->address < address + length)
			goto requeue;
	}

	zap_special_vma_range(vma, address, length);
	ret = glink_pkt_insert_data(vma, address, skb->data, skb->len);
	if (ret) {
		zap_special_vma_range(vma, address, length);
		goto requeue;
	}
	zc->offset = offset;
	zc->length = skb->len;
	cb = (void *)skb->cb;
	cb->file = file;
	cb->mm = current->mm;
	mmgrab(cb->mm);
	cb->address = address;
	cb->length = length;
	__skb_queue_tail(&gpdev->pending, skb);
	goto unlock;

requeue:
	spin_lock_irqsave(&gpdev->queue_lock, flags);
	skb_queue_head(&gpdev->queue, skb);
	spin_unlock_irqrestore(&gpdev->queue_lock, flags);
unlock:
	mmap_read_unlock(current->mm);
	return ret;
}

static long glink_pkt_ioctl(struct file *file, unsigned int cmd,
			    unsigned long arg)
{
	struct glink_pkt_zerocopy_receive zc;
	struct glink_pkt_device *gpdev;
	unsigned long flags;
	int ret;

	gpdev = file->private_data;
	if (!gpdev || refcount_read(&gpdev->refcount) == 1) {
		GLINK_PKT_ERR("invalid device handle\n");
		return -EINVAL;
	}
	if (mutex_lock_interruptible(&gpdev->lock))
		return -ERESTARTSYS;

	if (!gpdev->rpdev || !completion_done(&gpdev->ch_open)) {
		GLINK_PKT_ERR("%s channel in reset\n", gpdev->ch_name);
		mutex_unlock(&gpdev->lock);
		return -ENETRESET;
	}

	switch (cmd) {
	case TIOCMGET:
		spin_lock_irqsave(&gpdev->queue_lock, flags);
		gpdev->sig_change = false;
		spin_unlock_irqrestore(&gpdev->queue_lock, flags);

		ret = qcom_glink_get_signals(gpdev->rpdev->ept);
		if (ret >= 0)
			ret = put_user(ret, (int __user *)arg);
		break;
	case TIOCMSET:
	case TIOCMBIS:
	case TIOCMBIC:
		ret = glink_pkt_tiocmset(gpdev, cmd, (int __user *)arg);
		break;
	case GLINK_PKT_IOCTL_QUEUE_RX_INTENT:
		/* Return success to not break userspace client logic */
		ret = 0;
		break;
	case GLINK_PKT_IOCTL_ZC_RECV:
		if (copy_from_user(&zc, (void __user *)arg, sizeof(zc))) {
			ret = -EFAULT;
			break;
		}
		ret = glink_pkt_zerocopy_receive(file, &zc);
		if (!ret && copy_to_user((void __user *)arg, &zc, sizeof(zc))) {
			glink_pkt_zerocopy_done(file, &zc);
			ret = -EFAULT;
		}
		break;
	case GLINK_PKT_IOCTL_ZC_DONE:
		if (copy_from_user(&zc, (void __user *)arg, sizeof(zc))) {
			ret = -EFAULT;
			break;
		}
		ret = glink_pkt_zerocopy_done(file, &zc);
		break;
	default:
		GLINK_PKT_ERR("unrecognized ioctl command 0x%x\n", cmd);
		ret = -ENOIOCTLCMD;
	}

	mutex_unlock(&gpdev->lock);

	return ret;
}

static const struct file_operations glink_pkt_fops = {
	.owner = THIS_MODULE,
	.open = glink_pkt_open,
	.release = glink_pkt_release,
	.read = glink_pkt_read,
	.write = glink_pkt_write,
	.poll = glink_pkt_poll,
	.unlocked_ioctl = glink_pkt_ioctl,
	.mmap = glink_pkt_mmap,
	.compat_ioctl = glink_pkt_ioctl,
};

static ssize_t name_show(struct device *dev, struct device_attribute *attr,
			 char *buf)
{
	struct glink_pkt_device *gpdev = dev_to_gpdev(dev);

	return scnprintf(buf, RPMSG_NAME_SIZE, "%s\n", gpdev->ch_name);
}
static DEVICE_ATTR_RO(name);

static struct attribute *glink_pkt_device_attrs[] = {
	&dev_attr_name.attr,
	&dev_attr_open_timeout.attr,
	NULL,
};
ATTRIBUTE_GROUPS(glink_pkt_device);

/**
 * parse_glinkpkt_devicetree() - parse device tree binding for a subnode
 *
 * np:		pointer to a device tree node
 * gpdev:	pointer to GLINK PACKET device
 *
 * Return:	0 on success, standard Linux error codes on error.
 */
static int glink_pkt_parse_devicetree(struct device_node *np,
				      struct glink_pkt_device *gpdev)
{
	char *key;
	int ret;

	key = "qcom,glinkpkt-edge";
	ret = of_property_read_string(np, key, &gpdev->edge);
	if (ret < 0)
		goto error;

	key = "qcom,glinkpkt-ch-name";
	ret = of_property_read_string(np, key, &gpdev->ch_name);
	if (ret < 0)
		goto error;

	key = "qcom,glinkpkt-dev-name";
	ret = of_property_read_string(np, key, &gpdev->dev_name);
	if (ret < 0)
		goto error;

	key = "qcom,glinkpkt-enable-ch-close";
	gpdev->enable_ch_close = of_property_read_bool(np, key);

	key = "qcom,glinkpkt-fragmented-read";
	gpdev->fragmented_read = of_property_read_bool(np, key);

	GLINK_PKT_INFO(
	"Parsed %s:%s /dev/%s enable channel close:%d fragmented-read:%d\n",
		      gpdev->edge, gpdev->ch_name, gpdev->dev_name,
		      gpdev->enable_ch_close, gpdev->fragmented_read);

	return 0;

error:
	GLINK_PKT_ERR("%s: missing key: %s\n", __func__, key);
	return ret;
}

static void glink_pkt_release_device(struct device *dev)
{
	of_node_put(dev->of_node);
	kfree(dev_to_gpdev(dev));
}

static int glink_pkt_init_rpmsg(struct glink_pkt_device *gpdev)
{
	struct rpmsg_driver *rpdrv = &gpdev->drv;
	struct device *dev = &gpdev->dev;
	struct rpmsg_device_id *match;
	char *drv_name;

	match = devm_kzalloc(dev, sizeof(*match) * 2, GFP_KERNEL);
	if (!match)
		return -ENOMEM;
	if (strscpy(match->name, gpdev->ch_name, RPMSG_NAME_SIZE) < 0)
		return -ENAMETOOLONG;

	drv_name = devm_kasprintf(dev, GFP_KERNEL,
				   "%s_%s", "glink_pkt", gpdev->dev_name);
	if (!drv_name)
		return -ENOMEM;

	rpdrv->probe = glink_pkt_rpdev_probe;
	rpdrv->remove = glink_pkt_rpdev_remove;
	rpdrv->callback = glink_pkt_rpdev_cb;
	rpdrv->id_table = match;
	rpdrv->drv.name = drv_name;

	return 0;
}

static void glink_pkt_disconnect(struct glink_pkt_device *gpdev)
{
	mutex_lock(&gpdev->drv_lock);
	WRITE_ONCE(gpdev->removed, true);
	wake_up_interruptible(&gpdev->readq);
	glink_pkt_unregister_locked(gpdev);
	mutex_unlock(&gpdev->drv_lock);
}

static int glink_pkt_create_device(struct device *parent, struct device_node *np,
				   struct glink_pkt_ports *ports)
{
	struct glink_pkt_device *gpdev;
	struct device *dev;
	int ret;

	gpdev = kzalloc(sizeof(*gpdev), GFP_KERNEL);
	if (!gpdev)
		return -ENOMEM;

	mutex_init(&gpdev->lock);
	mutex_init(&gpdev->drv_lock);
	refcount_set(&gpdev->refcount, 1);
	init_completion(&gpdev->ch_open);
	gpdev->open_tout = 120;
	spin_lock_init(&gpdev->queue_lock);
	skb_queue_head_init(&gpdev->queue);
	skb_queue_head_init(&gpdev->pending);
	init_waitqueue_head(&gpdev->readq);

	dev = &gpdev->dev;
	device_initialize(dev);
	dev->release = glink_pkt_release_device;
	dev->class = ports->class;
	dev->parent = parent;
	dev->of_node = of_node_get(np);
	dev->groups = glink_pkt_device_groups;
	dev->devt = ports->base + ports->active;
	dev_set_drvdata(dev, gpdev);

	ret = glink_pkt_parse_devicetree(np, gpdev);
	if (ret)
		goto put;
	ret = dev_set_name(dev, "%s", gpdev->dev_name);
	if (ret)
		goto put;
	ret = glink_pkt_init_rpmsg(gpdev);
	if (ret)
		goto put;

	mutex_lock(&gpdev->drv_lock);
	ret = glink_pkt_register_locked(gpdev);
	mutex_unlock(&gpdev->drv_lock);
	if (ret)
		goto put;

	cdev_init(&gpdev->cdev, &glink_pkt_fops);
	gpdev->cdev.owner = THIS_MODULE;
	ret = cdev_device_add(&gpdev->cdev, dev);
	if (ret) {
		glink_pkt_disconnect(gpdev);
		goto put;
	}

	ports->port[ports->active++] = gpdev;
	return 0;
put:
	put_device(dev);
	return ret;
}

static void glink_pkt_remove(struct platform_device *pdev)
{
	struct glink_pkt_ports *ports = platform_get_drvdata(pdev);

	while (ports->active) {
		struct glink_pkt_device *gpdev = ports->port[--ports->active];

		glink_pkt_disconnect(gpdev);
		cdev_device_del(&gpdev->cdev, &gpdev->dev);
		put_device(&gpdev->dev);
	}
	class_destroy(ports->class);
	unregister_chrdev_region(ports->base, ports->count);
}

static int glink_pkt_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct glink_pkt_ports *ports;
	unsigned int count;
	int ret;

	count = of_get_available_child_count(dev->of_node);
	if (!count)
		return -ENODEV;
	ports = devm_kzalloc(dev, struct_size(ports, port, count), GFP_KERNEL);
	if (!ports)
		return -ENOMEM;
	platform_set_drvdata(pdev, ports);
	ports->count = count;

	ret = alloc_chrdev_region(&ports->base, 0, count, "glinkpkt");
	if (ret)
		return ret;
	ports->class = class_create("glinkpkt");
	if (IS_ERR(ports->class)) {
		unregister_chrdev_region(ports->base, count);
		return PTR_ERR(ports->class);
	}

	for_each_available_child_of_node_scoped(dev->of_node, cn) {
		if (ports->active >= count)
			ret = -EOVERFLOW;
		else
			ret = glink_pkt_create_device(dev, cn, ports);
		if (ret) {
			glink_pkt_remove(pdev);
			return dev_err_probe(dev, ret, "failed to register %pOF\n", cn);
		}
	}
	return 0;
}

static const struct of_device_id glink_pkt_match_table[] = {
	{ .compatible = "qcom,glinkpkt" },
	{},
};

static struct platform_driver glink_pkt_driver = {
	.probe = glink_pkt_probe,
	.remove = glink_pkt_remove,
	.driver = {
		.name = MODULE_NAME,
		.of_match_table = glink_pkt_match_table,
	 },
};

/**
 * glink_pkt_init() - Initialization function for this module
 *
 * returns:	0 on success, standard Linux error code otherwise.
 */
static int __init glink_pkt_init(void)
{
	int ret;

	glink_pkt_ilctxt = ipc_log_context_create(GLINK_PKT_IPC_LOG_PAGE_CNT, "glink_pkt", 0);
	ret = platform_driver_register(&glink_pkt_driver);
	if (ret)
		ipc_log_context_destroy(glink_pkt_ilctxt);
	return ret;
}

/**
 * glink_pkt_exit() - Exit function for this module
 *
 * This function is used to cleanup the module during the exit.
 */
static void __exit glink_pkt_exit(void)
{
	platform_driver_unregister(&glink_pkt_driver);
	ipc_log_context_destroy(glink_pkt_ilctxt);
}

module_init(glink_pkt_init);
module_exit(glink_pkt_exit);

MODULE_DESCRIPTION("MSM G-Link Packet Port");
MODULE_LICENSE("GPL");
