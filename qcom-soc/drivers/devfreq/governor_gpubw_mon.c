// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2014-2021, The Linux Foundation. All rights reserved.
 * Copyright (c) 2022-2023 Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/devfreq.h>
#include <linux/math64.h>
#include <linux/overflow.h>
#include <linux/slab.h>

#include <linux/devfreq-governor.h>
#include <linux/soc/qcom/msm_adreno_devfreq.h>

#define MIN_BUSY                1000
#define LONG_FLOOR              50000
#define HIST                    5
#define TARGET                  80
#define CAP                     75
#define WAIT_THRESHOLD          10
/* AB vote is in multiple of BW_STEP Mega bytes */
#define BW_STEP                 50

static void _update_cutoff(struct devfreq_msm_adreno_tz_data *priv,
					unsigned int norm_max)
{
	int i;

	priv->bus.max = norm_max;
	for (i = 0; i < priv->bus.num; i++) {
		priv->bus.up[i] = (u64)priv->bus.p_up[i] * norm_max / 100;
		priv->bus.down[i] = (u64)priv->bus.p_down[i] * norm_max / 100;
	}
}

static ssize_t cur_ab_show(struct device *dev,
	struct device_attribute *attr,
	char *buf)
{
	struct devfreq *df = to_devfreq(dev);
	struct msm_busmon_extended_profile *bus_profile = container_of(
					(df->profile),
					struct msm_busmon_extended_profile,
					profile);

	return scnprintf(buf, PAGE_SIZE, "%lu\n", READ_ONCE(bus_profile->ab_mbytes));
}

static ssize_t sampling_interval_show(struct device *dev,
		struct device_attribute *attr, char *buf)
{
	struct devfreq *df = to_devfreq(dev);
	struct msm_busmon_extended_profile *bus_profile = container_of(
					(df->profile),
					struct msm_busmon_extended_profile,
					profile);

	return scnprintf(buf, PAGE_SIZE, "%u\n", READ_ONCE(bus_profile->sampling_ms));
}

static ssize_t sampling_interval_store(struct device *dev,
		struct device_attribute *attr,
		const char *buf, size_t count)
{
	struct devfreq *df = to_devfreq(dev);
	struct msm_busmon_extended_profile *bus_profile = container_of(
					(df->profile),
					struct msm_busmon_extended_profile,
					profile);
	u32 value;
	int ret;

	ret = kstrtou32(buf, 0, &value);
	if (ret)
		return ret;

	WRITE_ONCE(bus_profile->sampling_ms, value);

	return count;
}

static DEVICE_ATTR_RW(sampling_interval);
static DEVICE_ATTR_RO(cur_ab);

static const struct device_attribute *gpubw_attr_list[] = {
	&dev_attr_sampling_interval,
	&dev_attr_cur_ab,
	NULL
};

static u32 bus_percent(u64 activity, u64 total)
{
	if (!activity)
		return 0;
	if (activity >= total)
		return 100;

	return mul_u64_u64_div_u64(activity, 100, total);
}

static void reset_sample(struct devfreq_msm_adreno_tz_data *priv)
{
	priv->bus.total_time = 0;
	priv->bus.gpu_time = 0;
	priv->bus.ram_time = 0;
	priv->bus.ram_wait = 0;
}

static u32 generate_hint(struct devfreq_msm_adreno_tz_data *priv, int buslevel,
		unsigned long freq, unsigned long minfreq, u32 norm_max_cycles)
{
	int act_level;
	u64 cycles, norm_cycles;
	u32 wait_active_percent, gpu_percent;

	if (check_add_overflow(priv->bus.ram_time, priv->bus.ram_wait, &cycles))
		cycles = U64_MAX;
	norm_cycles = min_t(u64, div64_u64(cycles, priv->bus.total_time), U32_MAX);
	wait_active_percent = bus_percent(priv->bus.ram_wait, priv->bus.ram_time);
	gpu_percent = bus_percent(priv->bus.gpu_time, priv->bus.total_time);

	/*
	 * If there's a new high watermark, update the cutoffs and send the
	 * FAST hint, provided that we are using a floating watermark.
	 * Otherwise check the current value against the current
	 * cutoffs.
	 */
	if (norm_max_cycles > priv->bus.max && priv->bus.floating) {
		_update_cutoff(priv, norm_max_cycles);
		return BUSMON_FLAG_FAST_HINT;
	}

	/* Increase BW vote to avoid starving GPU for BW if required */
	if (priv->fast_bus_hint && minfreq == freq) {
		if (wait_active_percent > 95)
			return BUSMON_FLAG_SUPER_FAST_HINT;

		if (wait_active_percent > 80)
			return BUSMON_FLAG_FAST_HINT;
	}

	/* GPU votes for IB not AB so don't under vote the system */
	norm_cycles = (100 * norm_cycles) / TARGET;
	act_level = max_t(int, buslevel, 0);
	act_level = min_t(int, act_level, priv->bus.num - 1);

	if ((norm_cycles > priv->bus.up[act_level] ||
			wait_active_percent > WAIT_THRESHOLD) &&
			gpu_percent > CAP)
		return BUSMON_FLAG_FAST_HINT;

	if (norm_cycles < priv->bus.down[act_level] && buslevel)
		return BUSMON_FLAG_SLOW_HINT;

	return 0;
}

static int devfreq_gpubw_get_target(struct devfreq *df,
				unsigned long *freq)
{

	struct devfreq_msm_adreno_tz_data *priv = df->data;
	struct msm_busmon_extended_profile *bus_profile = container_of(
					(df->profile),
					struct msm_busmon_extended_profile,
					profile);
	struct devfreq_dev_status *stats = &df->last_status;
	struct xstats b = {0};
	int result;
	u32 norm_ab;
	void *saved = stats->private_data;
	/*
	 * Normalized AB should at max usage be the gpu_bimc frequency in MHz.
	 * Start with a reasonable value and let the system push it up to max.
	 */
	static u32 norm_ab_max = 300;

	if (priv == NULL)
		return 0;

	stats->private_data = &b;
	result = devfreq_update_stats(df);
	stats->private_data = saved;
	/* Return if devfreq is not enabled */
	if (result)
		return result;

	*freq = stats->current_frequency;

	priv->bus.total_time += stats->total_time;
	priv->bus.gpu_time += stats->busy_time;
	priv->bus.ram_time += b.ram_time;
	priv->bus.ram_wait += b.ram_wait;

	if (!priv->bus.total_time ||
	    priv->bus.total_time < READ_ONCE(bus_profile->sampling_ms))
		return result;

	norm_ab = min_t(u64, div64_u64(priv->bus.ram_time, priv->bus.total_time), U32_MAX);
	bus_profile->flag = generate_hint(priv, b.buslevel, *freq, b.gpu_minfreq, norm_ab);
	if (priv->bus.width) {
		u64 mb = mul_u64_u32_shr((u64)norm_ab * priv->bus.width, 1000000, 20);

		/* Keep the rounded MB/s vote representable in ICC units. */
		mb = min_t(u64, mb, rounddown(U32_MAX / 1000, BW_STEP));
		WRITE_ONCE(bus_profile->ab_mbytes, roundup(mb, BW_STEP));
	} else if (bus_profile->flag) {
		norm_ab_max = max(norm_ab_max, norm_ab);
		bus_profile->percent_ab = (u64)100 * norm_ab / norm_ab_max;
	}

	reset_sample(priv);
	return result;
}

static void gpubw_free_thresholds(struct devfreq_msm_adreno_tz_data *priv)
{
	kfree(priv->bus.up);
	kfree(priv->bus.down);
	kfree(priv->bus.p_up);
	kfree(priv->bus.p_down);
	priv->bus.up = NULL;
	priv->bus.down = NULL;
	priv->bus.p_up = NULL;
	priv->bus.p_down = NULL;
}

static int gpubw_start(struct devfreq *devfreq)
{
	struct devfreq_msm_adreno_tz_data *priv;

	struct msm_busmon_extended_profile *bus_profile = container_of(
					(devfreq->profile),
					struct msm_busmon_extended_profile,
					profile);
	u32 peak;
	int i, ret;

	devfreq->data = NULL;
	priv = bus_profile->private_data;
	if (!priv || priv->bus.num < 2 || !priv->bus.ib_kbps)
		return -EINVAL;
	peak = priv->bus.ib_kbps[priv->bus.num - 1];
	if (!peak)
		return -EINVAL;

	priv->bus.up = kcalloc(priv->bus.num, sizeof(*priv->bus.up), GFP_KERNEL);
	priv->bus.down = kcalloc(priv->bus.num, sizeof(*priv->bus.down), GFP_KERNEL);
	priv->bus.p_up = kcalloc(priv->bus.num, sizeof(*priv->bus.p_up), GFP_KERNEL);
	priv->bus.p_down = kcalloc(priv->bus.num, sizeof(*priv->bus.p_down), GFP_KERNEL);
	if (!priv->bus.up || !priv->bus.down || !priv->bus.p_up || !priv->bus.p_down) {
		gpubw_free_thresholds(priv);
		return -ENOMEM;
	}

	for (i = 0; i < priv->bus.num; i++) {
		u32 percent = (u64)100 * priv->bus.ib_kbps[i] / peak;
		u32 margin = min_t(u32, HIST, percent / 3);

		/* Keep the return threshold below the upshift even at 4% of peak. */
		priv->bus.p_up[i] = percent - margin;
		if (i + 1 < priv->bus.num)
			priv->bus.p_down[i + 1] = percent - 2 * margin;
	}
	priv->bus.p_up[priv->bus.num - 1] = 100;
	_update_cutoff(priv, priv->bus.max);
	reset_sample(priv);
	bus_profile->flag = 0;
	bus_profile->ab_mbytes = 0;
	bus_profile->percent_ab = 0;
	bus_profile->sampling_ms = LONG_FLOOR;

	for (i = 0; gpubw_attr_list[i]; i++) {
		ret = device_create_file(&devfreq->dev, gpubw_attr_list[i]);
		if (ret)
			goto remove_files;
	}

	devfreq->data = priv;
	return 0;

remove_files:
	while (i--)
		device_remove_file(&devfreq->dev, gpubw_attr_list[i]);
	gpubw_free_thresholds(priv);
	return ret;
}

static int gpubw_stop(struct devfreq *devfreq)
{
	struct devfreq_msm_adreno_tz_data *priv = devfreq->data;
	int i;

	if (!priv)
		return 0;

	for (i = 0; gpubw_attr_list[i] != NULL; i++)
		device_remove_file(&devfreq->dev, gpubw_attr_list[i]);

	gpubw_free_thresholds(priv);
	devfreq->data = NULL;
	return 0;
}

static int devfreq_gpubw_event_handler(struct devfreq *devfreq,
				unsigned int event, void *data)
{
	int result = 0;

	if (strcmp(dev_name(devfreq->dev.parent), "kgsl-busmon"))
		return -EINVAL;

	mutex_lock(&devfreq->lock);
	switch (event) {
	case DEVFREQ_GOV_START:
		result = gpubw_start(devfreq);
		break;
	case DEVFREQ_GOV_STOP:
		result = gpubw_stop(devfreq);
		break;
	case DEVFREQ_GOV_RESUME:
		/* TODO ..... */
		/* ret = update_devfreq(devfreq); */
		break;
	case DEVFREQ_GOV_SUSPEND:
		{
			struct devfreq_msm_adreno_tz_data *priv = devfreq->data;

			if (priv)
				reset_sample(priv);
		}
		break;
	default:
		result = 0;
		break;
	}
	mutex_unlock(&devfreq->lock);
	return result;
}

static struct devfreq_governor devfreq_gpubw = {
	.name = "gpubw_mon",
	.get_target_freq = devfreq_gpubw_get_target,
	.event_handler = devfreq_gpubw_event_handler,
	.flags = DEVFREQ_GOV_FLAG_IMMUTABLE,
};

static int __init devfreq_gpubw_init(void)
{
	return devfreq_add_governor(&devfreq_gpubw);
}
subsys_initcall(devfreq_gpubw_init);

static void __exit devfreq_gpubw_exit(void)
{
	int ret;

	ret = devfreq_remove_governor(&devfreq_gpubw);
	if (ret)
		pr_err("%s: failed remove governor %d\n", __func__, ret);

}
module_exit(devfreq_gpubw_exit);

MODULE_DESCRIPTION("GPU bus bandwidth voting driver. Uses VBIF counters");
MODULE_LICENSE("GPL");
