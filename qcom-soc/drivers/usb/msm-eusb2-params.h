/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef __MSM_EUSB2_PARAMS_H
#define __MSM_EUSB2_PARAMS_H

#include <linux/device.h>
#include <linux/of.h>
#include <linux/slab.h>

static inline int msm_eusb2_read_overrides(struct device *dev, const char *prop,
					   u32 **seq, int *count)
{
	int bytes, cells, ret;
	u32 *values;

	/* Counting bytes distinguishes an absent list from an incomplete pair. */
	bytes = of_property_count_u8_elems(dev->of_node, prop);
	if (bytes == -EINVAL || !bytes)
		return 0;
	if (bytes < 0)
		return bytes;
	if (bytes % (2 * sizeof(*values)))
		return -EINVAL;

	cells = bytes / sizeof(*values);
	values = devm_kcalloc(dev, cells, sizeof(*values), GFP_KERNEL);
	if (!values)
		return -ENOMEM;

	ret = of_property_read_variable_u32_array(dev->of_node, prop, values, cells, cells);
	if (ret < 0)
		return ret;

	*seq = values;
	*count = cells;

	return 0;
}

#endif
