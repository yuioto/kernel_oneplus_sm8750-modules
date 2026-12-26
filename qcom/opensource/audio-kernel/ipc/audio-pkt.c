/* Copyright (c) 2019-2021, The Linux Foundation. All rights reserved.
 * Copyright (c) Qualcomm Technologies, Inc. and/or its subsidiaries.
 *
 * This program is free software; you can redistribute it and/or modify
 * it under the terms of the GNU General Public License version 2 and
 * only version 2 as published by the Free Software Foundation.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 */

#include <linux/platform_device.h>
#include <linux/of_platform.h>
#include <linux/device.h>
#include <linux/module.h>
#include <linux/skbuff.h>
#include <linux/cdev.h>
#include <linux/slab.h>
#include <linux/poll.h>
#include <linux/of.h>
#include <linux/fs.h>
#include <linux/uaccess.h>
#include <ipc/gpr-lite.h>
#include <dsp/spf-core.h>
#include <dsp/msm_audio_ion.h>

#if IS_ENABLED(CONFIG_OPLUS_FEATURE_MM_FEEDBACK)
#include "feedback/oplus_audio_kernel_fb.h"
#ifdef dev_err
#undef dev_err
#define dev_err dev_err_fb_fatal_delay
#endif
#endif /*CONFIG_OPLUS_FEATURE_MM_FEEDBACK*/

static int audio_pkt_debug_mask;
module_param_named(debug_mask, audio_pkt_debug_mask, int, 0664);

#define APM_CMD_SHARED_MEM_MAP_REGIONS		0x0100100C
#define APM_MEMORY_MAP_BIT_MASK_IS_OFFSET_MODE	0x00000004UL
#define AUDIO_PKT_BUF_SIZE SZ_4K
#define AUDIO_PKT_BACKUP_BUFFERS_NUM 10

#define MODULE_NAME "audio-pkt"
#define MINOR_NUMBER_COUNT 1
#define AUDPKT_DRIVER_NAME "aud_pasthru_adsp"
#define MAX_PACKET_SIZE 4096

enum audio_pkt_state {
	AUDIO_PKT_INIT,
	AUDIO_PKT_PROBED,
	AUDIO_PKT_REMOVED,
	AUDIO_PKT_DEINIT,
};

struct audio_pkt_priv {
	struct device dev;
	struct cdev cdev;
	struct mutex lock;
	struct gpr_device *adev;
	struct sk_buff_head queue;
	struct sk_buff_head reserve;
	struct work_struct refill;
	wait_queue_head_t readq;
	enum audio_pkt_state status;
	unsigned int generation;
	unsigned int users;
};

static DEFINE_MUTEX(audio_pkt_platform_lock);
static struct audio_pkt_priv *ap_priv;

struct audio_pkt_apm_cmd_shared_mem_map_regions_t {
	uint16_t mem_pool_id;
	uint16_t num_regions;
	uint32_t property_flag;

};

struct audio_pkt_apm_shared_map_region_payload_t {
	uint32_t shm_addr_lsw;
	uint32_t shm_addr_msw;
	uint32_t mem_size_bytes;
};

static int audio_pkt_open(struct inode *inode, struct file *file)
{
	struct audio_pkt_priv *priv = container_of(inode->i_cdev, struct audio_pkt_priv, cdev);

	guard(mutex)(&audio_pkt_platform_lock);
	if (priv != ap_priv)
		return -ENODEV;

	WRITE_ONCE(priv->users, priv->users + 1);
	file->private_data = priv;
	return 0;
}

static void audio_pkt_last_close(struct audio_pkt_priv *priv)
{
	spf_core_apm_close_all();
	msm_audio_ion_crash_handler();
	skb_queue_purge(&priv->queue);
}

static int audio_pkt_release(struct inode *inode, struct file *file)
{
	struct audio_pkt_priv *priv = file->private_data;

	guard(mutex)(&audio_pkt_platform_lock);
	file->private_data = NULL;
	scoped_guard(spinlock_irqsave, &priv->queue.lock) {
		WRITE_ONCE(priv->users, priv->users - 1);
		if (!priv->users)
			WRITE_ONCE(priv->generation, priv->generation + 1);
	}

	if (!priv->users && priv == ap_priv)
		audio_pkt_last_close(priv);
	return 0;
}

static bool audio_pkt_reset(struct audio_pkt_priv *priv, unsigned int generation)
{
	return READ_ONCE(priv->status) != AUDIO_PKT_PROBED ||
	       READ_ONCE(priv->generation) != generation;
}

static ssize_t audio_pkt_read(struct file *file, char __user *buf,
			      size_t count, loff_t *ppos)
{
	struct audio_pkt_priv *priv = file->private_data;
	unsigned int generation = READ_ONCE(priv->generation);
	struct sk_buff *skb;
	ssize_t ret;

	if (!count)
		return 0;

	for (;;) {
		scoped_guard(spinlock_irqsave, &priv->queue.lock) {
			if (audio_pkt_reset(priv, generation))
				return -ENETRESET;
			skb = __skb_dequeue(&priv->queue);
		}
		if (skb)
			break;
		if (file->f_flags & O_NONBLOCK)
			return -EAGAIN;

		ret = wait_event_interruptible(priv->readq,
					       audio_pkt_reset(priv, generation) ||
					       !skb_queue_empty_lockless(&priv->queue));
		if (ret)
			return ret;
	}

	ret = min_t(size_t, count, skb->len);
	if (copy_to_user(buf, skb->data, ret))
		ret = -EFAULT;
	consume_skb(skb);
	return ret;
}

static int audio_pkt_map_regions(void *payload, size_t len)
{
	struct audio_pkt_apm_cmd_shared_mem_map_regions_t *map = payload;
	struct audio_pkt_apm_shared_map_region_payload_t *regions = (void *)(map + 1);
	int i;

	if (len < sizeof(*map) || !map->num_regions ||
	    map->num_regions > (len - sizeof(*map)) / sizeof(*regions))
		return -EINVAL;
	if (!(map->property_flag & APM_MEMORY_MAP_BIT_MASK_IS_OFFSET_MODE))
		return 0;

	for (i = 0; i < map->num_regions; i++) {
		dma_addr_t addr;
		size_t size;
		int ret;

		ret = msm_audio_get_phy_addr(regions[i].shm_addr_lsw, &addr, &size);
		if (ret)
			return ret;
		if (regions[i].mem_size_bytes > size)
			return -EINVAL;
		regions[i].shm_addr_lsw = lower_32_bits(addr);
		regions[i].shm_addr_msw = upper_32_bits(addr);
	}
	return 0;
}

static ssize_t audio_pkt_write(struct file *file, const char __user *buf,
			       size_t count, loff_t *ppos)
{
	struct audio_pkt_priv *priv = file->private_data;
	unsigned int generation = READ_ONCE(priv->generation);
	struct gpr_pkt *pkt;
	u32 len, header;
	int ret;

	if (count < GPR_HDR_SIZE || count > MAX_PACKET_SIZE)
		return -EINVAL;
	if (audio_pkt_reset(priv, generation))
		return -ENETRESET;

	pkt = memdup_user(buf, count);
	if (IS_ERR(pkt))
		return PTR_ERR(pkt);

	len = GPR_PKT_GET_PACKET_BYTE_SIZE(pkt->hdr.header);
	header = GPR_PKT_GET_HEADER_BYTE_SIZE(pkt->hdr.header);
	if (header < GPR_HDR_SIZE || header > len || len > count) {
		ret = -EINVAL;
		goto out;
	}

	if (pkt->hdr.opcode == APM_CMD_SHARED_MEM_MAP_REGIONS) {
		ret = audio_pkt_map_regions((void *)pkt + header, len - header);
		if (ret)
			goto out;
	}

	ret = mutex_lock_interruptible(&priv->lock);
	if (ret)
		goto out;
	if (audio_pkt_reset(priv, generation))
		ret = -ENETRESET;
	else
		ret = gpr_send_pkt(priv->adev, pkt);
	mutex_unlock(&priv->lock);
	if (ret == -ECONNRESET)
		ret = -ENETRESET;
out:
	kfree(pkt);
	return ret < 0 ? ret : (ssize_t)count;
}

static __poll_t audio_pkt_poll(struct file *file, poll_table *wait)
{
	struct audio_pkt_priv *priv = file->private_data;

	poll_wait(file, &priv->readq, wait);
	switch (READ_ONCE(priv->status)) {
	case AUDIO_PKT_DEINIT:
		return EPOLLERR | EPOLLHUP;
	case AUDIO_PKT_REMOVED:
		return EPOLLERR;
	case AUDIO_PKT_PROBED:
		if (!skb_queue_empty_lockless(&priv->queue))
			return EPOLLIN | EPOLLRDNORM;
		break;
	default:
		break;
	}
	return 0;
}

static const struct file_operations audio_pkt_fops = {
	.owner = THIS_MODULE,
	.open = audio_pkt_open,
	.release = audio_pkt_release,
	.read = audio_pkt_read,
	.write = audio_pkt_write,
	.poll = audio_pkt_poll,
};

static void audio_pkt_alloc_backup(struct work_struct *work)
{
	struct audio_pkt_priv *priv = container_of(work, struct audio_pkt_priv, refill);
	unsigned int i;

	for (i = skb_queue_len(&priv->reserve); i < AUDIO_PKT_BACKUP_BUFFERS_NUM; i++) {
		struct sk_buff *skb = alloc_skb(AUDIO_PKT_BUF_SIZE, GFP_KERNEL);

		if (!skb)
			break;
		skb_queue_tail(&priv->reserve, skb);
	}
}

static int audio_pkt_srvc_callback(struct gpr_device *adev, void *data)
{
	struct audio_pkt_priv *priv = dev_get_drvdata(&adev->dev);
	struct gpr_hdr *hdr = data;
	struct sk_buff *skb;
	unsigned int generation;
	u32 len;

	if (!priv || !hdr)
		return -EINVAL;

	generation = READ_ONCE(priv->generation);
	if (!READ_ONCE(priv->users) || audio_pkt_reset(priv, generation))
		return 0;

	len = GPR_PKT_GET_PACKET_BYTE_SIZE(hdr->header);
	skb = alloc_skb(len, GFP_ATOMIC);
	if (!skb && len <= AUDIO_PKT_BUF_SIZE) {
		skb = skb_dequeue(&priv->reserve);
		queue_work(system_unbound_wq, &priv->refill);
	}
	if (!skb)
		return -ENOMEM;

	skb_put_data(skb, data, len);
	scoped_guard(spinlock_irqsave, &priv->queue.lock) {
		if (!READ_ONCE(priv->users) || audio_pkt_reset(priv, generation)) {
			kfree_skb(skb);
			return 0;
		}
		__skb_queue_tail(&priv->queue, skb);
	}
	wake_up_interruptible(&priv->readq);
	return 0;
}

static int audio_pkt_probe(struct gpr_device *adev)
{
	struct audio_pkt_priv *priv = READ_ONCE(ap_priv);

	if (!priv)
		return -EPROBE_DEFER;

	guard(mutex)(&priv->lock);
	if (priv->adev)
		return -EBUSY;

	priv->adev = adev;
	dev_set_drvdata(&adev->dev, priv);
	WRITE_ONCE(priv->status, AUDIO_PKT_PROBED);
	queue_work(system_unbound_wq, &priv->refill);
	wake_up_interruptible(&priv->readq);
	if (READ_ONCE(audio_pkt_debug_mask) & BIT(0))
		dev_info(&adev->dev, "Audio packet port ready\n");
	return 0;
}

static void audio_pkt_disconnect(struct audio_pkt_priv *priv, enum audio_pkt_state status)
{
	guard(mutex)(&priv->lock);
	priv->adev = NULL;
	scoped_guard(spinlock_irqsave, &priv->queue.lock) {
		WRITE_ONCE(priv->status, status);
		WRITE_ONCE(priv->generation, priv->generation + 1);
	}
	wake_up_interruptible(&priv->readq);
	cancel_work_sync(&priv->refill);
	skb_queue_purge(&priv->queue);
	skb_queue_purge(&priv->reserve);
}

static int audio_pkt_remove(struct gpr_device *adev)
{
	struct audio_pkt_priv *priv = dev_get_drvdata(&adev->dev);

	audio_pkt_disconnect(priv, AUDIO_PKT_REMOVED);
	dev_set_drvdata(&adev->dev, NULL);
	return 0;
}

static const struct of_device_id audio_pkt_match_table[] = {
	{ .compatible = "qcom,audio-pkt" },
	{}
};
MODULE_DEVICE_TABLE(of, audio_pkt_match_table);

static struct gpr_driver audio_pkt_driver = {
	.probe = audio_pkt_probe,
	.remove = audio_pkt_remove,
	.callback = audio_pkt_srvc_callback,
	.driver = {
		.name = MODULE_NAME,
		.of_match_table = of_match_ptr(audio_pkt_match_table),
	 },
};

static void audio_pkt_dev_release(struct device *dev)
{
	struct audio_pkt_priv *priv = container_of(dev, struct audio_pkt_priv, dev);

	kfree(priv);
}

static int audio_pkt_platform_driver_probe(struct platform_device *pdev)
{
	struct audio_pkt_priv *priv;
	struct device *dev;
	int ret;

	guard(mutex)(&audio_pkt_platform_lock);
	if (ap_priv)
		return -EBUSY;

	priv = kzalloc_obj(*priv);
	if (!priv)
		return -ENOMEM;

	mutex_init(&priv->lock);
	skb_queue_head_init(&priv->queue);
	skb_queue_head_init(&priv->reserve);
	init_waitqueue_head(&priv->readq);
	INIT_WORK(&priv->refill, audio_pkt_alloc_backup);

	dev = &priv->dev;
	device_initialize(dev);
	dev->parent = &pdev->dev;
	dev->release = audio_pkt_dev_release;
	ret = dev_set_name(dev, AUDPKT_DRIVER_NAME);
	if (ret)
		goto put;

	ret = alloc_chrdev_region(&dev->devt, 0, MINOR_NUMBER_COUNT, AUDPKT_DRIVER_NAME);
	if (ret)
		goto put;

	dev->class = class_create(AUDPKT_DRIVER_NAME);
	if (IS_ERR(dev->class)) {
		ret = PTR_ERR(dev->class);
		dev->class = NULL;
		goto unregister;
	}

	WRITE_ONCE(ap_priv, priv);
	ret = gpr_driver_register(&audio_pkt_driver);
	if (ret)
		goto destroy;

	cdev_init(&priv->cdev, &audio_pkt_fops);
	priv->cdev.owner = THIS_MODULE;
	ret = cdev_device_add(&priv->cdev, dev);
	if (ret) {
		gpr_driver_unregister(&audio_pkt_driver);
		goto destroy;
	}

	platform_set_drvdata(pdev, priv);
	return 0;

destroy:
	WRITE_ONCE(ap_priv, NULL);
	class_destroy(dev->class);
unregister:
	unregister_chrdev_region(dev->devt, MINOR_NUMBER_COUNT);
put:
	put_device(dev);
	return ret;
}

static void audio_pkt_platform_driver_remove(struct platform_device *pdev)
{
	struct audio_pkt_priv *priv = platform_get_drvdata(pdev);
	struct device *dev = &priv->dev;

	guard(mutex)(&audio_pkt_platform_lock);
	cdev_device_del(&priv->cdev, dev);
	gpr_driver_unregister(&audio_pkt_driver);
	audio_pkt_disconnect(priv, AUDIO_PKT_DEINIT);
	if (priv->users)
		audio_pkt_last_close(priv);

	WRITE_ONCE(ap_priv, NULL);
	class_destroy(dev->class);
	unregister_chrdev_region(dev->devt, MINOR_NUMBER_COUNT);
	put_device(dev);
}

static const struct of_device_id audio_pkt_platform_match_table[] = {
	{ .compatible = "qcom,audio-pkt-core-platform"},
	{}
};
MODULE_DEVICE_TABLE(of, audio_pkt_platform_match_table);


static struct platform_driver audio_pkt_core_platform_driver = {
	.probe          = audio_pkt_platform_driver_probe,
	.remove         = audio_pkt_platform_driver_remove,
	.driver         = {
		.name = MODULE_NAME,
		.of_match_table = of_match_ptr(audio_pkt_platform_match_table),
	},
};


static int __init audio_pkt_init(void)
{
	return platform_driver_register(&audio_pkt_core_platform_driver);
}

static void __exit audio_pkt_exit(void)
{
	platform_driver_unregister(&audio_pkt_core_platform_driver);
}
module_init(audio_pkt_init);
module_exit(audio_pkt_exit);

MODULE_DESCRIPTION("MSM Audio Packet Driver");
MODULE_LICENSE("GPL v2");
