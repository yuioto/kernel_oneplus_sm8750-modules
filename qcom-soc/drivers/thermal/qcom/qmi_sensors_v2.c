// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2021, The Linux Foundation. All rights reserved.
 * Copyright (c) 2021-2024, Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/completion.h>
#include <linux/module.h>
#include <linux/of.h>
#include <linux/platform_device.h>
#include <linux/slab.h>
#include <linux/thermal.h>

#include "thermal_qmi.h"
#include "thermal_sensor_service_v02.h"
#include "qmi_sensors.h"
#include "thermal_zone_internal.h"

struct qmi_sensor {
	struct qmi_ts_instance *ts;
	struct list_head node;
	enum qmi_ts_sensor id;
	struct mutex request_lock;
	struct thermal_zone_device *tz;
	struct work_struct notify;
	struct completion sample;
	u32 generation;
	u32 sequence;
	int temp;
	int low;
	int high;
	bool armed;
};

struct qmi_ts_instance {
	struct device *dev;
	struct thermal_qmi_client client;
	struct list_head node;
	struct list_head sensors;
	u32 instance;
	bool suspended;
	bool deferred;
};

static void qmi_ts_notify(struct work_struct *work)
{
	struct qmi_sensor *sensor = container_of(work, struct qmi_sensor, notify);

	thermal_zone_device_update(sensor->tz, THERMAL_TRIP_VIOLATED);
}

static struct qmi_sensor *qmi_ts_find(struct qmi_ts_instance *ts, const char *name)
{
	struct qmi_sensor *sensor;

	list_for_each_entry(sensor, &ts->sensors, node)
		if (!strcasecmp(sensor_clients[sensor->id], name))
			return sensor;
	return NULL;
}

static void qmi_ts_indication(struct qmi_handle *handle, struct sockaddr_qrtr *sq,
			      struct qmi_txn *txn, const void *decoded)
{
	struct qmi_ts_instance *ts = container_of(handle, struct qmi_ts_instance, client.handle);
	const struct ts_temp_report_ind_msg_v02 *report = decoded;
	struct thermal_qmi_client *client = &ts->client;
	struct qmi_sensor *sensor;
	bool requested;

	if (!report->temp_valid || report->temp <= THERMAL_TEMP_INVALID)
		return;
	sensor = qmi_ts_find(ts, report->sensor_id.sensor_id);
	if (!sensor)
		return;

	guard(mutex)(&client->lock);
	if (!client->server || sensor->generation != client->generation ||
	    sq->sq_node != client->server->node || sq->sq_port != client->server->port)
		return;
	requested = report->report_type == QMI_TS_TEMP_REPORT_CURRENT_TEMP_V02;
	if (requested && report->seq_num_valid && report->seq_num != sensor->sequence)
		return;

	sensor->temp = report->temp;
	if (requested)
		complete(&sensor->sample);
	if (sensor->tz && (!requested || report->temp >= sensor->high || report->temp <= sensor->low))
		queue_work(system_highpri_wq, &sensor->notify);
}

static const struct qmi_msg_handler handlers[] = {
	{
		.type = QMI_INDICATION,
		.msg_id = QMI_TS_TEMP_REPORT_IND_V02,
		.ei = ts_temp_report_ind_msg_v02_ei,
		.decoded_size = sizeof(struct ts_temp_report_ind_msg_v02),
		.fn = qmi_ts_indication,
	},
	{}
};

static int qmi_ts_request(struct qmi_sensor *sensor, bool measure)
{
	struct ts_register_notification_temp_req_msg_v02 req = {};
	struct ts_register_notification_temp_resp_msg_v02 resp = {};
	struct thermal_qmi_client *client = &sensor->ts->client;
	int ret;

	lockdep_assert_held(&sensor->request_lock);
	strscpy(req.sensor_id.sensor_id, sensor_clients[sensor->id]);
	if (measure) {
		guard(mutex)(&client->lock);
		reinit_completion(&sensor->sample);
		req.send_current_temp_report = true;
		req.seq_num_valid = true;
		req.seq_num = ++sensor->sequence;
	} else {
		req.temp_threshold_high_valid = sensor->high != INT_MAX;
		req.temp_threshold_high = sensor->high;
		req.temp_threshold_low_valid = sensor->low != -INT_MAX;
		req.temp_threshold_low = sensor->low;
	}

	ret = thermal_qmi_request(client, sensor->generation,
				  QMI_TS_REGISTER_NOTIFICATION_TEMP_REQ_V02,
				  TS_REGISTER_NOTIFICATION_TEMP_REQ_MSG_V02_MAX_MSG_LEN,
				  ts_register_notification_temp_req_msg_v02_ei, &req,
				  ts_register_notification_temp_resp_msg_v02_ei, &resp, &resp.resp);
	if (!measure)
		sensor->armed = !ret;
	if (ret || !measure)
		return ret;

	/* The RPC acknowledges the request. Only the indication contains a temperature. */
	if (!wait_for_completion_timeout(&sensor->sample, msecs_to_jiffies(100)))
		return -ETIMEDOUT;
	return sensor->generation == thermal_qmi_generation(client) ? 0 : -ENETRESET;
}

static int qmi_sensor_read(struct thermal_zone_device *tz, int *temp)
{
	struct qmi_sensor *sensor = tz->devdata;
	struct thermal_qmi_client *client = &sensor->ts->client;

	*temp = THERMAL_TEMP_INVALID;
	guard(mutex)(&sensor->request_lock);
	scoped_guard(mutex, &client->lock) {
		if (!client->server || sensor->generation != client->generation)
			return 0;
		if (!sensor->tz || sensor->ts->suspended || current_work() == &sensor->notify) {
			*temp = sensor->temp;
			return 0;
		}
	}

	if (qmi_ts_request(sensor, true)) {
		thermal_qmi_retry(client, sensor->generation);
		return 0;
	}
	scoped_guard(mutex, &client->lock) {
		if (client->server && sensor->generation == client->generation)
			*temp = sensor->temp;
	}
	return 0;
}

static int qmi_sensor_set_trips(struct thermal_zone_device *tz, int low, int high)
{
	struct qmi_sensor *sensor = tz->devdata;
	struct thermal_qmi_client *client = &sensor->ts->client;
	int ret;

	guard(mutex)(&sensor->request_lock);
	scoped_guard(mutex, &client->lock) {
		if (sensor->armed && sensor->high == high && sensor->low == low)
			return 0;
		sensor->high = high;
		sensor->low = low;
		sensor->armed = false;
		if (!client->server || sensor->generation != client->generation)
			return 0;
		if (sensor->ts->suspended) {
			sensor->ts->deferred = true;
			return 0;
		}
	}

	ret = qmi_ts_request(sensor, false);
	if (ret)
		thermal_qmi_retry(client, sensor->generation);
	return ret;
}

static const struct thermal_zone_device_ops qmi_sensor_ops = {
	.get_temp = qmi_sensor_read,
	.set_trips = qmi_sensor_set_trips,
	.change_mode = qti_tz_change_mode,
	.get_trend = qti_tz_get_trend,
};

static int qmi_ts_sync_sensor(struct qmi_sensor *sensor, u32 generation)
{
	struct qmi_ts_instance *ts = sensor->ts;
	struct thermal_qmi_client *client = &ts->client;
	struct thermal_zone_device *tz;
	int ret;

	scoped_guard(mutex, &sensor->request_lock) {
		scoped_guard(mutex, &client->lock) {
			if (!client->server || generation != client->generation)
				return -ENETRESET;
			if (ts->suspended) {
				ts->deferred = true;
				return -EAGAIN;
			}
			if (sensor->generation != generation) {
				sensor->generation = generation;
				sensor->temp = THERMAL_TEMP_INVALID;
				sensor->armed = false;
			}
		}
		ret = qmi_ts_request(sensor, true);
		if (sensor->tz) {
			if (!sensor->armed) {
				int err = qmi_ts_request(sensor, false);

				if (err)
					return err;
			}
			if (!ret)
				queue_work(system_highpri_wq, &sensor->notify);
			return ret;
		}
		if (ret)
			return ret;
	}

	/* Registration can call get_temp and set_trips synchronously. */
	tz = devm_thermal_of_zone_register(ts->dev, ts->instance + sensor->id, sensor,
					  &qmi_sensor_ops);
	if (IS_ERR(tz))
		return PTR_ERR(tz) == -ENODEV ? 0 : PTR_ERR(tz);
	scoped_guard(mutex, &client->lock) {
		sensor->tz = tz;
		if (sensor->temp >= sensor->high || sensor->temp <= sensor->low)
			queue_work(system_highpri_wq, &sensor->notify);
	}
	return 0;
}

static int qmi_ts_discover(struct qmi_ts_instance *ts, u32 generation)
{
	struct ts_get_total_num_of_sensors_req_msg_v02 req = {};
	struct ts_get_total_num_of_sensors_resp_msg_v02 resp = {};
	struct ts_get_sensor_list_resp_msg_v02 *list __free(kfree) = NULL;
	unsigned int total, page, i;
	int ret, err = 0;

	ret = thermal_qmi_request(&ts->client, generation, QMI_TS_GET_TOTAL_NUM_OF_SENSORS_REQ_V02,
				  TS_GET_TOTAL_NUM_OF_SENSORS_REQ_MSG_V02_MAX_MSG_LEN,
				  ts_get_total_num_of_sensors_req_msg_v02_ei, &req,
				  ts_get_total_num_of_sensors_resp_msg_v02_ei, &resp, &resp.resp);
	if (ret)
		return ret;
	total = resp.total_num_sensors;
	if (!total)
		return -ENODATA;
	if (total > U16_MAX)
		return -EPROTO;

	list = kzalloc_obj(*list);
	if (!list)
		return -ENOMEM;
	for (page = 0; page < DIV_ROUND_UP(total, QMI_TS_SENSOR_LIST_MAX_V02); page++) {
		struct ts_get_sensor_list_req_msg_v02 query = { .list_index = page };

		memset(list, 0, sizeof(*list));
		ret = thermal_qmi_request(&ts->client, generation, QMI_TS_GET_SENSOR_LIST_REQ_V02,
					  TS_GET_SENSOR_LIST_REQ_MSG_V02_MAX_MSG_LEN,
					  ts_get_sensor_list_req_msg_v02_ei, &query,
					  ts_get_sensor_list_resp_msg_v02_ei, list, &list->resp);
		if (ret)
			return ret;
		if (!list->sensor_list_valid || !list->sensor_list_len ||
		    list->sensor_list_len > ARRAY_SIZE(list->sensor_list) ||
		    list->sensor_list_len > total - page * QMI_TS_SENSOR_LIST_MAX_V02)
			return -EPROTO;

		for (i = 0; i < list->sensor_list_len; i++) {
			struct qmi_sensor *sensor;

			sensor = qmi_ts_find(ts, list->sensor_list[i].sensor_id);
			if (!sensor)
				continue;
			ret = qmi_ts_sync_sensor(sensor, generation);
			if (ret == -ENETRESET || ret == -EAGAIN)
				return ret;
			if (ret)
				err = ret;
		}
	}
	return err;
}

static void qmi_ts_svc_arrive(struct work_struct *work)
{
	struct qmi_ts_instance *ts = container_of(to_delayed_work(work), struct qmi_ts_instance,
						 client.discover);
	struct thermal_qmi_client *client = &ts->client;
	u32 generation;
	int ret;

	scoped_guard(mutex, &client->lock) {
		if (!client->server)
			return;
		if (ts->suspended) {
			ts->deferred = true;
			return;
		}
		generation = client->generation;
	}
	ret = qmi_ts_discover(ts, generation);
	if (ret) {
		dev_warn_ratelimited(ts->dev, "cannot sync thermal sensors: %d\n", ret);
		thermal_qmi_retry(client, generation);
	} else {
		thermal_qmi_synced(client, generation);
	}
}

static int qmi_ts_prepare(struct device *dev)
{
	struct list_head *instances = dev_get_drvdata(dev);
	struct qmi_ts_instance *ts;

	list_for_each_entry(ts, instances, node) {
		struct qmi_sensor *sensor;

		scoped_guard(mutex, &ts->client.lock)
			ts->suspended = true;
		if (cancel_delayed_work_sync(&ts->client.discover)) {
			guard(mutex)(&ts->client.lock);
			ts->deferred = true;
		}
		list_for_each_entry(sensor, &ts->sensors, node) {
			guard(mutex)(&sensor->request_lock);
			/* Drain any request issued before suspend. */
		}
	}
	return 0;
}

static void qmi_ts_complete(struct device *dev)
{
	struct list_head *instances = dev_get_drvdata(dev);
	struct qmi_ts_instance *ts;

	list_for_each_entry(ts, instances, node) {
		guard(mutex)(&ts->client.lock);
		ts->suspended = false;
		if (ts->deferred && ts->client.server)
			mod_delayed_work(system_dfl_wq, &ts->client.discover, 0);
		ts->deferred = false;
	}
}

static const struct dev_pm_ops qmi_ts_pm_ops = {
	.prepare = qmi_ts_prepare,
	.complete = qmi_ts_complete,
};

static void qmi_sens_device_remove(struct platform_device *pdev)
{
	struct list_head *instances = platform_get_drvdata(pdev);
	struct qmi_ts_instance *ts;

	list_for_each_entry(ts, instances, node) {
		struct qmi_sensor *sensor;

		thermal_qmi_stop(&ts->client);
		list_for_each_entry(sensor, &ts->sensors, node) {
			disable_work_sync(&sensor->notify);
			if (sensor->tz)
				devm_thermal_of_zone_unregister(ts->dev, sensor->tz);
		}
		qmi_handle_release(&ts->client.handle);
	}
}

static int qmi_ts_probe(struct device *dev, struct device_node *np)
{
	struct qmi_ts_instance *ts;
	int count, ret, i;

	ts = devm_kzalloc(dev, sizeof(*ts), GFP_KERNEL);
	if (!ts)
		return -ENOMEM;
	ts->dev = dev;
	INIT_LIST_HEAD(&ts->sensors);
	ret = of_property_read_u32(np, "qcom,instance-id", &ts->instance);
	if (ret || ts->instance > INT_MAX - QMI_TS_MAX_NR)
		return -EINVAL;
	count = of_property_count_strings(np, "qcom,qmi-sensor-names");
	if (count <= 0 || count > QMI_TS_MAX_NR)
		return -EINVAL;
	for (i = 0; i < count; i++) {
		struct qmi_sensor *sensor;
		const char *name;
		int id;

		ret = of_property_read_string_index(np, "qcom,qmi-sensor-names", i, &name);
		if (ret || qmi_ts_find(ts, name))
			return -EINVAL;
		for (id = 0; id < QMI_TS_MAX_NR; id++)
			if (!strcmp(sensor_clients[id], name))
				break;
		if (id == QMI_TS_MAX_NR)
			return -EINVAL;

		sensor = devm_kzalloc(dev, sizeof(*sensor), GFP_KERNEL);
		if (!sensor)
			return -ENOMEM;
		sensor->ts = ts;
		sensor->id = id;
		sensor->temp = THERMAL_TEMP_INVALID;
		sensor->high = INT_MAX;
		sensor->low = -INT_MAX;
		mutex_init(&sensor->request_lock);
		init_completion(&sensor->sample);
		INIT_WORK(&sensor->notify, qmi_ts_notify);
		list_add_tail(&sensor->node, &ts->sensors);
	}

	ret = thermal_qmi_init(&ts->client, qmi_ts_svc_arrive,
			       TS_GET_SENSOR_LIST_RESP_MSG_V02_MAX_MSG_LEN, handlers);
	if (ret)
		return ret;
	list_add_tail(&ts->node, dev_get_drvdata(dev));
	return qmi_add_lookup(&ts->client.handle, TS_SERVICE_ID_V02,
			      TS_SERVICE_VERS_V02, ts->instance);
}

static int qmi_sens_device_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct list_head *instances;

	instances = devm_kzalloc(dev, sizeof(*instances), GFP_KERNEL);
	if (!instances)
		return -ENOMEM;
	INIT_LIST_HEAD(instances);
	platform_set_drvdata(pdev, instances);
	for_each_available_child_of_node_scoped(dev->of_node, child) {
		int ret = qmi_ts_probe(dev, child);

		if (ret) {
			qmi_sens_device_remove(pdev);
			return dev_err_probe(dev, ret, "cannot initialize %pOF\n", child);
		}
	}
	return list_empty(instances) ? -ENODEV : 0;
}

static const struct of_device_id qmi_sens_device_match[] = {
	{ .compatible = "qcom,qmi-sensors" },
	{}
};
MODULE_DEVICE_TABLE(of, qmi_sens_device_match);

static struct platform_driver qmi_sens_device_driver = {
	.probe = qmi_sens_device_probe,
	.remove = qmi_sens_device_remove,
	.driver = {
		.name = "qmi-therm-sensors-v2",
		.of_match_table = qmi_sens_device_match,
		.pm = pm_sleep_ptr(&qmi_ts_pm_ops),
	},
};
module_platform_driver(qmi_sens_device_driver);

MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("QTI QMI thermal sensor driver");
