/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef __QCOM_THERMAL_QMI_H
#define __QCOM_THERMAL_QMI_H

#include <linux/mutex.h>
#include <linux/net.h>
#include <linux/soc/qcom/qmi.h>
#include <linux/workqueue.h>

struct thermal_qmi_client {
	struct qmi_handle handle;
	struct mutex lock;
	struct qmi_service *server;
	struct delayed_work discover;
	u32 generation;
	unsigned int retries;
	bool stopping;
};

static inline u32 thermal_qmi_generation(struct thermal_qmi_client *client)
{
	guard(mutex)(&client->lock);
	return client->server ? client->generation : 0;
}

static int thermal_qmi_new_server(struct qmi_handle *handle, struct qmi_service *server)
{
	struct thermal_qmi_client *client = container_of(handle, struct thermal_qmi_client, handle);

	guard(mutex)(&client->lock);
	if (client->stopping)
		return -ESHUTDOWN;

	client->server = server;
	if (!++client->generation)
		client->generation++;
	client->retries = 0;
	mod_delayed_work(system_dfl_wq, &client->discover, 0);
	return 0;
}

static void thermal_qmi_del_server(struct qmi_handle *handle, struct qmi_service *server)
{
	struct thermal_qmi_client *client = container_of(handle, struct thermal_qmi_client, handle);

	guard(mutex)(&client->lock);
	if (client->server == server)
		client->server = NULL;
}

static const struct qmi_ops thermal_qmi_ops = {
	.new_server = thermal_qmi_new_server,
	.del_server = thermal_qmi_del_server,
};

static inline int thermal_qmi_init(struct thermal_qmi_client *client, work_func_t discover,
				   size_t size, const struct qmi_msg_handler *handlers)
{
	mutex_init(&client->lock);
	INIT_DELAYED_WORK(&client->discover, discover);
	return qmi_handle_init(&client->handle, size, &thermal_qmi_ops, handlers);
}

static inline void thermal_qmi_stop(struct thermal_qmi_client *client)
{
	scoped_guard(mutex, &client->lock) {
		client->stopping = true;
		client->server = NULL;
	}
	disable_delayed_work_sync(&client->discover);
}

static inline void thermal_qmi_synced(struct thermal_qmi_client *client, u32 generation)
{
	guard(mutex)(&client->lock);
	if (generation == client->generation)
		client->retries = 0;
}

static inline void thermal_qmi_retry(struct thermal_qmi_client *client, u32 generation)
{
	guard(mutex)(&client->lock);
	if (!client->server || generation != client->generation || client->retries >= 3)
		return;
	if (queue_delayed_work(system_dfl_wq, &client->discover,
			       msecs_to_jiffies(200U << client->retries)))
		client->retries++;
}

/* Never wait for a response under a lock needed by the QMI receive worker. */
static inline int thermal_qmi_request(struct thermal_qmi_client *client, u32 generation,
				      int msg, size_t size, const struct qmi_elem_info *req_ei,
				      const void *req, const struct qmi_elem_info *resp_ei,
				      void *resp, struct qmi_response_type_v01 *result)
{
	struct sockaddr_qrtr peer = { .sq_family = AF_QIPCRTR };
	struct qmi_txn txn;
	int ret;

	scoped_guard(mutex, &client->lock) {
		if (!client->server || client->generation != generation)
			return -ENETRESET;
		peer.sq_node = client->server->node;
		peer.sq_port = client->server->port;
	}

	ret = qmi_txn_init(&client->handle, &txn, resp_ei, resp);
	if (ret < 0)
		return ret;

	ret = qmi_send_request(&client->handle, &peer, &txn, msg, size, req_ei, req);
	if (ret < 0) {
		qmi_txn_cancel(&txn);
		return ret;
	}

	ret = qmi_txn_wait(&txn, msecs_to_jiffies(100));
	if (ret < 0)
		return ret;
	if (generation != thermal_qmi_generation(client))
		return -ENETRESET;
	return result->result == QMI_RESULT_SUCCESS_V01 ? 0 : -EREMOTEIO;
}

#endif
