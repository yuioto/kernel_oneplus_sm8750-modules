// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2016-2017, 2020-2021 The Linux Foundation. All rights reserved.
 * Copyright (c) 2022 Qualcomm Innovation Center, Inc. All rights reserved.
 * Copyright (c) 2023-2024 Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/init.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/err.h>
#include <linux/string.h>
#include <linux/delay.h>
#include <linux/platform_device.h>
#include <linux/of_device.h>
#include <linux/slab.h>
#include <linux/remoteproc.h>
#include <linux/remoteproc/qcom_rproc.h>
#include <dsp/audio_notifier.h>
#include "audio_ssr.h"
#include "audio_pdr.h"

/* Audio states internal to notifier. Client */
/* used states defined in audio_notifier.h */
/* for AUDIO_NOTIFIER_SERVICE_DOWN & UP */
#define NO_SERVICE -2
#define UNINIT_SERVICE -1

static bool service_early_down;
static struct rproc *audio_rproc;

/*
 * Used for each client registered with audio notifier
 */
struct client_data {
	struct list_head        list;
	/* Notifier block given by client */
	struct notifier_block   *nb;
	char                    client_name[20];
	int                     service;
	int                     domain;
};

/*
 * Used for each service and domain combination
 * Tracks information specific to the underlying
 * service.
 */
struct service_info {
	const char                      name[20];
	int                             domain_id;
	int                             state;
	void                            *handle;
	/* Hook registered to service */
	union {
		void (*cb)(int, char *, void *);
		struct notifier_block *nb;
	} hook;
	/* Used to determine when to register and deregister service */
	int                             num_of_clients;
	/* List of all clients registered to the service and domain */
	struct srcu_notifier_head       client_nb_list;
};

static int audio_notifier_ssr_adsp_cb(struct notifier_block *this,
				     unsigned long opcode, void *data);
static int audio_notifier_ssr_modem_cb(struct notifier_block *this,
				     unsigned long opcode, void *data);
static void audio_notifier_pdr_adsp_cb(int status, char *service_name, void *priv);

static struct notifier_block notifier_ssr_adsp_nb = {
	.notifier_call  = audio_notifier_ssr_adsp_cb,
	.priority = 0,
};

static struct notifier_block notifier_ssr_modem_nb = {
	.notifier_call  = audio_notifier_ssr_modem_cb,
	.priority = 0,
};

static struct service_info service_data[AUDIO_NOTIFIER_MAX_SERVICES]
				       [AUDIO_NOTIFIER_MAX_DOMAINS] = {

	{{
		.name = "SSR_ADSP",
		.domain_id = AUDIO_SSR_DOMAIN_ADSP,
		.state = AUDIO_NOTIFIER_SERVICE_DOWN,
		.hook.nb = &notifier_ssr_adsp_nb
	},
	{
		.name = "SSR_MODEM",
		.domain_id = AUDIO_SSR_DOMAIN_MODEM,
		.state = AUDIO_NOTIFIER_SERVICE_DOWN,
		.hook.nb = &notifier_ssr_modem_nb
	} },

	{{
		.name = "PDR_ADSP",
		.domain_id = AUDIO_PDR_DOMAIN_ADSP,
		.state = UNINIT_SERVICE,
		.hook.cb = &audio_notifier_pdr_adsp_cb
	},
	{	/* PDR MODEM service not enabled */
		.name = "INVALID",
		.state = NO_SERVICE,
		.hook.nb = NULL
	} }
};

/* Master list of all audio notifier clients */
static LIST_HEAD(client_list);
static DEFINE_MUTEX(client_lock);
static DEFINE_MUTEX(notifier_mutex);

static int audio_notifier_get_default_service(int domain)
{
	int service = NO_SERVICE;

	/* initial service to connect per domain */
	switch (domain) {
	case AUDIO_NOTIFIER_ADSP_DOMAIN:
		service = AUDIO_NOTIFIER_PDR_SERVICE;
		break;
	case AUDIO_NOTIFIER_MODEM_DOMAIN:
		service = AUDIO_NOTIFIER_SSR_SERVICE;
		break;
	}

	return service;
}

#ifdef CONFIG_MSM_QDSP6_PDR
static void audio_notifier_init_service(int service)
{
	int i;

	for (i = 0; i < AUDIO_NOTIFIER_MAX_DOMAINS; i++) {
		if (service_data[service][i].state == UNINIT_SERVICE)
			service_data[service][i].state =
				AUDIO_NOTIFIER_SERVICE_DOWN;
	}
}
#else
static void audio_notifier_init_service(int service)
{
	int i;

	for (i = 0; i < AUDIO_NOTIFIER_MAX_DOMAINS; i++)
		service_data[service][i].state = NO_SERVICE;
}
#endif

static int audio_notifier_reg_service(int service, int domain)
{
	void *handle;
	int ret = 0;
	struct rproc *rproc = audio_rproc;

	if (!rproc)
		return -EPROBE_DEFER;

	switch (service) {
	case AUDIO_NOTIFIER_SSR_SERVICE:
		handle = audio_ssr_register(rproc->name,
			service_data[service][domain].hook.nb);
		break;
	case AUDIO_NOTIFIER_PDR_SERVICE:
		handle = audio_pdr_service_register(
			service_data[service][domain].domain_id,
			service_data[service][domain].hook.cb);

		break;
	default:
		pr_err_ratelimited("%s: Invalid service %d\n",
			__func__, service);
		ret = -EINVAL;
		goto done;
	}
	if (IS_ERR_OR_NULL(handle)) {
		pr_err_ratelimited("%s: handle is incorrect for service %s\n",
			__func__, service_data[service][domain].name);
		ret = -EINVAL;
		goto done;
	}
	service_data[service][domain].handle = handle;

	pr_info("%s: service %s is in use\n",
		__func__, service_data[service][domain].name);
	pr_debug("%s: service %s has current state %d, handle 0x%pK\n",
		__func__, service_data[service][domain].name,
		service_data[service][domain].state,
		service_data[service][domain].handle);
done:
	return ret;
}

static int audio_notifier_dereg_service(int service, int domain)
{
	int ret;

	switch (service) {
	case AUDIO_NOTIFIER_SSR_SERVICE:
		ret = audio_ssr_deregister(
			service_data[service][domain].handle,
			service_data[service][domain].hook.nb);
		break;
	case AUDIO_NOTIFIER_PDR_SERVICE:
		ret = audio_pdr_service_deregister(
			service_data[service][domain].domain_id);
		break;
	default:
		pr_err_ratelimited("%s: Invalid service %d\n",
			__func__, service);
		ret = -EINVAL;
		goto done;
	}
	if (ret < 0) {
		pr_err_ratelimited("%s: deregister failed for service %s, ret %d\n",
			__func__, service_data[service][domain].name, ret);
		goto done;
	}

	pr_debug("%s: service %s with handle 0x%pK deregistered\n",
		__func__, service_data[service][domain].name,
		service_data[service][domain].handle);

	mutex_lock(&notifier_mutex);
	service_data[service][domain].state = AUDIO_NOTIFIER_SERVICE_DOWN;
	service_data[service][domain].handle = NULL;
	if (service == AUDIO_NOTIFIER_PDR_SERVICE)
		service_early_down = false;
	mutex_unlock(&notifier_mutex);
done:
	return ret;
}

static int audio_notifier_reg_client(struct client_data *client)
{
	int domain = client->domain;
	int service = audio_notifier_get_default_service(domain);
	struct audio_notifier_cb_data data;
	struct service_info *info;
	int ret = -EINVAL;

	for (; service >= 0; service--) {
		info = &service_data[service][domain];
		if (READ_ONCE(info->state) < 0)
			continue;

		if (!info->handle) {
			ret = audio_notifier_reg_service(service, domain);
			if (ret)
				continue;
		}

		mutex_lock(&notifier_mutex);
		ret = srcu_notifier_chain_register(&info->client_nb_list, client->nb);
		if (ret) {
			mutex_unlock(&notifier_mutex);
			if (!info->num_of_clients)
				audio_notifier_dereg_service(service, domain);
			return ret;
		}
		client->service = service;
		info->num_of_clients++;
		if (service == AUDIO_NOTIFIER_PDR_SERVICE) {
			data.service = service;
			data.domain = domain;
			client->nb->notifier_call(client->nb, info->state, &data);
		}
		mutex_unlock(&notifier_mutex);
		return 0;
	}
	return ret;
}

static int audio_notifier_dereg_client(struct client_data *client)
{
	struct service_info *info = &service_data[client->service][client->domain];
	int ret;

	ret = srcu_notifier_chain_unregister(&info->client_nb_list, client->nb);
	if (ret)
		return ret;

	/* Transport shutdown can wait for an in-flight notification. */
	if (!--info->num_of_clients)
		ret = audio_notifier_dereg_service(client->service, client->domain);
	list_del(&client->list);
	kfree(client);
	return ret;
}

static int audio_notifier_convert_opcode(unsigned long opcode,
					unsigned long *notifier_opcode)
{
	int ret = 0;

	switch (opcode) {
	case QCOM_SSR_BEFORE_SHUTDOWN:
	case SERVREG_SERVICE_STATE_EARLY_DOWN:
		*notifier_opcode = AUDIO_NOTIFIER_SERVICE_DOWN;
		if (opcode == SERVREG_SERVICE_STATE_EARLY_DOWN)
			service_early_down = true;
		break;
	case QCOM_SSR_AFTER_POWERUP:
	case SERVREG_SERVICE_STATE_UP:
		if (opcode == SERVREG_SERVICE_STATE_UP)
			service_early_down = false;
		*notifier_opcode = AUDIO_NOTIFIER_SERVICE_UP;
		break;
	case SERVREG_SERVICE_STATE_DOWN:
		if (!service_early_down)
			*notifier_opcode = AUDIO_NOTIFIER_SERVICE_DOWN;
		else {
			/* Reset service_early_down and nothing to do*/
			service_early_down = false;
			ret = -EINVAL;
			pr_info("%s: Early down aleady handled %d\n", __func__,
						service_early_down);
		}
		break;
	default:
		pr_debug("%s: Unused opcode 0x%lx\n", __func__, opcode);
		ret = -EINVAL;
	}

	return ret;
}

static int audio_notifier_service_cb(unsigned long opcode,
				    int service, int domain)
{
	int ret = 0;
	unsigned long notifier_opcode;
	struct audio_notifier_cb_data data;

	guard(mutex)(&notifier_mutex);
	if (audio_notifier_convert_opcode(opcode, &notifier_opcode) < 0)
		return NOTIFY_OK;

	data.service = service;
	data.domain = domain;

	pr_info("%s: service %s, opcode 0x%lx\n",
		__func__, service_data[service][domain].name, notifier_opcode);

	WRITE_ONCE(service_data[service][domain].state, notifier_opcode);

	ret = srcu_notifier_call_chain(&service_data[service][domain].
		client_nb_list, notifier_opcode, &data);
	if (ret < 0)
		pr_err_ratelimited("%s: srcu_notifier_call_chain returned %d, service %s, \
			opcode 0x%lx\n", __func__, ret, service_data[service][domain].name,
			notifier_opcode);


	return NOTIFY_OK;
}

static void audio_notifier_pdr_adsp_cb(int status, char *service_name, void *priv)
{
	audio_notifier_service_cb(status, AUDIO_NOTIFIER_PDR_SERVICE, AUDIO_NOTIFIER_ADSP_DOMAIN);
}

static int audio_notifier_ssr_adsp_cb(struct notifier_block *this,
				     unsigned long opcode, void *data)
{
	return audio_notifier_service_cb(opcode,
					AUDIO_NOTIFIER_SSR_SERVICE,
					AUDIO_NOTIFIER_ADSP_DOMAIN);
}

static int audio_notifier_ssr_modem_cb(struct notifier_block *this,
				      unsigned long opcode, void *data)
{
	return audio_notifier_service_cb(opcode,
					AUDIO_NOTIFIER_SSR_SERVICE,
					AUDIO_NOTIFIER_MODEM_DOMAIN);
}

int audio_notifier_deregister(char *client_name)
{
	struct client_data *client, *next;
	int ret = 0;

	if (!client_name)
		return -EINVAL;

	guard(mutex)(&client_lock);
	list_for_each_entry_safe(client, next, &client_list, list) {
		if (!strcmp(client_name, client->client_name)) {
			int err = audio_notifier_dereg_client(client);

			if (err)
				ret = err;
		}
	}
	return ret;
}
EXPORT_SYMBOL(audio_notifier_deregister);

int audio_notifier_register(char *client_name, int domain,
			    struct notifier_block *nb)
{
	struct client_data *client;
	int ret;

	if (!client_name || !nb || !nb->notifier_call ||
	    domain < 0 || domain >= AUDIO_NOTIFIER_MAX_DOMAINS)
		return -EINVAL;

	guard(mutex)(&client_lock);
	if (!audio_rproc)
		return -EPROBE_DEFER;
	list_for_each_entry(client, &client_list, list)
		if (client->nb == nb)
			return -EEXIST;

	client = kzalloc(sizeof(*client), GFP_KERNEL);
	if (!client)
		return -ENOMEM;
	if (strscpy(client->client_name, client_name, sizeof(client->client_name)) < 0) {
		kfree(client);
		return -ENAMETOOLONG;
	}
	client->nb = nb;
	client->domain = domain;
	ret = audio_notifier_reg_client(client);
	if (ret)
		kfree(client);
	else
		list_add_tail(&client->list, &client_list);
	return ret;
}
EXPORT_SYMBOL(audio_notifier_register);

bool audio_notifier_probe_status(void)
{
	return smp_load_acquire(&audio_rproc) != NULL;
}
EXPORT_SYMBOL(audio_notifier_probe_status);

static int audio_notify_probe(struct platform_device *pdev)
{
	struct rproc *rproc;
	u32 handle;
	int i, j, ret;

	ret = of_property_read_u32(pdev->dev.of_node, "qcom,rproc-handle", &handle);
	if (ret)
		return ret;

	guard(mutex)(&client_lock);
	if (audio_rproc)
		return -EBUSY;
	rproc = rproc_get_by_phandle(handle);
	if (!rproc)
		return -EPROBE_DEFER;

	audio_notifier_init_service(AUDIO_NOTIFIER_PDR_SERVICE);
	for (i = 0; i < AUDIO_NOTIFIER_MAX_SERVICES; i++)
		for (j = 0; j < AUDIO_NOTIFIER_MAX_DOMAINS; j++)
			srcu_init_notifier_head(&service_data[i][j].client_nb_list);

	smp_store_release(&audio_rproc, rproc);
	return 0;
}

static void audio_notify_remove(struct platform_device *pdev)
{
	struct client_data *client, *next;
	struct rproc *rproc;
	int i, j;

	guard(mutex)(&client_lock);
	rproc = audio_rproc;
	smp_store_release(&audio_rproc, NULL);
	list_for_each_entry_safe(client, next, &client_list, list)
		audio_notifier_dereg_client(client);

	for (i = 0; i < AUDIO_NOTIFIER_MAX_SERVICES; i++) {
		for (j = 0; j < AUDIO_NOTIFIER_MAX_DOMAINS; j++) {
			struct service_info *info = &service_data[i][j];

			if (info->handle)
				audio_notifier_dereg_service(i, j);
			srcu_cleanup_notifier_head(&info->client_nb_list);
		}
	}
	rproc_put(rproc);
}

static const struct of_device_id adsp_notify_dt_match[] = {
	{ .compatible = "qcom,adsp-notify" },
	{ }
};
MODULE_DEVICE_TABLE(of, adsp_notify_dt_match);

static struct platform_driver adsp_notify_driver = {
	.driver = {
		.name = "adsp-notify",
		.owner = THIS_MODULE,
		.of_match_table = adsp_notify_dt_match,
		.suppress_bind_attrs = true,
	},
	.probe = audio_notify_probe,
	.remove = audio_notify_remove,
};

static int __init audio_notifier_init(void)
{
	return platform_driver_register(&adsp_notify_driver);
}
module_init(audio_notifier_init);

static void __exit audio_notifier_exit(void)
{
	platform_driver_unregister(&adsp_notify_driver);
}
module_exit(audio_notifier_exit);

MODULE_SOFTDEP("pre: qcom_q6v5_pas");
MODULE_DESCRIPTION("Audio notifier driver");
MODULE_LICENSE("GPL v2");
