// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2017-2021, The Linux Foundation. All rights reserved.
 * Copyright (c) Qualcomm Technologies, Inc. and/or its subsidiaries.
 */

#include <linux/module.h>
#include <linux/of.h>
#include <linux/platform_device.h>
#include <linux/slab.h>
#include <linux/thermal.h>

#include "thermal_qmi.h"
#include "thermal_mitigation_device_service_v01.h"

struct qmi_cooling_device {
	struct device_node *np;
	const char *name;
	struct list_head node;
	struct thermal_cooling_device *cdev;
	struct qmi_tmd_instance *tmd;
	u32 generation;
	u8 max_level;
	u8 requested;
	u8 applied;
	bool confirmed;
};

struct qmi_tmd_instance {
	struct device *dev;
	struct thermal_qmi_client client;
	struct mutex mutex;
	struct list_head devices;
};

static int qmi_get_max_state(struct thermal_cooling_device *cdev, unsigned long *state)
{
	struct qmi_cooling_device *data = cdev->devdata;

	*state = READ_ONCE(data->max_level);
	return 0;
}

static int qmi_get_cur_state(struct thermal_cooling_device *cdev, unsigned long *state)
{
	struct qmi_cooling_device *data = cdev->devdata;

	*state = READ_ONCE(data->applied);
	return 0;
}

static int qmi_tmd_apply(struct qmi_cooling_device *data)
{
	struct tmd_set_mitigation_level_req_msg_v01 req = {};
	struct tmd_set_mitigation_level_resp_msg_v01 resp = {};
	struct thermal_qmi_client *client = &data->tmd->client;
	int ret;

	lockdep_assert_held(&data->tmd->mutex);
	if (data->confirmed && data->requested == data->applied)
		return 0;

	strscpy(req.mitigation_dev_id.mitigation_dev_id, data->name);
	req.mitigation_level = data->requested;
	ret = thermal_qmi_request(client, data->generation,
				  QMI_TMD_SET_MITIGATION_LEVEL_REQ_V01,
				  TMD_SET_MITIGATION_LEVEL_REQ_MSG_V01_MAX_MSG_LEN,
				  tmd_set_mitigation_level_req_msg_v01_ei, &req,
				  tmd_set_mitigation_level_resp_msg_v01_ei, &resp, &resp.resp);
	data->confirmed = !ret;
	if (!ret)
		WRITE_ONCE(data->applied, data->requested);
	return ret;
}

static int qmi_set_cur_state(struct thermal_cooling_device *cdev, unsigned long state)
{
	struct qmi_cooling_device *data = cdev->devdata;
	struct thermal_qmi_client *client = &data->tmd->client;
	int ret;

	guard(mutex)(&data->tmd->mutex);
	if (state > data->max_level)
		return -EINVAL;

	/* Retain the newest request while the remote processor restarts. */
	data->requested = state;
	if (data->generation != thermal_qmi_generation(client))
		return 0;

	ret = qmi_tmd_apply(data);
	if (ret)
		thermal_qmi_retry(client, data->generation);
	return ret;
}

static const struct thermal_cooling_device_ops qmi_device_ops = {
	.get_max_state = qmi_get_max_state,
	.get_cur_state = qmi_get_cur_state,
	.set_cur_state = qmi_set_cur_state,
};

static int qmi_tmd_register(struct qmi_cooling_device *data, u32 generation, u8 max_level)
{
	struct thermal_cooling_device *cdev = data->cdev;
	bool update;
	int ret;

	scoped_guard(mutex, &data->tmd->mutex) {
		if (generation != thermal_qmi_generation(&data->tmd->client))
			return -ENETRESET;
		if (data->generation != generation || data->applied > max_level) {
			data->confirmed = false;
			WRITE_ONCE(data->applied, 0);
		}
		data->generation = generation;
		update = data->max_level != max_level;
		WRITE_ONCE(data->max_level, max_level);
		data->requested = min(data->requested, max_level);
		ret = qmi_tmd_apply(data);
	}

	/* The thermal core can call set_cur_state during registration. */
	if (!cdev) {
		cdev = thermal_of_cooling_device_register(data->np, 0, data->np->name,
							 data, &qmi_device_ops);
		if (IS_ERR(cdev))
			return PTR_ERR(cdev);
		data->cdev = cdev;
	} else if (update) {
		thermal_cooling_device_update(cdev);
	}

	return ret;
}

static int qmi_tmd_register_list(struct qmi_tmd_instance *tmd, u32 generation,
				 const struct tmd_mitigation_dev_list_type_v01 *list,
				 unsigned int count)
{
	struct qmi_cooling_device *data;
	int err = 0;
	unsigned int i;

	for (i = 0; i < count; i++) {
		const char *name = list[i].mitigation_dev_id.mitigation_dev_id;

		list_for_each_entry(data, &tmd->devices, node) {
			int ret;

			if (strcasecmp(data->name, name))
				continue;
			ret = qmi_tmd_register(data, generation, list[i].max_mitigation_level);
			if (ret == -ENETRESET)
				return ret;
			if (ret)
				err = ret;
			break;
		}
	}
	return err;
}

static int qmi_tmd_discover(struct qmi_tmd_instance *tmd, u32 generation)
{
	struct tmd_get_mitigation_device_list_req_msg_v01 req = {};
	struct tmd_get_mitigation_device_list_resp_msg_v01 *resp __free(kfree) =
		kzalloc(sizeof(*resp), GFP_KERNEL);
	int ret, extra = 0;

	if (!resp)
		return -ENOMEM;
	ret = thermal_qmi_request(&tmd->client, generation,
				  QMI_TMD_GET_MITIGATION_DEVICE_LIST_REQ_V01,
				  TMD_GET_MITIGATION_DEVICE_LIST_REQ_MSG_V01_MAX_MSG_LEN,
				  tmd_get_mitigation_device_list_req_msg_v01_ei, &req,
				  tmd_get_mitigation_device_list_resp_msg_v01_ei, resp, &resp->resp);
	if (ret)
		return ret;
	if (!resp->mitigation_device_list_valid && !resp->mitigation_device_list_ext01_valid)
		return -ENODATA;
	if (resp->mitigation_device_list_len > ARRAY_SIZE(resp->mitigation_device_list) ||
	    resp->mitigation_device_list_ext01_len > ARRAY_SIZE(resp->mitigation_device_list_ext01))
		return -EPROTO;

	if (resp->mitigation_device_list_valid)
		ret = qmi_tmd_register_list(tmd, generation, resp->mitigation_device_list,
					    resp->mitigation_device_list_len);
	if (ret != -ENETRESET && resp->mitigation_device_list_ext01_valid)
		extra = qmi_tmd_register_list(tmd, generation, resp->mitigation_device_list_ext01,
					      resp->mitigation_device_list_ext01_len);
	return ret ?: extra;
}

static void qmi_tmd_svc_arrive(struct work_struct *work)
{
	struct qmi_tmd_instance *tmd = container_of(to_delayed_work(work),
						   struct qmi_tmd_instance, client.discover);
	u32 generation = thermal_qmi_generation(&tmd->client);
	int ret;

	if (!generation)
		return;
	ret = qmi_tmd_discover(tmd, generation);
	if (ret) {
		dev_warn_ratelimited(tmd->dev, "cannot sync cooling devices: %d\n", ret);
		thermal_qmi_retry(&tmd->client, generation);
	} else {
		thermal_qmi_synced(&tmd->client, generation);
	}
}

static void qmi_tmd_release(void *arg)
{
	struct qmi_tmd_instance *tmd = arg;
	struct qmi_cooling_device *data;

	thermal_qmi_stop(&tmd->client);
	list_for_each_entry(data, &tmd->devices, node)
		if (data->cdev)
			thermal_cooling_device_unregister(data->cdev);
	qmi_handle_release(&tmd->client.handle);
}

static void qmi_tmd_put_node(void *arg)
{
	of_node_put(arg);
}

static int qmi_tmd_probe(struct device *dev, struct device_node *np)
{
	struct qmi_tmd_instance *tmd;
	u32 instance;
	int ret;

	ret = of_property_read_u32(np, "qcom,instance-id", &instance);
	if (ret)
		return ret;
	tmd = devm_kzalloc(dev, sizeof(*tmd), GFP_KERNEL);
	if (!tmd)
		return -ENOMEM;
	tmd->dev = dev;
	mutex_init(&tmd->mutex);
	INIT_LIST_HEAD(&tmd->devices);

	for_each_available_child_of_node_scoped(np, child) {
		struct qmi_cooling_device *data;

		data = devm_kzalloc(dev, sizeof(*data), GFP_KERNEL);
		if (!data)
			return -ENOMEM;
		ret = of_property_read_string(child, "qcom,qmi-dev-name", &data->name);
		if (ret || !*data->name ||
		    strlen(data->name) > QMI_TMD_MITIGATION_DEV_ID_LENGTH_MAX_V01)
			return -EINVAL;
		data->np = of_node_get(child);
		ret = devm_add_action_or_reset(dev, qmi_tmd_put_node, data->np);
		if (ret)
			return ret;
		data->tmd = tmd;
		list_add_tail(&data->node, &tmd->devices);
	}
	if (list_empty(&tmd->devices))
		return 0;

	ret = thermal_qmi_init(&tmd->client, qmi_tmd_svc_arrive,
			       TMD_GET_MITIGATION_DEVICE_LIST_RESP_MSG_V01_MAX_MSG_LEN, NULL);
	if (ret)
		return ret;
	ret = devm_add_action_or_reset(dev, qmi_tmd_release, tmd);
	if (ret)
		return ret;
	return qmi_add_lookup(&tmd->client.handle, TMD_SERVICE_ID_V01,
			      TMD_SERVICE_VERS_V01, instance);
}

static int qmi_device_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	bool found = false;

	for_each_available_child_of_node_scoped(dev->of_node, child) {
		int ret = qmi_tmd_probe(dev, child);

		if (ret)
			return dev_err_probe(dev, ret, "cannot initialize %pOF\n", child);
		found = true;
	}
	return found ? 0 : -ENODEV;
}

static const struct of_device_id qmi_device_match[] = {
	{ .compatible = "qcom,qmi-cooling-devices" },
	{}
};
MODULE_DEVICE_TABLE(of, qmi_device_match);

static struct platform_driver qmi_device_driver = {
	.probe = qmi_device_probe,
	.driver = {
		.name = "qmi-cooling-device",
		.of_match_table = qmi_device_match,
	},
};
module_platform_driver(qmi_device_driver);

MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("QTI QMI cooling device driver");
