// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2013-2021, The Linux Foundation. All rights reserved.
 * Copyright (c) 2022-2024, Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/init.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/err.h>
#include <linux/slab.h>
#include <linux/mutex.h>
#include <linux/list.h>
#include <linux/dma-mapping.h>
#include <linux/dma-buf.h>
#include <linux/pid.h>
#include <linux/sched.h>
#include <linux/overflow.h>
#include <linux/platform_device.h>
#include <linux/of_platform.h>
#include <linux/of_device.h>
#include <linux/export.h>
#include <linux/ioctl.h>
#include <linux/cdev.h>
#include <linux/fs.h>
#include <linux/device.h>
#ifndef CONFIG_SPF_CORE
#include <ipc/apr.h>
#endif
#include <dsp/msm_audio_ion.h>
#include <linux/msm_audio.h>
#include <linux/firmware/qcom/qcom_scm.h>
#include <soc/qcom/secure_buffer.h>
#include <linux/of.h>

#if IS_ENABLED(CONFIG_OPLUS_FEATURE_MM_FEEDBACK)
#include "feedback/oplus_audio_kernel_fb.h"
#endif /* CONFIG_OPLUS_FEATURE_MM_FEEDBACK */

MODULE_IMPORT_NS("DMA_BUF");

#define MSM_AUDIO_SMMU_SID_OFFSET 32
#define MINOR_NUMBER_COUNT 1

struct msm_audio_ion_private {
	struct device dev;
	struct cdev cdev;
	u64 sid_bits;
	bool smmu_enabled;
	bool non_hyp;
	bool online;
};

struct msm_audio_mapping {
	struct list_head node;
	struct msm_audio_ion_private *ion;
	struct pid *owner;
	int fd;
	unsigned int users;
	struct dma_buf *buf;
	struct dma_buf_attachment *attach;
	struct sg_table *table;
	dma_addr_t addr;
	bool assigned;
};

static DEFINE_MUTEX(audio_ion_lock);
static LIST_HEAD(audio_mappings);

static struct msm_audio_mapping *msm_audio_find(int fd)
{
	struct msm_audio_mapping *map;

	lockdep_assert_held(&audio_ion_lock);
	list_for_each_entry(map, &audio_mappings, node)
		if (map->owner == task_tgid(current) && map->fd == fd)
			return map;
	return NULL;
}

int msm_audio_get_phy_addr(int fd, dma_addr_t *paddr, size_t *pa_len)
{
	struct msm_audio_mapping *map;
	struct dma_buf *buf;

	if (!paddr || !pa_len)
		return -EINVAL;
	guard(mutex)(&audio_ion_lock);
	map = msm_audio_find(fd);
	if (!map || !map->ion->online)
		return -EINVAL;

	buf = dma_buf_get(fd);
	if (IS_ERR(buf))
		return PTR_ERR(buf);
	if (buf != map->buf) {
		dma_buf_put(buf);
		return -ESTALE;
	}
	*paddr = map->addr;
	*pa_len = map->buf->size;
	dma_buf_put(buf);
	return 0;
}
EXPORT_SYMBOL(msm_audio_get_phy_addr);

/* The audio protocol passes a single DMA address and length per buffer. */
static int msm_audio_dma_range(struct msm_audio_mapping *map)
{
	dma_addr_t start = 0, end = 0;
	struct scatterlist *sg;
	int i;

	for_each_sgtable_dma_sg(map->table, sg, i) {
		if (!i)
			start = end = sg_dma_address(sg);
		if (sg_dma_address(sg) != end || !sg_dma_len(sg) ||
		    check_add_overflow(end, sg_dma_len(sg), &end))
			return -ERANGE;
		if (end - start >= map->buf->size)
			break;
	}
	if (!map->buf->size || end - start < map->buf->size)
		return -ERANGE;
	map->addr = start | map->ion->sid_bits;
	return 0;
}

static int msm_audio_ion_import(struct msm_audio_ion_private *ion, int fd)
{
	struct dma_buf *buf = dma_buf_get(fd);
	struct msm_audio_mapping *map;
	int ret;

	if (IS_ERR(buf))
		return PTR_ERR(buf);
	map = msm_audio_find(fd);
	if (map) {
		if (map->buf != buf || map->ion != ion || map->assigned)
			ret = -EBUSY;
		else if (map->users == UINT_MAX)
			ret = -EOVERFLOW;
		else {
			map->users++;
			ret = 0;
		}
		goto put;
	}

	list_for_each_entry(map, &audio_mappings, node) {
		if (map->buf == buf && map->assigned) {
			ret = -EBUSY;
			goto put;
		}
	}

	map = kzalloc(sizeof(*map), GFP_KERNEL);
	if (!map) {
		ret = -ENOMEM;
		goto put;
	}
	map->buf = buf;
	map->ion = ion;
	map->attach = dma_buf_attach(buf, ion->dev.parent);
	if (IS_ERR(map->attach)) {
		ret = PTR_ERR(map->attach);
		goto free;
	}
	map->table = dma_buf_map_attachment_unlocked(map->attach, DMA_BIDIRECTIONAL);
	if (IS_ERR(map->table)) {
		ret = PTR_ERR(map->table);
		goto detach;
	}
	ret = msm_audio_dma_range(map);
	if (ret)
		goto unmap;

	map->owner = get_pid(task_tgid(current));
	map->fd = fd;
	map->users = 1;
	get_device(&ion->dev);
	list_add_tail(&map->node, &audio_mappings);
	return 0;

unmap:
	dma_buf_unmap_attachment_unlocked(map->attach, map->table, DMA_BIDIRECTIONAL);
detach:
	dma_buf_detach(buf, map->attach);
free:
	kfree(map);
put:
	dma_buf_put(buf);
	return ret;
}

static int msm_audio_hyp_assign(struct msm_audio_mapping *map)
{
	struct qcom_scm_vmperm dst[] = {
		{ VMID_LPASS, PERM_READ | PERM_WRITE },
		{ VMID_ADSP_HEAP, PERM_READ | PERM_WRITE },
	};
	u64 src = BIT(QCOM_SCM_VMID_HLOS);
	struct msm_audio_mapping *other;
	struct scatterlist *sg;
	int ret;

	if (map->assigned)
		return 0;
	if (map->ion->smmu_enabled || map->ion->non_hyp)
		return -EOPNOTSUPP;
	/* Only the contiguous CMA node supplies an untagged physical range. */
	sg = map->table->sgl;
	if (map->table->orig_nents != 1 || !sg_page(sg) || sg_phys(sg) != map->addr ||
	    sg->length < map->buf->size || !PAGE_ALIGNED(map->addr) ||
	    !PAGE_ALIGNED(map->buf->size))
		return -EINVAL;
	list_for_each_entry(other, &audio_mappings, node)
		if (other != map && other->buf == map->buf)
			return -EBUSY;

	ret = qcom_scm_assign_mem(map->addr, map->buf->size, &src, dst, ARRAY_SIZE(dst));
	if (ret)
		return ret;
	__module_get(THIS_MODULE);
	map->assigned = true;
	return 0;
}

static int msm_audio_hyp_unassign(struct msm_audio_mapping *map)
{
	struct qcom_scm_vmperm dst[] = {
		{ QCOM_SCM_VMID_HLOS, PERM_READ | PERM_WRITE | PERM_EXEC },
	};
	u64 src = BIT(VMID_LPASS) | BIT(VMID_ADSP_HEAP);
	int ret;

	if (!map->assigned)
		return 0;
	ret = qcom_scm_assign_mem(map->addr, map->buf->size, &src, dst, ARRAY_SIZE(dst));
	if (ret)
		return ret;
	map->assigned = false;
	module_put(THIS_MODULE);
	return 0;
}

static int msm_audio_ion_free(struct msm_audio_mapping *map)
{
	int ret = msm_audio_hyp_unassign(map);

	if (ret)
		return ret;
	list_del(&map->node);
	dma_buf_unmap_attachment_unlocked(map->attach, map->table, DMA_BIDIRECTIONAL);
	dma_buf_detach(map->buf, map->attach);
	dma_buf_put(map->buf);
	put_pid(map->owner);
	put_device(&map->ion->dev);
	kfree(map);
	return 0;
}

static void msm_audio_ion_drain(struct msm_audio_ion_private *ion)
{
	struct msm_audio_mapping *map, *next;

	list_for_each_entry_safe(map, next, &audio_mappings, node) {
		if (ion && map->ion != ion)
			continue;
		if (msm_audio_ion_free(map))
			pr_err_ratelimited("Audio buffer still assigned, keeping mapping for retry\n");
	}
}

void msm_audio_ion_crash_handler(void)
{
	guard(mutex)(&audio_ion_lock);
	msm_audio_ion_drain(NULL);
}
EXPORT_SYMBOL(msm_audio_ion_crash_handler);

static int msm_audio_ion_open(struct inode *inode, struct file *file)
{
	struct msm_audio_ion_private *ion = container_of(inode->i_cdev,
							 struct msm_audio_ion_private, cdev);

	guard(mutex)(&audio_ion_lock);
	if (!ion->online)
		return -ENODEV;
	file->private_data = ion;
	return 0;
}

static long msm_audio_ion_ioctl(struct file *file, unsigned int ioctl_num,
				unsigned long __user ioctl_param)
{
	struct msm_audio_ion_private *ion = file->private_data;
	struct msm_audio_mapping *map;
	int fd = ioctl_param;

	guard(mutex)(&audio_ion_lock);
	if (!ion->online)
		return -ENODEV;
	if (ioctl_param > INT_MAX)
		return -EBADF;
	if (ioctl_num == IOCTL_MAP_PHYS_ADDR) {
		int ret = msm_audio_ion_import(ion, fd);

#if IS_ENABLED(CONFIG_OPLUS_FEATURE_MM_FEEDBACK)
		if (ret)
			ratelimited_fb("payload@@%s: Memory map failed %d", __func__, ret);
#endif
		return ret;
	}

	map = msm_audio_find(fd);
	if (!map || map->ion != ion)
		return -EINVAL;
	switch (ioctl_num) {
	case IOCTL_UNMAP_PHYS_ADDR:
		if (map->users > 1) {
			map->users--;
			return 0;
		}
		return msm_audio_ion_free(map);
	case IOCTL_MAP_HYP_ASSIGN:
		return msm_audio_hyp_assign(map);
	case IOCTL_UNMAP_HYP_ASSIGN:
		return msm_audio_hyp_unassign(map);
	default:
		return -EINVAL;
	}
}

static const struct of_device_id msm_audio_ion_dt_match[] = {
	{ .compatible = "qcom,msm-audio-ion" },
	{ .compatible = "qcom,msm-audio-ion-cma"},
	{ }
};
MODULE_DEVICE_TABLE(of, msm_audio_ion_dt_match);

static const struct file_operations msm_audio_ion_fops = {
	.owner = THIS_MODULE,
	.open = msm_audio_ion_open,
	.unlocked_ioctl = msm_audio_ion_ioctl,
};

static void msm_audio_ion_release(struct device *dev)
{
	struct msm_audio_ion_private *ion = container_of(dev, struct msm_audio_ion_private, dev);

	put_device(dev->parent);
	kfree(ion);
}

static int msm_audio_ion_reg_chrdev(struct msm_audio_ion_private *ion)
{
	const char *name = ion->smmu_enabled ? "msm_audio_ion" : "msm_audio_ion_cma";
	struct device *dev = &ion->dev;
	int ret;

	ret = dev_set_name(dev, "%s", name);
	if (ret)
		return ret;
	ret = alloc_chrdev_region(&dev->devt, 0, MINOR_NUMBER_COUNT, name);
	if (ret)
		return ret;
	dev->class = class_create(name);
	if (IS_ERR(dev->class)) {
		ret = PTR_ERR(dev->class);
		dev->class = NULL;
		goto unregister;
	}

	cdev_init(&ion->cdev, &msm_audio_ion_fops);
	ion->cdev.owner = THIS_MODULE;
	ret = cdev_device_add(&ion->cdev, dev);
	if (!ret) {
		ion->online = true;
		return 0;
	}
	class_destroy(dev->class);
unregister:
	unregister_chrdev_region(dev->devt, MINOR_NUMBER_COUNT);
	return ret;
}

static void msm_audio_ion_unreg_chrdev(struct msm_audio_ion_private *ion)
{
	struct device *dev = &ion->dev;

	ion->online = false;
	cdev_device_del(&ion->cdev, dev);
	class_destroy(dev->class);
	unregister_chrdev_region(dev->devt, MINOR_NUMBER_COUNT);
}

static int msm_audio_ion_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct msm_audio_ion_private *ion;
	struct of_phandle_args spec;
	bool smmu;
	u64 mask = U64_MAX, sid = 0;
	u32 version;
	int ret;

	if (!dev->of_node)
		return -ENODEV;
#ifndef CONFIG_SPF_CORE
	if (apr_get_q6_state() == APR_SUBSYS_DOWN)
		return -EPROBE_DEFER;
#endif
	smmu = of_property_read_bool(dev->of_node, "qcom,smmu-enabled");
	if (smmu) {
		ret = of_property_read_u32(dev->of_node, "qcom,smmu-version", &version);
		if (ret)
			return ret;
		of_property_read_u64(dev->of_node, "qcom,smmu-sid-mask", &mask);
		ret = of_parse_phandle_with_args(dev->of_node, "iommus", "#iommu-cells", 0, &spec);
		if (ret)
			return dev_err_probe(dev, ret, "cannot get audio SID\n");
		of_node_put(spec.np);
		if (!spec.args_count)
			return -EINVAL;
		sid = spec.args[0] & mask;
	}

	ion = kzalloc(sizeof(*ion), GFP_KERNEL);
	if (!ion)
		return -ENOMEM;

	ion->smmu_enabled = smmu;
	ion->sid_bits = sid << MSM_AUDIO_SMMU_SID_OFFSET;
	ion->non_hyp = of_property_read_bool(dev->of_node, "qcom,non-hyp-assign");
	device_initialize(&ion->dev);
	ion->dev.parent = get_device(dev);
	ion->dev.release = msm_audio_ion_release;

	guard(mutex)(&audio_ion_lock);
	ret = msm_audio_ion_reg_chrdev(ion);
	if (ret) {
		put_device(&ion->dev);
		return ret;
	}
	platform_set_drvdata(pdev, ion);
	return 0;
}

static void msm_audio_ion_remove(struct platform_device *pdev)
{
	struct msm_audio_ion_private *ion = platform_get_drvdata(pdev);

	guard(mutex)(&audio_ion_lock);
	msm_audio_ion_unreg_chrdev(ion);
	msm_audio_ion_drain(ion);
	platform_set_drvdata(pdev, NULL);
	put_device(&ion->dev);
}

static struct platform_driver msm_audio_ion_driver = {
	.driver = {
		.name = "msm-audio-ion",
		.owner = THIS_MODULE,
		.of_match_table = msm_audio_ion_dt_match,
		.suppress_bind_attrs = true,
	},
	.probe = msm_audio_ion_probe,
	.remove = msm_audio_ion_remove,
};

module_platform_driver(msm_audio_ion_driver);

MODULE_DESCRIPTION("MSM Audio ION module");
MODULE_LICENSE("GPL v2");
