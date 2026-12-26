// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) Qualcomm Technologies, Inc. and/or its subsidiaries.
 */

#include <linux/scmi_protocol.h>
#include <linux/qcom_scmi_vendor.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/init.h>
#include <linux/err.h>
#include <linux/errno.h>
#include <linux/platform_device.h>

static const char * const qcom_scmi_plat_names[NUM_QCOM_SCMI_PLATFORMS] = {
	[QCOM_PLAT_CPUCP]	= "CPUCP",
	[QCOM_PLAT_PDP0]	= "PDP0",
	[QCOM_PLAT_PDP1]	= "PDP1",
	[QCOM_PLAT_PDP2]	= "PDP2",
};

static struct scmi_device *qcom_scmi_devices[NUM_QCOM_SCMI_PLATFORMS];

struct scmi_device *platform_get_qcom_scmi_device(enum qcom_scmi_platforms plat)
{
	struct scmi_device *sdev;

	if ((unsigned int)plat >= NUM_QCOM_SCMI_PLATFORMS)
		return ERR_PTR(-EINVAL);

	/* Pair with the successful probe cmpxchg before using the handle. */
	sdev = smp_load_acquire(&qcom_scmi_devices[plat]);
	if (!sdev)
		return ERR_PTR(-EPROBE_DEFER);

	return sdev;
}
EXPORT_SYMBOL_GPL(platform_get_qcom_scmi_device);

struct scmi_device *get_qcom_scmi_device(void)
{
	return platform_get_qcom_scmi_device(QCOM_PLAT_CPUCP);
}
EXPORT_SYMBOL_GPL(get_qcom_scmi_device);

static int scmi_client_probe(struct scmi_device *sdev)
{
	struct scmi_handle *handle;
	int i;

	if (!sdev)
		return -ENODEV;

	handle = sdev->handle;
	if (!handle || !handle->version) {
		dev_err(&sdev->dev, "Error: qcom vendor scmi handle is missing\n");
		return -ENODEV;
	}

	for (i = 0; i < NUM_QCOM_SCMI_PLATFORMS; i++)
		if (!strcmp(qcom_scmi_plat_names[i], handle->version->sub_vendor_id))
			break;

	if (i == NUM_QCOM_SCMI_PLATFORMS) {
		dev_warn(&sdev->dev, "unknown SCMI platform, assuming CPUCP\n");
		i = QCOM_PLAT_CPUCP;
	}

	if (cmpxchg(&qcom_scmi_devices[i], NULL, sdev))
		return dev_err_probe(&sdev->dev, -EBUSY, "%s already registered\n",
				     qcom_scmi_plat_names[i]);
	return 0;
}

static void scmi_client_remove(struct scmi_device *sdev)
{
	int i;

	for (i = 0; i < NUM_QCOM_SCMI_PLATFORMS; i++)
		if (cmpxchg(&qcom_scmi_devices[i], sdev, NULL) == sdev)
			break;
}

static const struct scmi_device_id scmi_id_table[] = {
	{ .protocol_id = QCOM_SCMI_VENDOR_PROTOCOL, .name = "qcom_scmi_vendor_protocol" },
	{ },
};
MODULE_DEVICE_TABLE(scmi, scmi_id_table);

static struct scmi_driver qcom_scmi_client_drv = {
	.name		= "qcom-scmi-driver",
	.probe		= scmi_client_probe,
	.remove		= scmi_client_remove,
	.id_table	= scmi_id_table,
};
module_scmi_driver(qcom_scmi_client_drv);

MODULE_SOFTDEP("pre: qcom_scmi_vendor");
MODULE_DESCRIPTION("QCOM SCMI client driver");
MODULE_LICENSE("GPL");
