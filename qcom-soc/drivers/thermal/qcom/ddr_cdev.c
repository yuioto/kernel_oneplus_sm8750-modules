// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2020-2021, The Linux Foundation. All rights reserved.
 * Copyright (c) 2021-2023, Qualcomm Innovation Center, Inc. All rights reserved.
 */
#include <linux/interconnect.h>
#include <linux/module.h>
#include <linux/of.h>
#include <linux/overflow.h>
#include <linux/platform_device.h>
#include <linux/slab.h>
#include <linux/thermal.h>

struct ddr_cdev {
	struct icc_path *path;
	u32 cur_state;
	u32 max_state;
	u32 peak_bw[];
};

static int ddr_set_cur_state(struct thermal_cooling_device *cdev, unsigned long state)
{
	struct ddr_cdev *data = cdev->devdata;
	int ret;

	if (state > data->max_state)
		return -EINVAL;
	if (state == READ_ONCE(data->cur_state))
		return 0;

	ret = icc_set_bw(data->path, 0, data->peak_bw[state]);
	if (!ret)
		WRITE_ONCE(data->cur_state, state);
	return ret;
}

static int ddr_get_cur_state(struct thermal_cooling_device *cdev, unsigned long *state)
{
	struct ddr_cdev *data = cdev->devdata;

	*state = READ_ONCE(data->cur_state);
	return 0;
}

static int ddr_get_max_state(struct thermal_cooling_device *cdev, unsigned long *state)
{
	struct ddr_cdev *data = cdev->devdata;

	*state = data->max_state;
	return 0;
}

static const struct thermal_cooling_device_ops ddr_cdev_ops = {
	.get_max_state = ddr_get_max_state,
	.get_cur_state = ddr_get_cur_state,
	.set_cur_state = ddr_set_cur_state,
};

static int ddr_cdev_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct device_node *np = dev->of_node;
	struct device_node *table __free(device_node) = NULL;
	const char *prop = "qcom,freq-table";
	struct thermal_cooling_device *cdev;
	struct ddr_cdev *data;
	int count, ret, i;
	u32 width, first;

	ret = of_property_read_u32(np, "qcom,bus-width", &width);
	if (ret || !width)
		return dev_err_probe(dev, ret ?: -EINVAL, "invalid DDR bus width\n");

	/* Sun references a shared frequency table, older boards use inline rates. */
	ret = of_property_read_u32(np, prop, &first);
	if (ret)
		return dev_err_probe(dev, ret, "missing DDR frequencies\n");
	count = of_property_count_u32_elems(np, prop);
	table = of_find_node_by_phandle(first);
	if (table) {
		if (count != 1 || !of_device_is_available(table))
			return dev_err_probe(dev, -EINVAL, "invalid DDR table reference\n");
		np = table;
		prop = "qcom,freq-tbl";
		count = of_property_count_u32_elems(np, prop);
	} else if (of_device_is_compatible(of_root, "qcom,sun")) {
		return dev_err_probe(dev, -EINVAL, "unresolved DDR frequency table\n");
	}
	if (count <= 0)
		return dev_err_probe(dev, -EINVAL, "invalid DDR frequency count\n");

	/* State zero releases the bandwidth vote. */
	data = devm_kzalloc(dev, struct_size(data, peak_bw, count + 1), GFP_KERNEL);
	if (!data)
		return -ENOMEM;
	data->max_state = count;
	ret = of_property_read_u32_array(np, prop, data->peak_bw + 1, count);
	if (ret)
		return dev_err_probe(dev, ret, "cannot read DDR frequencies\n");

	for (i = 1; i <= count; i++) {
		u32 freq = data->peak_bw[i];

		if (!freq || check_mul_overflow(freq, width, &data->peak_bw[i]))
			return dev_err_probe(dev, -ERANGE, "invalid DDR level %d\n", i);
	}

	data->path = devm_of_icc_get(dev, NULL);
	if (IS_ERR_OR_NULL(data->path))
		return dev_err_probe(dev, PTR_ERR(data->path) ?: -ENODEV, "no DDR path\n");
	ret = icc_set_bw(data->path, 0, 0);
	if (ret)
		return dev_err_probe(dev, ret, "cannot release DDR vote\n");

	cdev = devm_thermal_of_cooling_device_register(dev, 0, "ddr-cdev", data, &ddr_cdev_ops);
	if (IS_ERR(cdev))
		return dev_err_probe(dev, PTR_ERR(cdev), "cannot register DDR cooling\n");

	return 0;
}

static const struct of_device_id ddr_cdev_match[] = {
	{ .compatible = "qcom,ddr-cooling-device", },
	{},
};
MODULE_DEVICE_TABLE(of, ddr_cdev_match);

static struct platform_driver ddr_cdev_driver = {
	.probe		= ddr_cdev_probe,
	.driver		= {
		.name = KBUILD_MODNAME,
		.of_match_table = ddr_cdev_match,
	},
};
module_platform_driver(ddr_cdev_driver);

MODULE_DESCRIPTION("Qualcomm DDR bandwidth cooling device");
MODULE_LICENSE("GPL");
