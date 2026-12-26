// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2020, The Linux Foundation. All rights reserved.
 * Copyright (c) 2022-2024 Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/kernel.h>
#include <linux/mailbox_client.h>
#include <linux/module.h>
#include <linux/of_platform.h>
#include <linux/of_address.h>
#include <linux/of_device.h>
#include <linux/io.h>
#include <linux/ipc_logging.h>
#include <linux/platform_device.h>
#include <linux/slab.h>
#include <linux/scmi_protocol.h>
#include <linux/qcom_scmi_vendor.h>
#include <linux/debugfs.h>
#include <linux/mutex.h>
#include <linux/workqueue.h>

#define MAX_PRINT_SIZE		1024
#define MAX_BUF_NUM		4
#define MAX_RESIDUAL_SIZE	MAX_PRINT_SIZE
#define CREATE_TRACE_POINTS
#include "trace_cpucp.h"
#if IS_ENABLED(CONFIG_QTI_SCMI_VENDOR_PROTOCOL)
#define CPUCP_CTRL_ALGO_STR (0x435055435043544c) /* CPUCPCTL ASCII */
#define LOG_NAME_MAX_LENGTH 32

enum cpucp_ctrl_param_ids {
	LOGBUF_IDX = 1,
	DDR_LOGBUF_FLUSH = 3,
	MODULE_LOG_LEVEL = 5,
};

struct __packed scmi_module_log_level_t {
	uint32_t module_id;
	uint32_t log_level;
};

struct __packed scmi_module_log_data_t {
	uint32_t module_id;
	char module_name[LOG_NAME_MAX_LENGTH];
	uint32_t remaining_modules;
};
#endif

enum cpucp_log_type {
	CPUCP,
	PDP0,
	PDP1,
	NUM_CPUCP_LOG_TYPES
};

static const char * const cpucp_log_names[NUM_CPUCP_LOG_TYPES] = {
	[CPUCP]		= "cpucp",
	[PDP0]		= "pdp0",
	[PDP1]		= "pdp1",
};

struct remote_mem {
	void __iomem *start;
	u32 size;
	u32 phys_addr;
};

struct cpucp_buf {
	struct list_head node;
	char *buf;
	u32 size;
	u32 cpy_idx;
};

struct cpucp_log_info {
	struct remote_mem *rmem;
	struct mbox_client cl;
	struct mbox_chan *ch;
	struct mbox_chan *tx_ch;
	struct work_struct work;
	struct dentry *dir;
	struct mutex tx_lock;
#if IS_ENABLED(CONFIG_QTI_SCMI_VENDOR_PROTOCOL)
	struct scmi_device *sdev;
	struct scmi_protocol_handle *ph;
	const struct qcom_scmi_vendor_ops *ops;
#endif
	struct device *dev;
	enum cpucp_log_type type;
	u32 enabled;
	unsigned int num_bufs;
	char *rem_buf;
	char *glb_buf;
	int  rem_len;
	struct list_head free_buffers_list;
	struct list_head full_buffers_list;
	spinlock_t free_list_lock;
	spinlock_t full_list_lock;
};

static struct dentry *pdp_log_dir;

#if IS_ENABLED(CONFIG_QTI_SCMI_VENDOR_PROTOCOL)
static int flush_cpucp_log(void *data, u64 val)
{
	struct cpucp_log_info *info = data;
	int ret;

	ret = info->ops->set_param(info->ph, &val, CPUCP_CTRL_ALGO_STR,
			DDR_LOGBUF_FLUSH, sizeof(val));
	if (ret < 0) {
		pr_err("failed to flush cpucp log, ret = %d\n", ret);
		return ret;
	}
	return 0;
}

static int set_log_level(void *data, u64 val)
{
	struct cpucp_log_info *info = data;
	int ret;

	ret = info->ops->set_param(info->ph, &val, CPUCP_CTRL_ALGO_STR,
			LOGBUF_IDX, sizeof(val));
	if (ret < 0) {
		pr_err("failed to set log level, ret = %d\n", ret);
		return ret;
	}
	return 0;
}

static int get_log_level(void *data, u64 *val)
{
	struct cpucp_log_info *info = data;
	u64 log_level = 1;
	int ret;

	ret = info->ops->get_param(info->ph, &log_level, CPUCP_CTRL_ALGO_STR,
			LOGBUF_IDX, 0, sizeof(log_level));
	if (ret < 0) {
		pr_err("failed to get log level, ret = %d\n", ret);
		return ret;
	}
	*val = log_level;
	return 0;
}

static ssize_t get_module_ids(struct file *file, char __user *user_buf,
			     size_t count, loff_t *ppos)
{
	struct cpucp_log_info *info = file->private_data;
	int ret;
	struct scmi_module_log_data_t  rx_value;
	ssize_t r = 0, bytes = 0;
	char *kern_buf;
	u32 module_id = 0;

	module_id = 0;
	kern_buf = kzalloc(2048, GFP_KERNEL);
	if (!kern_buf)
		return -ENOMEM;
	bytes = scnprintf(kern_buf, 30, "Module ID Module Name\n");

	do {
		rx_value.module_id = module_id;
		ret = info->ops->get_param(info->ph, &rx_value, CPUCP_CTRL_ALGO_STR,
				MODULE_LOG_LEVEL, sizeof(module_id),
				sizeof(struct scmi_module_log_data_t));
		if (!ret) {
			bytes += scnprintf(kern_buf + bytes, 2048 - bytes, "%9d %s\n",
					 rx_value.module_id,
					 rx_value.module_name);
			module_id++;
		} else
			pr_err("Failed to get supported module list %d\n", ret);

	} while ((rx_value.remaining_modules != 0) && (!ret));

	r = simple_read_from_buffer(user_buf, count, ppos, kern_buf, bytes);
	kfree(kern_buf);
	return r;
}

static ssize_t set_module_log_level(struct file *file,
	const char __user *user_buf, size_t count, loff_t *ppos)
{
	struct cpucp_log_info *info = file->private_data;
	struct scmi_module_log_level_t log_cfg;
	void *kern_buf;
	int ret;

	/* Copy the user space buf */
	kern_buf = memdup_user(user_buf, count);
	if (IS_ERR(kern_buf))
		return PTR_ERR(kern_buf);
	ret = sscanf(kern_buf, "%u %u", &log_cfg.module_id, &log_cfg.log_level);
	if (ret < 0)
		return ret;
	ret = info->ops->set_param(info->ph, &log_cfg, CPUCP_CTRL_ALGO_STR,
			MODULE_LOG_LEVEL, sizeof(log_cfg));
	if (ret < 0) {
		pr_err("failed to set module log level, ret = %d\n", ret);
		kfree(kern_buf);
		return ret;
	}
	kfree(kern_buf);
	return count;
}

DEFINE_DEBUGFS_ATTRIBUTE(log_level_ops, get_log_level, set_log_level, "%llu\n");
DEFINE_DEBUGFS_ATTRIBUTE(flush_log_ops, NULL, flush_cpucp_log, "%llu\n");

static const struct file_operations avbl_module_ops = {
	.read = get_module_ids,
	.open = simple_open,
	.llseek = default_llseek,
};

static const struct file_operations set_module_log_level_fops = {
	.open = simple_open,
	.write = set_module_log_level,
};
#endif

static int set_log_enabled(void *data, u64 val)
{
	struct cpucp_log_info *info = data;
	int ret;
	u32 enable = val ? 1 : 0;

	guard(mutex)(&info->tx_lock);
	ret = mbox_send_message(info->tx_ch, &enable);
	if (ret < 0) {
		pr_err("failed to set log enabled, ret = %d\n", ret);
		return ret;
	}
	mbox_client_txdone(info->tx_ch, 0);
	WRITE_ONCE(info->enabled, enable);
	return 0;
}

static int get_log_enabled(void *data, u64 *val)
{
	struct cpucp_log_info *info = data;

	*val = READ_ONCE(info->enabled);
	return 0;
}
DEFINE_DEBUGFS_ATTRIBUTE(log_enabled_ops, get_log_enabled, set_log_enabled, "%llu\n");

static inline bool get_last_newline(char *buf, int size, int *cnt)
{
	int i;

	for (i = (size - 1); i >= 0 ; i--) {
		if (buf[i] == '\n') {
			buf[i] = '\0';
			*cnt = i + 1;
			return true;
		}
	}

	*cnt = size;
	return false;
}

#if IS_ENABLED(CONFIG_QTI_SCMI_VENDOR_PROTOCOL)
static void scmi_cpucp_log_create_fs_entries(struct cpucp_log_info *info)
{
	struct dentry *dir = debugfs_create_dir("cpucp_log", NULL);

	info->dir = dir;
	debugfs_create_file("log_level", 0644, dir, info, &log_level_ops);
	debugfs_create_file("flush_log", 0200, dir, info, &flush_log_ops);
	debugfs_create_file("module_log_level", 0200, dir, info, &set_module_log_level_fops);
	debugfs_create_file("available_modules", 0400, dir, info, &avbl_module_ops);
}
#endif

static void pdp_log_create_fs_entries(struct cpucp_log_info *info)
{
	info->dir = debugfs_create_dir(cpucp_log_names[info->type], pdp_log_dir);
	debugfs_create_file("log_enabled", 0644, info->dir, info, &log_enabled_ops);
}

static inline void print_to_trace(enum cpucp_log_type type, char *str)
{
	switch (type) {
	case CPUCP:
		trace_cpucp_log(str);
		break;
	case PDP0:
		trace_pdp0_log(str);
		break;
	case PDP1:
		trace_pdp1_log(str);
		break;
	default:
		break;
	}
}

static void cpucp_log_work(struct work_struct *work)
{
	struct cpucp_log_info *info = container_of(work,
						struct cpucp_log_info,
						work);
	char *src;
	int buf_start = 0;
	int cnt = 0, print_size = 0, buf_size = 0;
	bool ret;
	char tmp_buf[MAX_PRINT_SIZE + 1];
	struct cpucp_buf *buf_node;
	unsigned long flags;

	while (1) {
		spin_lock_irqsave(&info->full_list_lock, flags);
		if (list_empty(&info->full_buffers_list)) {
			spin_unlock_irqrestore(&info->full_list_lock, flags);
			return;
		}
		buf_node = list_first_entry(&info->full_buffers_list,
					struct cpucp_buf, node);
		list_del(&buf_node->node);
		spin_unlock_irqrestore(&info->full_list_lock, flags);
		buf_start = buf_node->cpy_idx - info->rem_len;
		src = &buf_node->buf[buf_start];
		buf_size = buf_node->size + info->rem_len;
		if (info->rem_len) {
			memcpy(&buf_node->buf[buf_start],
					info->rem_buf, info->rem_len);
			info->rem_len = 0;
		}
		do {
			print_size = (buf_size >= MAX_PRINT_SIZE) ?
						MAX_PRINT_SIZE : buf_size;
			ret = get_last_newline(src, print_size, &cnt);
			if (!ret) {
				if (buf_size < MAX_PRINT_SIZE) {
					info->rem_len = buf_size;
					memcpy(info->rem_buf, src, buf_size);
					goto out;
				}
				memcpy(tmp_buf, src, cnt);
				tmp_buf[cnt] = '\0';
				print_to_trace(info->type, tmp_buf);
			} else {
				print_to_trace(info->type, src);
			}

			buf_start += cnt;
			buf_size -= cnt;
			src = &buf_node->buf[buf_start];
		} while (buf_size > 0);

out:
		spin_lock_irqsave(&info->free_list_lock, flags);
		list_add_tail(&buf_node->node, &info->free_buffers_list);
		spin_unlock_irqrestore(&info->free_list_lock, flags);
	}
}

static struct cpucp_buf *get_free_buffer(struct cpucp_log_info *info)
{
	struct cpucp_buf *buf_node;
	unsigned long flags;

	spin_lock_irqsave(&info->free_list_lock, flags);
	if (list_empty(&info->free_buffers_list)) {
		spin_unlock_irqrestore(&info->free_list_lock, flags);
		return NULL;
	}

	buf_node = list_first_entry(&info->free_buffers_list,
					struct cpucp_buf, node);
	list_del(&buf_node->node);
	spin_unlock_irqrestore(&info->free_list_lock, flags);
	return buf_node;
}

static void cpucp_log_rx(struct mbox_client *client, void *msg)
{
	struct cpucp_log_info *info = dev_get_drvdata(client->dev);
	struct device *dev = info->dev;
	struct cpucp_buf *buf_node;
	const struct remote_mem *rmem = info->rmem;
	void __iomem *src;
	unsigned long flags;
	u32 marker, rmem_size;
	u32 data, buf_start, cap_size;
	unsigned int i;

	switch (info->type) {
	case CPUCP:
		/* The first word is a byte offset across both log banks. */
		marker = readl(rmem->start);
		if (marker <= rmem->size) {
			if (marker <= sizeof(marker))
				return;
			src = rmem->start + sizeof(marker);
			rmem_size = marker - sizeof(marker);
		} else {
			rmem_size = marker - rmem->size;
			if (info->num_bufs < 2 || rmem_size > rmem[1].size) {
				dev_err_ratelimited(dev, "invalid log marker %u\n", marker);
				return;
			}
			src = rmem[1].start;
		}
		break;
	case PDP0:
	case PDP1:
		if (!msg)
			return;
		data = upper_32_bits(*(u64 *)msg);
		buf_start = FIELD_GET(GENMASK(23, 0), data) << 8;
		cap_size = (FIELD_GET(GENMASK(31, 24), data) + 1) << 8;
		for (i = 0; i < info->num_bufs; i++)
			if (buf_start == rmem[i].phys_addr)
				break;
		if (i == info->num_bufs) {
			dev_err_ratelimited(dev, "unknown PDP log bank\n");
			return;
		}

		src = rmem[i].start;
		rmem_size = min(cap_size, rmem[i].size);
		break;
	default:
		return;
	}

	buf_node = get_free_buffer(info);
	if (!buf_node) {
		dev_err_ratelimited(dev, "all log buffers busy\n");
		return;
	}

	memcpy_fromio(&buf_node->buf[buf_node->cpy_idx], src, rmem_size);
	buf_node->size = rmem_size;
	spin_lock_irqsave(&info->full_list_lock, flags);
	list_add_tail(&buf_node->node, &info->full_buffers_list);
	spin_unlock_irqrestore(&info->full_list_lock, flags);

	queue_work(system_freezable_power_efficient_wq, &info->work);
}

static void cpucp_log_free(void *arg)
{
	kvfree(arg);
}

static int populate_free_buffers(struct platform_device *pdev,
				struct cpucp_log_info *info)
{
	struct device *dev = &pdev->dev;
	struct cpucp_buf *buf_nodes;
	unsigned int i, prev_size = 0;
	int ret;
	struct remote_mem *rmem;
	void __iomem *mem_base;
	struct resource *res;

	if (!pdev->num_resources)
		return -EINVAL;

	rmem = devm_kcalloc(dev, pdev->num_resources, sizeof(*rmem), GFP_KERNEL);
	if (!rmem)
		return -ENOMEM;

	info->rmem = rmem;

	for (i = 0; i < pdev->num_resources; i++) {
		struct remote_mem *rmem = &info->rmem[i];

		res = platform_get_resource(pdev, IORESOURCE_MEM, i);
		if (!res) {
			dev_err(dev,
				"Failed to get the device base address\n");
			return -ENODEV;
		}

		if (resource_size(res) < sizeof(u32) ||
		    resource_size(res) > INT_MAX - MAX_PRINT_SIZE)
			return -EINVAL;
		mem_base = devm_ioremap(&pdev->dev, res->start,
					resource_size(res));
		if (!mem_base) {
			dev_err(dev, "Failed to ioremap region\n");
			return -ENOMEM;
		}
		rmem->phys_addr = (u32)(res->start);
		rmem->start = mem_base;
		rmem->size = resource_size(res);
		if (prev_size && (rmem->size != prev_size))
			return -EINVAL;
		else if (!prev_size)
			prev_size = rmem->size;

		info->num_bufs++;
	}
	/* Sun needs 260 KiB per logger, with no contiguous DMA requirement. */
	info->glb_buf = kvcalloc(MAX_BUF_NUM, rmem->size + MAX_PRINT_SIZE, GFP_KERNEL);
	if (!info->glb_buf)
		return -ENOMEM;
	ret = devm_add_action_or_reset(dev, cpucp_log_free, info->glb_buf);
	if (ret)
		return ret;

	info->rem_buf = devm_kzalloc(dev, MAX_RESIDUAL_SIZE, GFP_KERNEL);
	if (!info->rem_buf)
		return -ENOMEM;

	INIT_LIST_HEAD(&info->free_buffers_list);
	INIT_LIST_HEAD(&info->full_buffers_list);

	buf_nodes = devm_kzalloc(info->dev,
				MAX_BUF_NUM * sizeof(struct cpucp_buf),
				GFP_KERNEL);
	if (!buf_nodes)
		return -ENOMEM;

	for (i = 0; i < MAX_BUF_NUM; i++) {
		buf_nodes[i].buf = &info->glb_buf[(size_t)i * (rmem->size + MAX_PRINT_SIZE)];
		buf_nodes[i].size = rmem->size;
		buf_nodes[i].cpy_idx = MAX_PRINT_SIZE;
		list_add_tail(&buf_nodes[i].node, &info->free_buffers_list);
	}

	return 0;
}

static void cpucp_log_release(void *arg)
{
	struct cpucp_log_info *info = arg;

	debugfs_remove(info->dir);
	if (info->tx_ch && info->tx_ch != info->ch)
		mbox_free_channel(info->tx_ch);
	mbox_free_channel(info->ch);
	cancel_work_sync(&info->work);
#if IS_ENABLED(CONFIG_QTI_SCMI_VENDOR_PROTOCOL)
	if (info->ops)
		info->sdev->handle->devm_protocol_put(info->sdev, QCOM_SCMI_VENDOR_PROTOCOL);
#endif
}

static int cpucp_log_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct cpucp_log_info *info;
#if IS_ENABLED(CONFIG_QTI_SCMI_VENDOR_PROTOCOL)
	struct scmi_device *sdev = NULL;
#endif
	struct mbox_client *cl;
	struct mbox_chan *tx;
	int num_chans, ret;
	u32 log_type;

	ret = of_property_read_u32(dev->of_node, "qcom,log-type", &log_type);
	if (ret || log_type >= NUM_CPUCP_LOG_TYPES)
		return dev_err_probe(dev, -EINVAL, "invalid log type\n");

	num_chans = of_count_phandle_with_args(dev->of_node, "mboxes", "#mbox-cells");
	if (num_chans < 1 || num_chans > 2)
		return dev_err_probe(dev, -EINVAL, "expected one or two mailboxes\n");

#if IS_ENABLED(CONFIG_QTI_SCMI_VENDOR_PROTOCOL)
	if (log_type == CPUCP && IS_ENABLED(CONFIG_DEBUG_FS)) {
		sdev = get_qcom_scmi_device();
		if (IS_ERR(sdev))
			return dev_err_probe(dev, PTR_ERR(sdev), "cannot get SCMI device\n");
		if (!device_link_add(dev, &sdev->dev, DL_FLAG_AUTOREMOVE_CONSUMER))
			return dev_err_probe(dev, -EINVAL, "cannot link SCMI device\n");
	}
#endif
	info = devm_kzalloc(dev, sizeof(*info), GFP_KERNEL);
	if (!info)
		return -ENOMEM;
	info->type = log_type;
	info->dev = dev;
	INIT_WORK(&info->work, cpucp_log_work);
	spin_lock_init(&info->free_list_lock);
	spin_lock_init(&info->full_list_lock);
	mutex_init(&info->tx_lock);

	/* A pending interrupt can arrive during the channel request. */
	ret = populate_free_buffers(pdev, info);
	if (ret)
		return ret;

	cl = &info->cl;
	cl->dev = dev;
	cl->knows_txdone = true;
	cl->rx_callback = cpucp_log_rx;
	dev_set_drvdata(dev, info);
	info->ch = mbox_request_channel(cl, 0);
	if (IS_ERR(info->ch))
		return dev_err_probe(dev, PTR_ERR(info->ch), "cannot get RX mailbox\n");

	ret = devm_add_action_or_reset(dev, cpucp_log_release, info);
	if (ret)
		return ret;

	if (num_chans == 2) {
		tx = mbox_request_channel(cl, 1);
		if (IS_ERR(tx))
			return dev_err_probe(dev, PTR_ERR(tx), "cannot get TX mailbox\n");
		info->tx_ch = tx;
	} else {
		info->tx_ch = info->ch;
	}

#if IS_ENABLED(CONFIG_QTI_SCMI_VENDOR_PROTOCOL)
	if (sdev) {
		info->sdev = sdev;
		info->ops = sdev->handle->devm_protocol_get(sdev, QCOM_SCMI_VENDOR_PROTOCOL,
							  &info->ph);
		if (IS_ERR(info->ops)) {
			dev_warn(dev, "SCMI log controls unavailable: %pe\n", info->ops);
			info->ops = NULL;
		} else {
			scmi_cpucp_log_create_fs_entries(info);
		}
	}
#endif
	if (info->type != CPUCP)
		pdp_log_create_fs_entries(info);
	return 0;
}

static const struct of_device_id cpucp_log[] = {
	{ .compatible = "qcom,cpucp-log" },
	{ .compatible = "qcom,pdp-log" },
	{},
};

static struct platform_driver cpucp_log_driver = {
	.driver = {
		.name = "cpucp-log",
		.of_match_table = cpucp_log,
	},
	.probe = cpucp_log_probe,
};

static int __init cpucp_log_init(void)
{
	int ret;

	pdp_log_dir = debugfs_create_dir("pdp_log", NULL);
	ret = platform_driver_register(&cpucp_log_driver);
	if (ret)
		debugfs_remove(pdp_log_dir);
	return ret;
}
module_init(cpucp_log_init);

static void __exit cpucp_log_exit(void)
{
	platform_driver_unregister(&cpucp_log_driver);
	debugfs_remove(pdp_log_dir);
}
module_exit(cpucp_log_exit);

MODULE_LICENSE("GPL");
