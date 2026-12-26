// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2013-2021, The Linux Foundation. All rights reserved.
 * Copyright (c) 2022-2025, Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/err.h>
#include <linux/overflow.h>
#include <linux/sizes.h>
#include <linux/slab.h>
#include <linux/module.h>
#include <linux/dma-mapping.h>
#include <linux/mutex.h>
#include <linux/of_device.h>
#include <linux/of_platform.h>
#include <linux/of_reserved_mem.h>
#include <linux/platform_device.h>
#include <linux/notifier.h>
#include <linux/sysfs.h>
#include <linux/soc/qcom/qmi.h>
#include <linux/remoteproc/qcom_rproc.h>
#include <linux/rpmsg/qcom_glink.h>
#include <linux/firmware/qcom/qcom_scm.h>
#include "msm_memshare.h"
#include "heap_mem_ext_v01.h"

#include <soc/qcom/secure_buffer.h>
#include <trace/events/rproc_qcom.h>

/* Macros */
#define SYSFS_NAME_LEN	50

struct memshare_child {
	struct device *dev;
	struct mem_blocks block;
	struct qcom_glink_mem_entry *mem_entry;
	struct kobject *client_kobject;
	struct kobj_attribute size_attr;
	u32 dynamic_size;
	bool reserved;
};

struct memshare_driver {
	struct device *dev;
	struct mutex lock;
	struct memshare_child *clients[MAX_CLIENTS];
	struct qmi_handle qmi;
	struct notifier_block nb;
	void *ssr;
	u64 bootup_request;
};

#ifdef OPLUS_FEATURE_MDLOG_BUFFERSIZE
extern int md_buffersize;
#endif

static struct memshare_child *memshare_find(struct memshare_driver *drv, u32 id, u32 proc)
{
	int i;

	lockdep_assert_held(&drv->lock);
	for (i = 0; i < MAX_CLIENTS; i++) {
		struct memshare_child *client = drv->clients[i];

		if (client && client->block.client_id == id && client->block.peripheral == proc)
			return client;
	}
	return NULL;
}

static u32 memshare_size(struct memshare_child *client, u32 requested)
{
	u32 size = READ_ONCE(client->dynamic_size);
	struct mem_blocks *mb = &client->block;

	return size ? min(size, mb->dynamic_size_max) : min(requested, mb->init_size);
}

static int memshare_assign(struct mem_blocks *mb)
{
	struct memshare_hyp_mapping *dest = &mb->hyp_map_info;
	struct qcom_scm_vmperm perms[ARRAY_SIZE(dest->vmids)];
	u64 source = BIT_ULL(QCOM_SCM_VMID_HLOS);
	int ret, j;

	for (j = 0; j < dest->num_vmids; j++) {
		perms[j].vmid = dest->vmids[j];
		perms[j].perm = dest->perms[j];
	}
	ret = qcom_scm_assign_mem(mb->phy_addr, mb->size, &source, perms, dest->num_vmids);
	if (!ret)
		mb->hyp_mapping = 1;
	return ret;
}

static int memshare_release_block(struct memshare_child *client)
{
	struct mem_blocks *mb = &client->block;
	struct memshare_hyp_mapping *map = &mb->hyp_map_info;
	struct qcom_scm_vmperm hlos = {
		.vmid = QCOM_SCM_VMID_HLOS,
		.perm = QCOM_SCM_PERM_RW,
	};
	u64 source = 0;
	int i, ret;

	if (!mb->allotted)
		return 0;

	if (client->mem_entry) {
		qcom_glink_mem_entry_free(client->mem_entry);
		client->mem_entry = NULL;
	}

	if (mb->hyp_mapping) {
		for (i = 0; i < map->num_vmids; i++)
			source |= BIT_ULL(map->vmids[i]);
		ret = qcom_scm_assign_mem(mb->phy_addr, mb->size, &source, &hlos, 1);
		if (ret) {
			dev_err(client->dev, "cannot reclaim client %u: %d\n", mb->client_id, ret);
			return ret;
		}
		mb->hyp_mapping = 0;
	}

	dma_free_attrs(client->dev, mb->size + (mb->guard_band ? MEMSHARE_GUARD_BYTES : 0),
		       mb->virtual_addr, mb->phy_addr, 0);
	mb->virtual_addr = NULL;
	mb->phy_addr = 0;
	mb->size = 0;
	mb->allotted = 0;
	mb->alloc_request = 0;
	mb->free_memory = 0;
	mb->sequence_id = -1;
	return 0;
}

int memshare_alloc(struct device *dev, unsigned int block_size, struct mem_blocks *pblk)
{
	if (!pblk || !block_size)
		return -EINVAL;
	pblk->virtual_addr = dma_alloc_attrs(dev, block_size, &pblk->phy_addr, GFP_KERNEL, 0);
	return pblk->virtual_addr ? 0 : -ENOMEM;
}

static int memshare_get_block(struct memshare_child *client, u32 requested)
{
	struct mem_blocks *mb = &client->block;
	u32 size, total;
	int ret;

	if (!mb->allotted) {
		size = memshare_size(client, requested);
		if (!size || !requested)
			return -EINVAL;
		if (check_add_overflow(size, mb->guard_band ? MEMSHARE_GUARD_BYTES : 0U, &total))
			return -EOVERFLOW;
		ret = memshare_alloc(client->dev, total, mb);
		if (ret)
			return ret;
		mb->size = size;
		mb->allotted = 1;
		mb->free_memory = 1;
	}

	if (!mb->hyp_mapping) {
		ret = memshare_assign(mb);
		if (ret) {
			memshare_release_block(client);
			return ret;
		}
	}
	if (mb->hyp_map_info.num_vmids > 1 && !client->mem_entry) {
		client->mem_entry = qcom_glink_mem_entry_init(client->dev, mb->virtual_addr,
							     mb->phy_addr, mb->size,
							     lower_32_bits(mb->phy_addr));
		if (!client->mem_entry) {
			ret = memshare_release_block(client);
			return ret ?: -ENOMEM;
		}
	}
	return 0;
}

static int modem_notifier_cb(struct notifier_block *this, unsigned long code, void *_cmd)
{
	struct memshare_driver *drv = container_of(this, struct memshare_driver, nb);
	int i;

	guard(mutex)(&drv->lock);
	switch (code) {
	case QCOM_SSR_BEFORE_SHUTDOWN:
		trace_rproc_qcom_event("modem", "QCOM_SSR_BEFORE_SHUTDOWN", "modem_notifier-enter");
		drv->bootup_request++;
		for (i = 0; i < MAX_CLIENTS; i++)
			if (drv->clients[i])
				drv->clients[i]->block.alloc_request = 0;
		break;
	case QCOM_SSR_AFTER_SHUTDOWN:
		trace_rproc_qcom_event("modem", "QCOM_SSR_AFTER_SHUTDOWN", "modem_notifier-enter");
		break;
	case QCOM_SSR_BEFORE_POWERUP:
		trace_rproc_qcom_event("modem", "QCOM_SSR_BEFORE_POWERUP", "modem_notifier-enter");
		break;
	case QCOM_SSR_AFTER_POWERUP:
		trace_rproc_qcom_event("modem", "QCOM_SSR_AFTER_POWERUP", "modem_notifier-enter");
		for (i = 0; i < MAX_CLIENTS; i++) {
			struct memshare_child *client = drv->clients[i];
			struct mem_blocks *mb;

			if (!client)
				continue;
			mb = &client->block;
			if (mb->peripheral != DHMS_MEM_PROC_MPSS_V01)
				continue;
			if (mb->free_memory && drv->bootup_request >= 2)
				mb->free_memory--;
			if (!mb->free_memory && !mb->guarantee && !mb->client_request &&
			    !mb->alloc_request)
				memshare_release_block(client);
		}
		drv->bootup_request++;
		break;
	}
	return NOTIFY_DONE;
}

static void handle_alloc_generic_req(struct qmi_handle *handle,
	struct sockaddr_qrtr *sq, struct qmi_txn *txn, const void *decoded_msg)
{
	struct memshare_driver *drv = container_of(handle, struct memshare_driver, qmi);
	const struct mem_alloc_generic_req_msg_v01 *req = decoded_msg;
	struct mem_alloc_generic_resp_msg_v01 *resp;
	struct memshare_child *client;
	int ret;

	resp = kzalloc(sizeof(*resp), GFP_KERNEL);
	if (!resp)
		return;
	resp->sequence_id_valid = 1;
	resp->sequence_id = req->sequence_id;
	resp->resp.result = QMI_RESULT_FAILURE_V01;
	resp->resp.error = QMI_ERR_INVALID_ID_V01;

	mutex_lock(&drv->lock);
	client = memshare_find(drv, req->client_id, req->proc_id);
	if (client) {
		struct mem_blocks *mb = &client->block;

		ret = memshare_get_block(client, req->num_bytes);
		if (!ret) {
			mb->sequence_id = req->sequence_id;
			mb->alloc_request = 1;
			resp->dhms_mem_alloc_addr_info_valid = 1;
			resp->dhms_mem_alloc_addr_info_len = 1;
			resp->dhms_mem_alloc_addr_info[0].phy_addr = mb->phy_addr;
			resp->dhms_mem_alloc_addr_info[0].num_bytes = mb->size;
			resp->resp.result = QMI_RESULT_SUCCESS_V01;
			resp->resp.error = QMI_ERR_NONE_V01;
		} else {
			resp->resp.error = QMI_ERR_NO_MEMORY_V01;
		}
	}
	mutex_unlock(&drv->lock);

	ret = qmi_send_response(handle, sq, txn, MEM_ALLOC_GENERIC_RESP_MSG_V01,
				sizeof(*resp), mem_alloc_generic_resp_msg_data_v01_ei, resp);
	if (ret < 0)
		dev_err(drv->dev, "cannot send allocation response: %d\n", ret);
	kfree(resp);
}

static int memshare_free_request(struct memshare_driver *drv,
				 const struct mem_free_generic_req_msg_v01 *req)
{
	struct memshare_child *client;
	struct mem_blocks *mb;
	u64 addr = 0;
	int i;

	lockdep_assert_held(&drv->lock);
	if (req->dhms_mem_alloc_addr_info_len)
		addr = req->dhms_mem_alloc_addr_info[0].phy_addr;

	if (req->client_id_valid) {
		client = memshare_find(drv, req->client_id,
				       req->proc_id_valid ? req->proc_id : DHMS_MEM_PROC_MPSS_V01);
	} else {
		client = NULL;
		for (i = 0; i < MAX_CLIENTS; i++) {
			if (!drv->clients[i])
				continue;
			mb = &drv->clients[i]->block;
			if (addr && mb->allotted && mb->phy_addr == addr &&
			    (!req->proc_id_valid || mb->peripheral == req->proc_id)) {
				client = drv->clients[i];
				break;
			}
		}
	}
	if (!client)
		return -ENOENT;
	mb = &client->block;
	if (addr && mb->allotted && mb->phy_addr != addr)
		return -ENOENT;
	if (mb->guarantee || mb->client_request)
		return 0;

	return memshare_release_block(client);
}

static void handle_free_generic_req(struct qmi_handle *handle,
	struct sockaddr_qrtr *sq, struct qmi_txn *txn, const void *decoded_msg)
{
	struct memshare_driver *drv = container_of(handle, struct memshare_driver, qmi);
	struct mem_free_generic_resp_msg_v01 resp = {};
	int ret;

	mutex_lock(&drv->lock);
	ret = memshare_free_request(drv, decoded_msg);
	mutex_unlock(&drv->lock);
	if (ret) {
		resp.resp.result = QMI_RESULT_FAILURE_V01;
		resp.resp.error = ret == -ENOENT ? QMI_ERR_INVALID_ID_V01 : QMI_ERR_INTERNAL_V01;
	}
	ret = qmi_send_response(handle, sq, txn, MEM_FREE_GENERIC_RESP_MSG_V01,
				MEM_FREE_REQ_MAX_MSG_LEN_V01,
				mem_free_generic_resp_msg_data_v01_ei, &resp);
	if (ret < 0)
		dev_err(drv->dev, "cannot send free response: %d\n", ret);
}

static void handle_query_size_req(struct qmi_handle *handle,
	struct sockaddr_qrtr *sq, struct qmi_txn *txn, const void *decoded_msg)
{
	struct memshare_driver *drv = container_of(handle, struct memshare_driver, qmi);
	const struct mem_query_size_req_msg_v01 *req = decoded_msg;
	struct mem_query_size_rsp_msg_v01 resp = {};
	struct memshare_child *client;
	int ret;

	mutex_lock(&drv->lock);
	client = memshare_find(drv, req->client_id,
			       req->proc_id_valid ? req->proc_id : DHMS_MEM_PROC_MPSS_V01);
	if (client) {
		resp.size_valid = 1;
		resp.size = memshare_size(client, client->block.init_size);
	} else {
		resp.resp.result = QMI_RESULT_FAILURE_V01;
		resp.resp.error = QMI_ERR_INVALID_ID_V01;
	}
	mutex_unlock(&drv->lock);

	ret = qmi_send_response(handle, sq, txn, MEM_QUERY_SIZE_RESP_MSG_V01,
				MEM_QUERY_MAX_MSG_LEN_V01,
				mem_query_size_resp_msg_data_v01_ei, &resp);
	if (ret < 0)
		dev_err(drv->dev, "cannot send size response: %d\n", ret);
}

static struct qmi_msg_handler qmi_memshare_handlers[] = {
	{
		.type = QMI_REQUEST,
		.msg_id = MEM_ALLOC_GENERIC_REQ_MSG_V01,
		.ei = mem_alloc_generic_req_msg_data_v01_ei,
		.decoded_size = sizeof(struct mem_alloc_generic_req_msg_v01),
		.fn = handle_alloc_generic_req,
	},
	{
		.type = QMI_REQUEST,
		.msg_id = MEM_FREE_GENERIC_REQ_MSG_V01,
		.ei = mem_free_generic_req_msg_data_v01_ei,
		.decoded_size = sizeof(struct mem_free_generic_req_msg_v01),
		.fn = handle_free_generic_req,
	},
	{
		.type = QMI_REQUEST,
		.msg_id = MEM_QUERY_SIZE_REQ_MSG_V01,
		.ei = mem_query_size_req_msg_data_v01_ei,
		.decoded_size = sizeof(struct mem_query_size_req_msg_v01),
		.fn = handle_query_size_req,
	},
	{}
};

static ssize_t dynamic_size_show(struct kobject *kobj, struct kobj_attribute *attr,
				 char *buf)
{
	struct memshare_child *client = container_of(attr, struct memshare_child, size_attr);

	return sysfs_emit(buf, "%u\n", READ_ONCE(client->dynamic_size));
}

static ssize_t dynamic_size_store(struct kobject *kobj, struct kobj_attribute *attr,
				  const char *buf, size_t count)
{
	struct memshare_child *client = container_of(attr, struct memshare_child, size_attr);
	u32 size;
	int ret;

	ret = kstrtou32(buf, 0, &size);
	if (ret)
		return ret;
	WRITE_ONCE(client->dynamic_size, min(size, client->block.dynamic_size_max));
	return count;
}

static int memshare_create_attr(struct memshare_child *client)
{
	struct device_node *np = client->dev->of_node;
	char dir[SYSFS_NAME_LEN];
	const char *name;
	int ret;

	if (!of_property_read_bool(np, "qcom,dynamic-size-feature") ||
	    of_property_read_string(np, "client_name", &name))
		return 0;

	if (of_property_read_u32(np, "qcom,dynamic-size-max", &client->block.dynamic_size_max))
		client->block.dynamic_size_max = client->block.init_size;
	snprintf(dir, sizeof(dir), "memshare_%s", name);
	client->client_kobject = kobject_create_and_add(dir, kernel_kobj);
	if (!client->client_kobject)
		return -ENOMEM;
	client->size_attr = (struct kobj_attribute)__ATTR_RW_MODE(dynamic_size, 0640);
	sysfs_attr_init(&client->size_attr.attr);
	ret = sysfs_create_file(client->client_kobject, &client->size_attr.attr);
	if (ret) {
		kobject_put(client->client_kobject);
		client->client_kobject = NULL;
	}
	return ret;
}

static void memshare_cleanup_client(struct memshare_child *client)
{
	if (client->client_kobject) {
		sysfs_remove_file(client->client_kobject, &client->size_attr.attr);
		kobject_put(client->client_kobject);
		client->client_kobject = NULL;
	}
	if (!memshare_release_block(client) && client->reserved)
		of_reserved_mem_device_release(client->dev);
}

static int memshare_child_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct device_node *np = dev->of_node;
	struct memshare_driver *drv = dev_get_drvdata(dev->parent);
	struct memshare_child *client;
	struct memshare_hyp_mapping *map;
	struct mem_blocks *mb;
	const char *name;
	int ret, slot;

	if (!drv)
		return -EPROBE_DEFER;
	client = devm_kzalloc(dev, sizeof(*client), GFP_KERNEL);
	if (!client)
		return -ENOMEM;
	client->dev = dev;
	mb = &client->block;
	ret = of_property_read_u32(np, "qcom,peripheral-size", &mb->init_size);
	if (ret)
		return ret;
	ret = of_property_read_u32(np, "qcom,client-id", &mb->client_id);
	if (ret)
		return ret;

#ifdef OPLUS_FEATURE_MDLOG_BUFFERSIZE
	if (mb->client_id == MDLOG_BUFFER_CLIENT && md_buffersize > 0 &&
	    check_mul_overflow((u32)md_buffersize, (u32)SZ_1M, &mb->init_size))
		return -EOVERFLOW;
#endif

	mb->guarantee = of_property_read_bool(np, "qcom,allocate-boot-time");
	mb->client_request = of_property_read_bool(np, "qcom,allocate-on-request");
	mb->guard_band = of_property_read_bool(np, "qcom,guard-band");
	mb->sequence_id = -1;
	mb->memory_type = MEMORY_CMA;

	map = &mb->hyp_map_info;
	if (of_property_read_bool(np, "qcom,shared")) {
		map->vmids[map->num_vmids] = VMID_HLOS;
		map->perms[map->num_vmids++] = PERM_READ | PERM_WRITE;
	}
	map->vmids[map->num_vmids] = VMID_MSS_MSA;
	map->perms[map->num_vmids++] = PERM_READ | PERM_WRITE;

	ret = of_property_read_string(np, "label", &name);
	if (ret)
		return ret;
	if (!strcmp(name, "modem"))
		mb->peripheral = DHMS_MEM_PROC_MPSS_V01;
	else if (!strcmp(name, "adsp"))
		mb->peripheral = DHMS_MEM_PROC_ADSP_V01;
	else if (!strcmp(name, "wcnss"))
		mb->peripheral = DHMS_MEM_PROC_WCNSS_V01;
	else
		return -EINVAL;

	guard(mutex)(&drv->lock);
	if (memshare_find(drv, mb->client_id, mb->peripheral))
		return -EEXIST;
	for (slot = 0; slot < MAX_CLIENTS; slot++)
		if (!drv->clients[slot])
			break;
	if (slot == MAX_CLIENTS)
		return -ENOSPC;

	if (of_property_present(np, "memory-region")) {
		ret = of_reserved_mem_device_init(dev);
		if (ret)
			return ret;
		client->reserved = true;
	}

	if (mb->guarantee && mb->init_size) {
		ret = memshare_get_block(client, mb->init_size);
		if (ret)
			goto release;
	}
	ret = memshare_create_attr(client);
	if (ret)
		goto release;

	platform_set_drvdata(pdev, client);
	drv->clients[slot] = client;
	return 0;

release:
	memshare_cleanup_client(client);
	return ret;
}

static int memshare_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct memshare_driver *drv;
	int ret;

	if (of_device_is_compatible(dev->of_node, "qcom,memshare-peripheral"))
		return memshare_child_probe(pdev);

	drv = devm_kzalloc(dev, sizeof(*drv), GFP_KERNEL);
	if (!drv)
		return -ENOMEM;
	drv->dev = dev;
	mutex_init(&drv->lock);
	drv->nb.notifier_call = modem_notifier_cb;
	platform_set_drvdata(pdev, drv);

	ret = of_platform_populate(dev->of_node, NULL, NULL, dev);
	if (ret)
		goto depopulate;
	drv->ssr = qcom_register_ssr_notifier("modem", &drv->nb);
	if (IS_ERR_OR_NULL(drv->ssr)) {
		ret = drv->ssr ? PTR_ERR(drv->ssr) : -ENODEV;
		goto depopulate;
	}

	ret = qmi_handle_init(&drv->qmi, sizeof(struct mem_free_generic_req_msg_v01),
			      NULL, qmi_memshare_handlers);
	if (ret)
		goto unregister;
	ret = qmi_add_server(&drv->qmi, MEM_SHARE_SERVICE_SVC_ID, MEM_SHARE_SERVICE_VERS,
			     MEM_SHARE_SERVICE_INS_ID);
	if (!ret)
		return 0;

	qmi_handle_release(&drv->qmi);
unregister:
	qcom_unregister_ssr_notifier(drv->ssr, &drv->nb);
depopulate:
	of_platform_depopulate(dev);
	return dev_err_probe(dev, ret, "cannot start memshare\n");
}

static void memshare_remove(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct memshare_driver *drv;
	int i;

	if (of_device_is_compatible(dev->of_node, "qcom,memshare-peripheral")) {
		struct memshare_child *client = platform_get_drvdata(pdev);

		drv = dev_get_drvdata(dev->parent);
		guard(mutex)(&drv->lock);
		for (i = 0; i < MAX_CLIENTS; i++) {
			if (drv->clients[i] == client) {
				drv->clients[i] = NULL;
				break;
			}
		}
		memshare_cleanup_client(client);
		return;
	}

	drv = platform_get_drvdata(pdev);
	qmi_handle_release(&drv->qmi);
	qcom_unregister_ssr_notifier(drv->ssr, &drv->nb);
	of_platform_depopulate(dev);
}

static const struct of_device_id memshare_match_table[] = {
	{ .compatible = "qcom,memshare", },
	{ .compatible = "qcom,memshare-peripheral", },
	{}
};

MODULE_DEVICE_TABLE(of, memshare_match_table);

static struct platform_driver memshare_pdriver = {
	.probe          = memshare_probe,
	.remove         = memshare_remove,
	.driver = {
		.name   = "memshare",
		.of_match_table = memshare_match_table,
	},
};

module_platform_driver(memshare_pdriver);

MODULE_DESCRIPTION("Mem Share QMI Service Driver");
MODULE_LICENSE("GPL");
