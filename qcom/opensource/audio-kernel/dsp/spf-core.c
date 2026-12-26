/* Copyright (c) 2019-2021, The Linux Foundation. All rights reserved.
 * Copyright (c) 2022-2024, Qualcomm Innovation Center, Inc. All rights reserved.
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

#include <linux/slab.h>
#include <linux/wait.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/delay.h>
#include <linux/sched.h>
#include <linux/of.h>
#include <linux/of_platform.h>
#include <linux/jiffies.h>
#include <ipc/gpr-lite.h>
#include <dsp/spf-core.h>
#include <dsp/digital-cdc-rsc-mgr.h>
#include <linux/platform_device.h>
#include "audio-gpr.h"

#define Q6_READY_TIMEOUT_MS 1000
#define Q6_CLOSE_ALL_TIMEOUT_MS 5000
#define APM_CMD_GET_SPF_STATE 0x01001021
#define APM_CMD_CLOSE_ALL 0x01001013
#define APM_CMD_RSP_GET_SPF_STATE 0x02001007
#define APM_MODULE_INSTANCE_ID   0x00000001
#define GPR_SVC_ADSP_CORE 0x3
#define ADD_CHILD_DEVICES_APM_TIMEOUT_MS 300000

struct spf_core {
	struct device *dev;
	struct gpr_device *adev;
	struct delayed_work add_children;
	unsigned long deadline;
	unsigned int retry_ms;
	bool populated;
};

static DEFINE_MUTEX(spf_lock);
static struct spf_core *spf;
static struct audio_gpr_xfer spf_xfer = AUDIO_GPR_XFER_INIT(spf_xfer);

static int spf_core_callback(struct gpr_device *adev, void *data)
{
	const struct gpr_hdr *hdr = data;
	const u32 *payload = GPR_PKT_GET_PAYLOAD(u32, data);
	u32 len = GPR_PKT_GET_PAYLOAD_BYTE_SIZE(hdr->header);

	switch (hdr->opcode) {
	case GPR_IBASIC_RSP_RESULT:
		if (len < 2 * sizeof(*payload))
			return -EINVAL;
		audio_gpr_reply(&spf_xfer, hdr, payload[0], 0,
				payload[1] ? -EREMOTEIO : 0);
		break;
	case APM_CMD_RSP_GET_SPF_STATE:
		if (len < sizeof(*payload))
			return -EINVAL;
		audio_gpr_reply(&spf_xfer, hdr, APM_CMD_GET_SPF_STATE, 0, payload[0] == 1);
		break;
	}
	return 0;
}

static int spf_command(u32 opcode, unsigned long timeout)
{
	struct gpr_pkt pkt = {};

	lockdep_assert_held(&spf_lock);
	pkt.hdr.header = GPR_SET_FIELD(GPR_PKT_VERSION, GPR_PKT_VER) |
			 GPR_SET_FIELD(GPR_PKT_HEADER_SIZE, GPR_PKT_HEADER_WORD_SIZE_V) |
			 GPR_SET_FIELD(GPR_PKT_PACKET_SIZE, GPR_PKT_HEADER_BYTE_SIZE_V);
	pkt.hdr.dst_port = APM_MODULE_INSTANCE_ID;
	pkt.hdr.src_port = GPR_SVC_ADSP_CORE;
	pkt.hdr.dst_domain_id = GPR_IDS_DOMAIN_ID_ADSP_V;
	pkt.hdr.src_domain_id = GPR_IDS_DOMAIN_ID_APPS_V;
	pkt.hdr.opcode = opcode;
	return audio_gpr_send(&spf_xfer, spf->adev, &pkt, 0, timeout);
}

bool spf_core_is_apm_ready(int timeout_ms)
{
	unsigned long deadline = jiffies + msecs_to_jiffies(max(timeout_ms, 0));
	unsigned long remaining, now, timeout;

	for (;;) {
		scoped_guard(mutex, &spf_lock) {
			if (!spf || !spf->adev)
				return false;
			timeout = msecs_to_jiffies(Q6_READY_TIMEOUT_MS);
			if (timeout_ms > 0) {
				now = jiffies;
				if (time_after_eq(now, deadline))
					return false;
				timeout = min(timeout, deadline - now);
			}
			if (spf_command(APM_CMD_GET_SPF_STATE, timeout) == 1)
				return true;
		}
		now = jiffies;
		if (timeout_ms <= 0 || time_after_eq(now, deadline))
			return false;
		remaining = deadline - now;
		msleep(min(50U, jiffies_to_msecs(remaining)));
	}
}
EXPORT_SYMBOL_GPL(spf_core_is_apm_ready);

void spf_core_apm_close_all(void)
{
	int ret;

	guard(mutex)(&spf_lock);
	if (!spf || !spf->adev)
		return;

	/* Allow the DSP to finish a four-second graph open before unmapping. */
	ret = spf_command(APM_CMD_CLOSE_ALL, msecs_to_jiffies(Q6_CLOSE_ALL_TIMEOUT_MS));
	if (ret)
		dev_err_ratelimited(spf->dev, "APM close all failed: %d\n", ret);
}
EXPORT_SYMBOL_GPL(spf_core_apm_close_all);

static int spf_core_probe(struct gpr_device *adev)
{
	guard(mutex)(&spf_lock);
	if (!spf)
		return -EPROBE_DEFER;
	if (spf->adev)
		return -EBUSY;

	spf->adev = adev;
	if (!spf->populated) {
		spf->deadline = jiffies + msecs_to_jiffies(ADD_CHILD_DEVICES_APM_TIMEOUT_MS);
		spf->retry_ms = 50;
		mod_delayed_work(system_dfl_long_wq, &spf->add_children, 0);
	}
	return 0;
}

static int spf_core_exit(struct gpr_device *adev)
{
	audio_gpr_abort(&spf_xfer);
	guard(mutex)(&spf_lock);
	spf->adev = NULL;
	return 0;
}

static const struct of_device_id spf_core_device_id[]  = {
	{ .compatible = "qcom,spf_core" },
	{},
};
MODULE_DEVICE_TABLE(of, spf_core_device_id);

static struct gpr_driver qcom_spf_core_driver = {
	.probe = spf_core_probe,
	.remove = spf_core_exit,
	.callback = spf_core_callback,
	.driver = {
		.name = "qcom-spf_core",
		.of_match_table = of_match_ptr(spf_core_device_id),
	},
};

static void spf_core_add_child_devices(struct work_struct *work)
{
	struct spf_core *core = container_of(to_delayed_work(work), struct spf_core,
					     add_children);
	struct device *dev = core->dev;
	int ret;

	scoped_guard(mutex, &spf_lock) {
		if (core->populated || !core->adev)
			return;
		ret = spf_command(APM_CMD_GET_SPF_STATE, msecs_to_jiffies(Q6_READY_TIMEOUT_MS));
	}
	if (ret == 1) {
		ret = of_platform_populate(dev->of_node, NULL, NULL, dev);
		if (!ret) {
			guard(mutex)(&spf_lock);
			core->populated = true;
			return;
		}
		of_platform_depopulate(dev);
	}

	guard(mutex)(&spf_lock);
	if (!core->adev)
		return;
	if (time_after_eq(jiffies, core->deadline)) {
		dev_err(dev, "APM child enumeration timed out: %d\n", ret);
		return;
	}
	queue_delayed_work(system_dfl_long_wq, &core->add_children,
			   msecs_to_jiffies(core->retry_ms));
	core->retry_ms = min(2 * core->retry_ms, 1000U);
}

static void spf_core_cleanup(struct platform_device *pdev)
{
	cancel_delayed_work_sync(&spf->add_children);
	of_platform_depopulate(&pdev->dev);
	digital_cdc_rsc_mgr_exit();
	guard(mutex)(&spf_lock);
	spf = NULL;
}

static int spf_core_platform_driver_probe(struct platform_device *pdev)
{
	struct spf_core *core;
	int ret;

	core = devm_kzalloc(&pdev->dev, sizeof(*core), GFP_KERNEL);
	if (!core)
		return -ENOMEM;
	core->dev = &pdev->dev;
	INIT_DELAYED_WORK(&core->add_children, spf_core_add_child_devices);

	scoped_guard(mutex, &spf_lock) {
		if (spf)
			return -EBUSY;
		spf = core;
	}
	digital_cdc_rsc_mgr_init();
	ret = gpr_driver_register(&qcom_spf_core_driver);
	if (ret)
		spf_core_cleanup(pdev);
	return ret;
}

static void spf_core_platform_driver_remove(struct platform_device *pdev)
{
	gpr_driver_unregister(&qcom_spf_core_driver);
	spf_core_cleanup(pdev);
}

static const struct of_device_id spf_core_of_match[]  = {
	{ .compatible = "qcom,spf-core-platform", },
	{},
};

static struct platform_driver spf_core_driver = {
	.probe = spf_core_platform_driver_probe,
	.remove = spf_core_platform_driver_remove,
	.driver = {
		.name = "spf-core-platform",
		.owner = THIS_MODULE,
		.of_match_table = spf_core_of_match,
	}
};

module_platform_driver(spf_core_driver);

MODULE_DESCRIPTION("q6 core");
MODULE_LICENSE("GPL v2");
