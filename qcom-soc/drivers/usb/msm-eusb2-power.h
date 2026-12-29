/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef __MSM_EUSB2_POWER_H
#define __MSM_EUSB2_POWER_H

#include <linux/regulator/consumer.h>

struct msm_eusb2_supply {
	struct regulator *reg;
	bool loaded;
	bool configured;
	bool enabled;
};

static inline int msm_eusb2_supply_enable(struct msm_eusb2_supply *s, int load,
					  int min_uv, int max_uv)
{
	int ret;

	if (!s->loaded) {
		ret = regulator_set_load(s->reg, load);
		if (ret < 0)
			return ret;
		s->loaded = true;
	}

	if (!s->configured) {
		ret = regulator_set_voltage(s->reg, min_uv, max_uv);
		if (ret)
			return ret;
		s->configured = true;
	}

	if (!s->enabled) {
		ret = regulator_enable(s->reg);
		if (ret)
			return ret;
		s->enabled = true;
	}

	return 0;
}

static inline int msm_eusb2_supply_disable(struct msm_eusb2_supply *s, int idle_uv,
					   int max_uv)
{
	int ret;

	/* Drop the load before disable can consume the vote and then fail DRMS. */
	if (s->loaded) {
		ret = regulator_set_load(s->reg, 0);
		if (ret < 0)
			return ret;
		s->loaded = false;
	}

	if (s->enabled) {
		ret = regulator_disable(s->reg);
		if (ret)
			return ret;
		s->enabled = false;
	}

	if (s->configured) {
		ret = regulator_set_voltage(s->reg, idle_uv, max_uv);
		if (ret)
			return ret;
		s->configured = false;
	}

	return 0;
}

#endif
