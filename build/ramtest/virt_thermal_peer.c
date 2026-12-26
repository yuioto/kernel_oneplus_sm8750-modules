// SPDX-License-Identifier: GPL-2.0-only
/* In-guest loopback provider for the diskless thermal test. */
#include <linux/module.h>
#include <linux/of.h>
#include <linux/slab.h>
#include <linux/soc/qcom/qmi.h>

#include "thermal_mitigation_device_service_v01.h"
#include "thermal_sensor_service_v02.h"

static struct qmi_handle tmd, ts;
static int level = -1;
static int temperature = 33750;
static int high = -1;
static int low = -1;
static int samples;
module_param(level, int, 0444);
module_param(temperature, int, 0444);
module_param(high, int, 0444);
module_param(low, int, 0444);
module_param(samples, int, 0444);

static void devices(struct qmi_handle *qmi, struct sockaddr_qrtr *sq, struct qmi_txn *txn,
		    const void *decoded)
{
	struct tmd_get_mitigation_device_list_resp_msg_v01 *resp __free(kfree) =
		kzalloc_obj(*resp);

	if (!resp)
		return;
	resp->mitigation_device_list_valid = true;
	resp->mitigation_device_list_len = 1;
	strscpy(resp->mitigation_device_list[0].mitigation_dev_id.mitigation_dev_id, "cdsp_sw");
	resp->mitigation_device_list[0].max_mitigation_level = 12;
	qmi_send_response(qmi, sq, txn, QMI_TMD_GET_MITIGATION_DEVICE_LIST_RESP_V01,
			  TMD_GET_MITIGATION_DEVICE_LIST_RESP_MSG_V01_MAX_MSG_LEN,
			  tmd_get_mitigation_device_list_resp_msg_v01_ei, resp);
}

static void set_level(struct qmi_handle *qmi, struct sockaddr_qrtr *sq, struct qmi_txn *txn,
		      const void *decoded)
{
	const struct tmd_set_mitigation_level_req_msg_v01 *req = decoded;
	struct tmd_set_mitigation_level_resp_msg_v01 resp = {};

	if (strcmp(req->mitigation_dev_id.mitigation_dev_id, "cdsp_sw") ||
	    req->mitigation_level > 12)
		resp.resp.result = QMI_RESULT_FAILURE_V01;
	else
		WRITE_ONCE(level, req->mitigation_level);

	qmi_send_response(qmi, sq, txn, QMI_TMD_SET_MITIGATION_LEVEL_RESP_V01,
			  TMD_SET_MITIGATION_LEVEL_RESP_MSG_V01_MAX_MSG_LEN,
			  tmd_set_mitigation_level_resp_msg_v01_ei, &resp);
}

static void count_sensors(struct qmi_handle *qmi, struct sockaddr_qrtr *sq,
			  struct qmi_txn *txn, const void *decoded)
{
	struct ts_get_total_num_of_sensors_resp_msg_v02 resp = { .total_num_sensors = 1 };

	qmi_send_response(qmi, sq, txn, QMI_TS_GET_TOTAL_NUM_OF_SENSORS_RESP_V02,
			  TS_GET_TOTAL_NUM_OF_SENSORS_RESP_MSG_V02_MAX_MSG_LEN,
			  ts_get_total_num_of_sensors_resp_msg_v02_ei, &resp);
}

static void sensors(struct qmi_handle *qmi, struct sockaddr_qrtr *sq, struct qmi_txn *txn,
		    const void *decoded)
{
	struct ts_get_sensor_list_resp_msg_v02 *resp __free(kfree) = kzalloc_obj(*resp);

	if (!resp)
		return;
	resp->sensor_list_valid = true;
	resp->sensor_list_len = 1;
	strscpy(resp->sensor_list[0].sensor_id, "sdr0_pa");
	qmi_send_response(qmi, sq, txn, QMI_TS_GET_SENSOR_LIST_RESP_V02,
			  TS_GET_SENSOR_LIST_RESP_MSG_V02_MAX_MSG_LEN,
			  ts_get_sensor_list_resp_msg_v02_ei, resp);
}

static void sample(struct qmi_handle *qmi, struct sockaddr_qrtr *sq, struct qmi_txn *txn,
		   const void *decoded)
{
	const struct ts_register_notification_temp_req_msg_v02 *req = decoded;
	struct ts_register_notification_temp_resp_msg_v02 resp = {};
	struct ts_temp_report_ind_msg_v02 report = {
		.sensor_id = req->sensor_id,
		.report_type = QMI_TS_TEMP_REPORT_CURRENT_TEMP_V02,
		.temp_valid = true,
		.temp = temperature,
		.seq_num_valid = req->seq_num_valid,
		.seq_num = req->seq_num,
	};

	if (strcmp(req->sensor_id.sensor_id, "sdr0_pa"))
		resp.resp.result = QMI_RESULT_FAILURE_V01;
	if (!req->send_current_temp_report) {
		WRITE_ONCE(high, req->temp_threshold_high_valid ? req->temp_threshold_high : INT_MAX);
		WRITE_ONCE(low, req->temp_threshold_low_valid ? req->temp_threshold_low : -INT_MAX);
	}
	qmi_send_response(qmi, sq, txn, QMI_TS_REGISTER_NOTIFICATION_TEMP_RESP_V02,
			  TS_REGISTER_NOTIFICATION_TEMP_RESP_MSG_V02_MAX_MSG_LEN,
			  ts_register_notification_temp_resp_msg_v02_ei, &resp);
	if (req->send_current_temp_report) {
		WRITE_ONCE(samples, samples + 1);
		qmi_send_indication(qmi, sq, QMI_TS_TEMP_REPORT_IND_V02,
				    TS_TEMP_REPORT_IND_MSG_V02_MAX_MSG_LEN,
				    ts_temp_report_ind_msg_v02_ei, &report);
	}
}

#define REQUEST(id, request, handler) {			\
	.type = QMI_REQUEST, .msg_id = (id),		\
	.ei = request##_ei, .decoded_size = sizeof(struct request), \
	.fn = (handler),				\
}

static const struct qmi_msg_handler tmd_handlers[] = {
	REQUEST(QMI_TMD_GET_MITIGATION_DEVICE_LIST_REQ_V01,
		tmd_get_mitigation_device_list_req_msg_v01, devices),
	REQUEST(QMI_TMD_SET_MITIGATION_LEVEL_REQ_V01, tmd_set_mitigation_level_req_msg_v01,
		set_level),
	{}
};

static const struct qmi_msg_handler ts_handlers[] = {
	REQUEST(QMI_TS_GET_TOTAL_NUM_OF_SENSORS_REQ_V02,
		ts_get_total_num_of_sensors_req_msg_v02, count_sensors),
	REQUEST(QMI_TS_GET_SENSOR_LIST_REQ_V02, ts_get_sensor_list_req_msg_v02, sensors),
	REQUEST(QMI_TS_REGISTER_NOTIFICATION_TEMP_REQ_V02,
		ts_register_notification_temp_req_msg_v02, sample),
	{}
};

static int __init peer_init(void)
{
	int ret;

	if (!of_machine_is_compatible("linux,dummy-virt") ||
	    !of_property_read_bool(of_root, "pkr110-thermal-test"))
		return -ENODEV;
	ret = qmi_handle_init(&tmd, TMD_SET_MITIGATION_LEVEL_REQ_MSG_V01_MAX_MSG_LEN,
			      NULL, tmd_handlers);
	if (ret)
		return ret;
	ret = qmi_handle_init(&ts, TS_REGISTER_NOTIFICATION_TEMP_REQ_MSG_V02_MAX_MSG_LEN,
			      NULL, ts_handlers);
	if (ret)
		goto release_tmd;
	ret = qmi_add_server(&tmd, TMD_SERVICE_ID_V01, TMD_SERVICE_VERS_V01, 0);
	if (!ret)
		ret = qmi_add_server(&ts, TS_SERVICE_ID_V02, TS_SERVICE_VERS_V02, 0);
	if (!ret)
		return 0;
	qmi_handle_release(&ts);
release_tmd:
	qmi_handle_release(&tmd);
	return ret;
}
module_init(peer_init);

static void __exit peer_exit(void)
{
	qmi_handle_release(&ts);
	qmi_handle_release(&tmd);
}
module_exit(peer_exit);

MODULE_DESCRIPTION("QEMU thermal loopback test provider");
MODULE_LICENSE("GPL");
