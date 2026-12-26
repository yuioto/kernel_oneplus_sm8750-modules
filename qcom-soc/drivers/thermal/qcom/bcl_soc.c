// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2018-2021, The Linux Foundation. All rights reserved.
 * Copyright (c) 2021-2024, Qualcomm Innovation Center, Inc. All rights reserved.
 */

#define pr_fmt(fmt) "%s:%s " fmt, KBUILD_MODNAME, __func__

#include <linux/module.h>
#include <linux/workqueue.h>
#include <linux/kernel.h>
#include <linux/err.h>
#include <linux/of.h>
#include <linux/platform_device.h>
#include <linux/power_supply.h>
#include <linux/thermal.h>
#include "thermal_zone_internal.h"

#define BCL_DRIVER_NAME       "bcl_soc_peripheral"

struct bcl_device {
	struct notifier_block psy_nb;
	struct work_struct soc_eval_work;
	struct thermal_zone_device *tz_dev;
	struct thermal_zone_device_ops ops;
};

static int bcl_soc_get_trend(struct thermal_zone_device *tz,
			const struct thermal_trip *trip,
			enum thermal_trend *trend)
{
	int trip_temp = 0, trip_hyst = 0, temp;

	if (!tz || !trip)
		return -EINVAL;

	trip_temp = trip->temperature;
	trip_hyst = trip->hysteresis;
	temp = READ_ONCE(tz->temperature);

	if (temp >= trip_temp)
		*trend = THERMAL_TREND_RAISING;
	else if (!trip_hyst && temp < trip_temp)
		*trend = THERMAL_TREND_DROPPING;
	else if (temp <= (trip_temp - trip_hyst))
		*trend = THERMAL_TREND_DROPPING;
	else
		*trend = THERMAL_TREND_STABLE;

	return 0;
}

static int bcl_read_soc(struct thermal_zone_device *tz, int *val)
{
	union power_supply_propval capacity;
	struct power_supply *battery;
	int ret;

	/* Wait for a battery notification instead of reporting a full battery. */
	*val = THERMAL_TEMP_INVALID;
	battery = power_supply_get_by_name("battery");
	if (!battery)
		return 0;

	ret = power_supply_get_property(battery, POWER_SUPPLY_PROP_CAPACITY, &capacity);
	power_supply_put(battery);
	if (ret || capacity.intval < 0 || capacity.intval > 100)
		return 0;

	*val = 100 - capacity.intval;
	return 0;
}

static void bcl_evaluate_soc(struct work_struct *work)
{
	struct bcl_device *bcl = container_of(work, struct bcl_device, soc_eval_work);
	struct thermal_zone_device *tz = bcl->tz_dev;
	int depletion;

	if (READ_ONCE(tz->mode) != THERMAL_DEVICE_ENABLED)
		return;

	bcl_read_soc(tz, &depletion);
	if (depletion == THERMAL_TEMP_INVALID || depletion == READ_ONCE(tz->temperature))
		return;

	/* The core handles rising and falling trips, including hysteresis. */
	thermal_zone_device_update(tz, THERMAL_EVENT_UNSPECIFIED);
}

static int battery_supply_callback(struct notifier_block *nb,
				   unsigned long event, void *data)
{
	struct bcl_device *bcl = container_of(nb, struct bcl_device, psy_nb);
	struct power_supply *psy = data;

	if (event == PSY_EVENT_PROP_CHANGED && !strcmp(psy->desc->name, "battery"))
		schedule_work(&bcl->soc_eval_work);
	return NOTIFY_OK;
}

static void bcl_soc_remove(struct platform_device *pdev)
{
	struct bcl_device *bcl = platform_get_drvdata(pdev);

	power_supply_unreg_notifier(&bcl->psy_nb);
	cancel_work_sync(&bcl->soc_eval_work);
}

static int bcl_soc_probe(struct platform_device *pdev)
{
	struct bcl_device *bcl;
	int ret;

	bcl = devm_kzalloc(&pdev->dev, sizeof(*bcl), GFP_KERNEL);
	if (!bcl)
		return -ENOMEM;

	bcl->ops.get_temp = bcl_read_soc;
	bcl->ops.get_trend = bcl_soc_get_trend;
	bcl->ops.change_mode = qti_tz_change_mode;
	INIT_WORK(&bcl->soc_eval_work, bcl_evaluate_soc);
	bcl->psy_nb.notifier_call = battery_supply_callback;

	bcl->tz_dev = devm_thermal_of_zone_register(&pdev->dev, 0, bcl, &bcl->ops);
	if (IS_ERR(bcl->tz_dev))
		return dev_err_probe(&pdev->dev, PTR_ERR(bcl->tz_dev),
				     "Cannot register battery depletion zone\n");

	ret = power_supply_reg_notifier(&bcl->psy_nb);
	if (ret)
		return dev_err_probe(&pdev->dev, ret, "Cannot monitor battery changes\n");

	platform_set_drvdata(pdev, bcl);
	thermal_zone_device_update(bcl->tz_dev, THERMAL_DEVICE_UP);
	return 0;
}

static const struct of_device_id bcl_match[] = {
	{
		.compatible = "qcom,msm-bcl-soc",
	},
	{},
};
MODULE_DEVICE_TABLE(of, bcl_match);

static struct platform_driver bcl_driver = {
	.probe  = bcl_soc_probe,
	.remove = bcl_soc_remove,
	.driver = {
		.name           = BCL_DRIVER_NAME,
		.of_match_table = bcl_match,
	},
};

module_platform_driver(bcl_driver);
MODULE_LICENSE("GPL");
