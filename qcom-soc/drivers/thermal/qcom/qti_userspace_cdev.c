// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2021, The Linux Foundation. All rights reserved.
 * Copyright (c) 2021-2023, Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/module.h>
#include <linux/of.h>
#include <linux/platform_device.h>
#include <linux/slab.h>
#include <linux/thermal.h>

/* Keep the vendor cooling levels visible to display userspace. */
/* https://github.com/OnePlusOSS/android_kernel_oneplus_sm8750/blob/5e9ee92883e72901c014bf9f39bcfac27242a6a2/drivers/thermal/qcom/qti_userspace_cdev.c */
struct userspace_cdev {
	u32 max_level;
	u32 cur_level;
};

static int userspace_get_max_state(struct thermal_cooling_device *cdev, unsigned long *state)
{
	struct userspace_cdev *data = cdev->devdata;

	*state = data->max_level;
	return 0;
}

static int userspace_get_cur_state(struct thermal_cooling_device *cdev, unsigned long *state)
{
	struct userspace_cdev *data = cdev->devdata;

	*state = READ_ONCE(data->cur_level);
	return 0;
}

static int userspace_set_cur_state(struct thermal_cooling_device *cdev, unsigned long state)
{
	struct userspace_cdev *data = cdev->devdata;

	if (state > data->max_level)
		return -EINVAL;

	WRITE_ONCE(data->cur_level, state);
	return 0;
}

static const struct thermal_cooling_device_ops userspace_cdev_ops = {
	.get_max_state = userspace_get_max_state,
	.get_cur_state = userspace_get_cur_state,
	.set_cur_state = userspace_set_cur_state,
};

static int userspace_device_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	bool found = false;

	for_each_available_child_of_node_scoped(dev->of_node, child) {
		struct thermal_cooling_device *cdev;
		struct userspace_cdev *data;
		int ret;

		data = devm_kzalloc(dev, sizeof(*data), GFP_KERNEL);
		if (!data)
			return -ENOMEM;

		ret = of_property_read_u32(child, "qcom,max-level", &data->max_level);
		if (ret || !data->max_level)
			return dev_err_probe(dev, ret ?: -EINVAL, "bad level for %pOF\n", child);

		cdev = devm_thermal_of_child_cooling_device_register(dev, child, child->name,
								     data, &userspace_cdev_ops);
		if (IS_ERR(cdev))
			return dev_err_probe(dev, PTR_ERR(cdev), "cannot register %pOF\n", child);
		found = true;
	}

	return found ? 0 : -ENODEV;
}

static const struct of_device_id userspace_device_match[] = {
	{ .compatible = "qcom,userspace-cooling-devices" },
	{}
};
MODULE_DEVICE_TABLE(of, userspace_device_match);

static struct platform_driver userspace_cdev_driver = {
	.probe = userspace_device_probe,
	.driver = {
		.name = "userspace-cdev",
		.of_match_table = userspace_device_match,
	},
};
module_platform_driver(userspace_cdev_driver);

MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("Qualcomm userspace cooling devices");
