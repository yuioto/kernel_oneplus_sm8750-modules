/* Copyright (c) 2011-2017, 2019-2021 The Linux Foundation. All rights reserved.
 * Copyright (c) 2018, Linaro Limited
 * Copyright (c) 2022-2024 Qualcomm Innovation Center, Inc. All rights reserved.
 *
 * This program is free software; you can redistribute it and/or modify
 * it under the terms of the GNU General Public License version 2 and
 * only version 2 as published by the Free Software Foundation.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 */

#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/device.h>
#include <linux/spinlock.h>
#include <linux/xarray.h>
#include <linux/srcu.h>
#include <linux/slab.h>
#include <linux/of_device.h>
#include <ipc/gpr-lite.h>
#include <linux/rpmsg.h>
#include <linux/of.h>

#include <soc/snd_event.h>
#include <dsp/audio_notifier.h>

#if IS_ENABLED(CONFIG_OPLUS_FEATURE_MM_FEEDBACK)
#include "feedback/oplus_audio_kernel_fb.h"
#ifdef dev_err_ratelimited
#undef dev_err_ratelimited
#define dev_err_ratelimited dev_err_ratelimited_fb_delay_no_dm
#endif
#endif /*CONFIG_OPLUS_FEATURE_MM_FEEDBACK*/

#define APM_EVENT_MODULE_TO_CLIENT	0x03001000
#define WAKELOCK_TIMEOUT 200

struct gpr {
	struct rpmsg_endpoint *ch;
	struct device *dev;
	spinlock_t gpr_lock;
	bool is_initial_boot;

	struct xarray services;
	u32 dest_domain_id;
	struct notifier_block service_nb;
	char *notifier_name;
	struct wakeup_source *wsource;
};

static struct gpr_q6 q6;
DEFINE_STATIC_SRCU(gpr_rx_srcu);
static unsigned long gpr_domains;

enum gpr_subsys_state gpr_get_q6_state(void)
{
	return atomic_read(&q6.q6_state);
}
EXPORT_SYMBOL(gpr_get_q6_state);

enum gpr_subsys_state gpr_get_modem_state(void)
{
	return atomic_read(&q6.modem_state);
}
EXPORT_SYMBOL(gpr_get_modem_state);


/**
 * gpr_send_pkt() - Send a gpr message from gpr device
 *
 * @adev: Pointer to previously registered gpr device.
 * @pkt: Pointer to gpr packet to send
 *
 * Return: packet size on success or a negative error code.
 */
int gpr_send_pkt(struct gpr_device *adev, struct gpr_pkt *pkt)
{
	struct gpr *gpr;
	struct gpr_hdr *hdr;
	unsigned long flags;
	uint32_t pkt_size;
	int ret;

	if (!adev || !adev->dev.parent || !pkt)
		return -EINVAL;

	hdr = &pkt->hdr;
	pkt_size = GPR_PKT_GET_PACKET_BYTE_SIZE(hdr->header);
	if (GPR_PKT_GET_HEADER_BYTE_SIZE(hdr->header) < GPR_HDR_SIZE ||
	    GPR_PKT_GET_HEADER_BYTE_SIZE(hdr->header) > pkt_size)
		return -EINVAL;

	guard(srcu)(&gpr_rx_srcu);
	gpr = dev_get_drvdata(adev->dev.parent);

	if (!gpr || xa_load(&gpr->services, adev->svc_id) != adev)
		return -ENODEV;

	if ((adev->domain_id == GPR_DOMAIN_ADSP) &&
	    (gpr_get_q6_state() != GPR_SUBSYS_LOADED)) {
#if IS_ENABLED(CONFIG_OPLUS_FEATURE_MM_FEEDBACK)
		dev_err_ratelimited_not_fb(gpr->dev, "%s: Still Dsp is not Up\n", __func__);
#else /* CONFIG_OPLUS_FEATURE_MM_FEEDBACK */
		dev_err_ratelimited(gpr->dev, "%s: Still Dsp is not Up\n", __func__);
#endif /* CONFIG_OPLUS_FEATURE_MM_FEEDBACK */
		return -ENETRESET;
	} else if ((adev->domain_id == GPR_DOMAIN_MODEM) &&
		   (gpr_get_modem_state() == GPR_SUBSYS_DOWN)) {
#if IS_ENABLED(CONFIG_OPLUS_FEATURE_MM_FEEDBACK)
		dev_err_ratelimited_not_fb(gpr->dev, "%s: Still Modem is not Up\n", __func__);
#else /* CONFIG_OPLUS_FEATURE_MM_FEEDBACK */
		dev_err_ratelimited(gpr->dev, "%s: Still Modem is not Up\n", __func__);
#endif /* CONFIG_OPLUS_FEATURE_MM_FEEDBACK */
		return -ENETRESET;
	}

	spin_lock_irqsave(&adev->lock, flags);

	hdr->dst_domain_id = adev->domain_id;

	dev_dbg(gpr->dev, "SVC_ID %d %s packet size %d\n",
		adev->svc_id, __func__, pkt_size);
	ret = rpmsg_trysend(gpr->ch, pkt, pkt_size);
	spin_unlock_irqrestore(&adev->lock, flags);

	return ret ? ret : (int)pkt_size;
}
EXPORT_SYMBOL_GPL(gpr_send_pkt);

 /**
  * gpr_set_modem_state - Update modem load status.
  *
  * @state: State to update modem load status
  *
 */
void gpr_set_modem_state(enum gpr_subsys_state state)
{
	atomic_set(&q6.modem_state, state);
}
EXPORT_SYMBOL(gpr_set_modem_state);


int gpr_set_q6_state(enum gpr_subsys_state state)
{
	if (state < GPR_SUBSYS_DOWN || state > GPR_SUBSYS_LOADED)
		return -EINVAL;
	atomic_set(&q6.q6_state, state);
	return 0;
}
EXPORT_SYMBOL(gpr_set_q6_state);

static void gpr_ssr_disable(struct device *dev, void *data)
{
	gpr_set_q6_state(GPR_SUBSYS_DOWN);
}

static const struct snd_event_ops gpr_ssr_ops = {
	.disable = gpr_ssr_disable,
};

static int gpr_notifier_service_cb(struct notifier_block *this,
				   unsigned long opcode, void *data)
{
	struct gpr *gpr = container_of(this, struct gpr, service_nb);
	bool up = opcode == AUDIO_NOTIFIER_SERVICE_UP;

	if (!data || (!up && opcode != AUDIO_NOTIFIER_SERVICE_DOWN))
		return NOTIFY_OK;

	spin_lock(&gpr->gpr_lock);
	if (!up && gpr->is_initial_boot) {
		spin_unlock(&gpr->gpr_lock);
		return NOTIFY_OK;
	}
	gpr->is_initial_boot = false;
	spin_unlock(&gpr->gpr_lock);

	if (gpr->dest_domain_id == GPR_DOMAIN_MODEM) {
		gpr_set_modem_state(up ? GPR_SUBSYS_LOADED : GPR_SUBSYS_DOWN);
	} else {
		gpr_set_q6_state(up ? GPR_SUBSYS_LOADED : GPR_SUBSYS_DOWN);
		snd_event_notify(gpr->dev, up ? SND_EVENT_UP : SND_EVENT_DOWN);
	}
	return NOTIFY_OK;
}

static void gpr_dev_release(struct device *dev)
{
	struct gpr_device *adev = to_gpr_device(dev);

	of_node_put(dev->of_node);
	kfree(adev);
}

static int gpr_callback(struct rpmsg_device *rpdev, void *buf,
				  int len, void *priv, u32 addr)
{
	struct gpr *gpr;
	struct gpr_device *svc;
	struct gpr_driver *adrv = NULL;
	struct gpr_hdr *hdr = buf;
	u32 hdr_size, pkt_size;

	guard(srcu)(&gpr_rx_srcu);
	gpr = dev_get_drvdata(&rpdev->dev);
	if (!gpr || !buf || len < 0)
		return -EINVAL;
	if (len < GPR_HDR_SIZE) {
		dev_err_ratelimited(gpr->dev, "GPR: Improper gpr pkt received:%p %d\n",
			buf, len);
		return -EINVAL;
	}

	hdr_size = GPR_PKT_GET_HEADER_BYTE_SIZE(hdr->header);
	if (hdr_size < GPR_HDR_SIZE) {
		dev_err_ratelimited(gpr->dev, "GPR: Wrong hdr size:%d\n", hdr_size);
		return -EINVAL;
	}

	pkt_size = GPR_PKT_GET_PACKET_BYTE_SIZE(hdr->header);
	dev_dbg(gpr->dev,"Header %x", hdr->header);

	if (pkt_size < hdr_size || pkt_size != len) {
		dev_err_ratelimited(gpr->dev, "GPR: Wrong packet size\n");
		return -EINVAL;
	}

	dev_dbg(gpr->dev, "%s: dst_port %x hdr_size %d pkt_size %d\n",
	__func__ , hdr->dst_port, hdr_size, pkt_size);

	svc = xa_load(&gpr->services, lower_16_bits(hdr->dst_port));
	if (!svc)
		svc = xa_load(&gpr->services, GPR_SVC_MAX);
	if (svc && svc->dev.driver)
		adrv = to_gpr_driver(svc->dev.driver);
	if (!adrv || !adrv->callback)
		return -EINVAL;

	if (hdr->opcode == APM_EVENT_MODULE_TO_CLIENT)
		pm_wakeup_ws_event(gpr->wsource, WAKELOCK_TIMEOUT, true);
	adrv->callback(svc, buf);
	return 0;
}

static int gpr_device_match(struct device *dev, const struct device_driver *drv)
{
	struct gpr_device *adev = to_gpr_device(dev);
	struct gpr_driver *adrv = to_gpr_driver(drv);
	const struct gpr_device_id *id = adrv->id_table;

	/* Attempt an OF style match first */
	if (of_driver_match_device(dev, drv))
		return 1;

	if (!id)
		return 0;

	while (id->domain_id != 0 || id->svc_id != 0) {
		if (id->domain_id == adev->domain_id &&
		    id->svc_id == adev->svc_id)
			return 1;
		id++;
	}

	return 0;
}

static int gpr_device_probe(struct device *dev)
{
	struct gpr_device *adev = to_gpr_device(dev);
	struct gpr_driver *adrv = to_gpr_driver(dev->driver);
	struct gpr *gpr = dev_get_drvdata(dev->parent);
	int ret;

	if (!adrv->probe || !adrv->callback || !gpr)
		return -EINVAL;

	/* Reserve the service number without exposing a partially bound driver. */
	ret = xa_insert(&gpr->services, adev->svc_id, NULL, GFP_KERNEL);
	if (ret)
		return ret;

	ret = adrv->probe(adev);
	if (!ret) {
		ret = xa_err(xa_store(&gpr->services, adev->svc_id, adev, GFP_KERNEL));
		if (ret && adrv->remove)
			adrv->remove(adev);
	}
	if (ret)
		xa_erase(&gpr->services, adev->svc_id);
	return ret;
}

static void gpr_device_remove(struct device *dev)
{
	struct gpr_device *adev = to_gpr_device(dev);
	struct gpr_driver *adrv = to_gpr_driver(dev->driver);
	struct gpr *gpr = dev_get_drvdata(dev->parent);

	xa_erase(&gpr->services, adev->svc_id);
	synchronize_srcu(&gpr_rx_srcu);
	if (adrv->remove)
		adrv->remove(adev);
}

static int gpr_uevent(const struct device *dev, struct kobj_uevent_env *env)
{
	struct gpr_device *adev = to_gpr_device(dev);
	int ret;

	ret = of_device_uevent_modalias(dev, env);
	if (ret != -ENODEV)
		return ret;

	return add_uevent_var(env, "MODALIAS=gpr:%s", adev->name);
}

struct bus_type gprbus = {
	.name		= "gprbus",
	.match		= gpr_device_match,
	.probe		= gpr_device_probe,
	.uevent		= gpr_uevent,
	.remove		= gpr_device_remove,
};
EXPORT_SYMBOL_GPL(gprbus);

static int gpr_add_device(struct device *dev, struct device_node *np,
			  const struct gpr_device_id *id)
{
	struct gpr_device *adev;
	int ret;

	if (id->svc_id > U16_MAX)
		return -EINVAL;
	adev = kzalloc_obj(*adev);
	if (!adev)
		return -ENOMEM;

	spin_lock_init(&adev->lock);

	adev->svc_id = id->svc_id;
	adev->domain_id = id->domain_id;
	adev->version = id->svc_version;
	if (np)
		strscpy(adev->name, np->name, GPR_NAME_SIZE);
	else
		strscpy(adev->name, id->name, GPR_NAME_SIZE);

	device_initialize(&adev->dev);
	adev->dev.bus = &gprbus;
	adev->dev.parent = dev;
	adev->dev.of_node = of_node_get(np);
	adev->dev.release = gpr_dev_release;
	ret = dev_set_name(&adev->dev, "gprsvc:%s:%x:%x", adev->name,
			   id->domain_id, id->svc_id);
	if (!ret)
		ret = device_add(&adev->dev);
	if (ret)
		put_device(&adev->dev);
	return ret;
}

static int of_register_gpr_devices(struct device *dev)
{
	struct gpr *gpr = dev_get_drvdata(dev);
	int ret;

	for_each_available_child_of_node_scoped(dev->of_node, node) {
		struct gpr_device_id id = { .domain_id = gpr->dest_domain_id };

		ret = of_property_read_u32(node, "reg", &id.svc_id);
		if (ret)
			return ret;

		ret = gpr_add_device(dev, node, &id);
		if (ret)
			return ret;
	}
	return 0;
}

static int gpr_remove_device(struct device *dev, void *unused)
{
	device_unregister(dev);
	return 0;
}

static void gpr_release_link(struct gpr *gpr)
{
	struct device *dev = gpr->dev;

	device_for_each_child(dev, NULL, gpr_remove_device);
	dev_set_drvdata(dev, NULL);
	synchronize_srcu(&gpr_rx_srcu);
	xa_destroy(&gpr->services);
	wakeup_source_unregister(gpr->wsource);
	clear_bit(gpr->dest_domain_id, &gpr_domains);
}

static int gpr_probe(struct rpmsg_device *rpdev)
{
	struct device *dev = &rpdev->dev;
	struct gpr *gpr;
	int domain, ret;

	if (!audio_notifier_probe_status())
		return -EPROBE_DEFER;

	gpr = devm_kzalloc(dev, sizeof(*gpr), GFP_KERNEL);
	if (!gpr)
		return -ENOMEM;

	ret = of_property_read_u32(dev->of_node, "reg", &gpr->dest_domain_id);
	if (ret)
		return ret;

	switch (gpr->dest_domain_id) {
	case GPR_DOMAIN_ADSP:
		gpr->notifier_name = "gpr_adsp";
		domain = AUDIO_NOTIFIER_ADSP_DOMAIN;
		break;
	case GPR_DOMAIN_MODEM:
		gpr->notifier_name = "gpr_modem";
		domain = AUDIO_NOTIFIER_MODEM_DOMAIN;
		break;
	default:
		return -EINVAL;
	}

	if (test_and_set_bit(gpr->dest_domain_id, &gpr_domains))
		return -EBUSY;

	gpr->wsource = wakeup_source_register(dev, "audio-gpr");
	if (!gpr->wsource) {
		clear_bit(gpr->dest_domain_id, &gpr_domains);
		return -ENOMEM;
	}

	gpr->ch = rpdev->ept;
	gpr->dev = dev;
	gpr->service_nb.notifier_call = gpr_notifier_service_cb;
	gpr->is_initial_boot = true;
	spin_lock_init(&gpr->gpr_lock);
	xa_init(&gpr->services);
	dev_set_drvdata(dev, gpr);

	if (gpr->dest_domain_id == GPR_DOMAIN_ADSP) {
		ret = snd_event_client_register(dev, &gpr_ssr_ops, NULL);
		if (ret)
			goto release;
	}

	ret = of_register_gpr_devices(dev);
	if (ret)
		goto deregister;

	ret = audio_notifier_register(gpr->notifier_name, domain, &gpr->service_nb);
	if (!ret)
		return 0;

deregister:
	if (gpr->dest_domain_id == GPR_DOMAIN_ADSP)
		snd_event_client_deregister(dev);
release:
	gpr_release_link(gpr);
	return ret;
}

static void gpr_remove(struct rpmsg_device *rpdev)
{
	struct gpr *gpr = dev_get_drvdata(&rpdev->dev);

	audio_notifier_deregister(gpr->notifier_name);
	if (gpr->dest_domain_id == GPR_DOMAIN_ADSP) {
		gpr_set_q6_state(GPR_SUBSYS_DOWN);
		snd_event_client_deregister(gpr->dev);
	} else {
		gpr_set_modem_state(GPR_SUBSYS_DOWN);
	}
	gpr_release_link(gpr);
}

/*
 * __gpr_driver_register() - Client driver registration with gprbus
 *
 * @drv:Client driver to be associated with client-device.
 * @owner: owning module/driver
 *
 * This API will register the client driver with the gprbus
 * It is called from the driver's module-init function.
 */
int __gpr_driver_register(struct gpr_driver *drv, struct module *owner)
{
	drv->driver.bus = &gprbus;
	drv->driver.owner = owner;

	return driver_register(&drv->driver);
}
EXPORT_SYMBOL_GPL(__gpr_driver_register);

/*
 * gpr_driver_unregister() - Undo effect of gpr_driver_register
 *
 * @drv: Client driver to be unregistered
 */
void gpr_driver_unregister(struct gpr_driver *drv)
{
	driver_unregister(&drv->driver);
}
EXPORT_SYMBOL_GPL(gpr_driver_unregister);

static const struct of_device_id gpr_of_match[] = {
	{ .compatible = "qcom,gpr"},
	{}
};
MODULE_DEVICE_TABLE(of, gpr_of_match);

static struct rpmsg_driver gpr_driver = {
	.probe = gpr_probe,
	.remove = gpr_remove,
	.callback = gpr_callback,
	.drv = {
		.name = "qcom,gpr",
		.of_match_table = gpr_of_match,
	},
};

static int __init gpr_init(void)
{
	int ret;

	ret = bus_register(&gprbus);
	if (ret)
		return ret;

	ret = register_rpmsg_driver(&gpr_driver);
	if (ret)
		bus_unregister(&gprbus);
	return ret;
}

static void __exit gpr_exit(void)
{
	unregister_rpmsg_driver(&gpr_driver);
	bus_unregister(&gprbus);
}

subsys_initcall(gpr_init);
module_exit(gpr_exit);

MODULE_LICENSE("GPL v2");
MODULE_DESCRIPTION("QTI GPR Bus");
