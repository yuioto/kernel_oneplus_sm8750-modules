// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2024, Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/cpufreq.h>
#include <linux/io.h>
#include <linux/mailbox_client.h>
#include <linux/module.h>
#include <linux/of.h>
#include <linux/platform_device.h>

struct qcom_cpufreq_thermal_domain {
	struct mbox_client cl;
	struct mbox_chan *ch;
	struct device *cpu_dev;
	cpumask_t cpus;

	struct device_attribute freq_limit_attr;
	unsigned long freq_limit;
};

static inline
struct qcom_cpufreq_thermal_domain *to_qcom_cpufreq_thermal_domain(struct mbox_client *cl)
{
	return container_of(cl, struct qcom_cpufreq_thermal_domain, cl);
}

static void qcom_cpufreq_thermal_rx(struct mbox_client *cl, void *msg)
{
	struct qcom_cpufreq_thermal_domain *domain = to_qcom_cpufreq_thermal_domain(cl);
	unsigned int cpu = cpumask_first(&domain->cpus);
	unsigned long throttled_freq;

	if (!msg)
		return;
	throttled_freq = *(u64 *)msg;

	dev_dbg(cl->dev, "cpu%u thermal limit: %lu\n", cpu, throttled_freq);

	WRITE_ONCE(domain->freq_limit, throttled_freq);

	arch_update_hw_pressure(&domain->cpus, throttled_freq);
}

static ssize_t dcvsh_freq_limit_show(struct device *dev,
				     struct device_attribute *attr, char *buf)
{
	struct qcom_cpufreq_thermal_domain *domain;

	domain = container_of(attr, struct qcom_cpufreq_thermal_domain, freq_limit_attr);

	return sysfs_emit(buf, "%lu\n", READ_ONCE(domain->freq_limit));
}

static void qcom_cpufreq_thermal_release(void *arg)
{
	struct qcom_cpufreq_thermal_domain *domain = arg;

	if (!IS_ERR_OR_NULL(domain->ch)) {
		mbox_free_channel(domain->ch);
		arch_update_hw_pressure(&domain->cpus, U32_MAX);
	}
	device_remove_file(domain->cpu_dev, &domain->freq_limit_attr);
	put_device(domain->cpu_dev);
}

static int qcom_cpufreq_thermal_driver_probe(struct platform_device *pdev)
{
	struct qcom_cpufreq_thermal_domain *domains, *domain;
	struct device *dev = &pdev->dev;
	struct device_node *np = dev->of_node;
	struct cpufreq_policy *policy;
	struct device *cpu_dev;
	int count, ret, i;
	u32 cpu;

	count = of_property_count_u32_elems(np, "qcom,policy-cpus");
	if (count <= 0 || count > nr_cpu_ids)
		return dev_err_probe(dev, count < 0 ? count : -EINVAL, "Invalid CPU domain count\n");

	domains = devm_kcalloc(dev, count, sizeof(*domains), GFP_KERNEL);
	if (!domains)
		return -ENOMEM;

	for (i = 0; i < count; i++) {
		domain = &domains[i];
		ret = of_property_read_u32_index(np, "qcom,policy-cpus", i, &cpu);
		if (ret)
			return dev_err_probe(dev, ret, "Missing policy CPU %d\n", i);
		if (cpu >= nr_cpu_ids || !cpu_possible(cpu))
			return dev_err_probe(dev, -EINVAL, "Invalid policy CPU %u\n", cpu);

		cpu_dev = get_cpu_device(cpu);
		if (!cpu_dev)
			return -EPROBE_DEFER;
		policy = cpufreq_cpu_get(cpu);
		if (!policy)
			return -EPROBE_DEFER;

		/* The pressure mask includes offline CPUs and survives policy migration. */
		cpumask_copy(&domain->cpus, policy->related_cpus);
		cpufreq_cpu_put(policy);

		sysfs_attr_init(&domain->freq_limit_attr.attr);
		domain->freq_limit_attr.attr.name = "dcvsh_freq_limit";
		domain->freq_limit_attr.show = dcvsh_freq_limit_show;
		domain->freq_limit_attr.attr.mode = 0444;
		domain->freq_limit = U32_MAX;
		ret = device_create_file(cpu_dev, &domain->freq_limit_attr);
		if (ret)
			return dev_err_probe(dev, ret, "Cannot publish CPU%u limit\n", cpu);

		domain->cpu_dev = get_device(cpu_dev);
		ret = devm_add_action_or_reset(dev, qcom_cpufreq_thermal_release, domain);
		if (ret)
			return ret;

		/* The first limit may arrive during mbox_request_channel(). */
		domain->cl.dev = dev;
		domain->cl.rx_callback = qcom_cpufreq_thermal_rx;
		domain->ch = mbox_request_channel(&domain->cl, i);
		if (IS_ERR(domain->ch))
			return dev_err_probe(dev, PTR_ERR(domain->ch),
					     "Cannot request mailbox %d\n", i);
	}

	return 0;
}

static const struct of_device_id qcom_cpufreq_thermal_match[] = {
	{ .compatible = "qcom,cpufreq-thermal" },
	{}
};
MODULE_DEVICE_TABLE(of, qcom_cpufreq_thermal_match);

static struct platform_driver qcom_cpufreq_thermal_driver = {
	.probe = qcom_cpufreq_thermal_driver_probe,
	.driver = {
		.name = "qcom-cpufreq-thermal",
		.of_match_table = qcom_cpufreq_thermal_match,
	},
};

static int __init qcom_cpufreq_thermal_init(void)
{
	return platform_driver_register(&qcom_cpufreq_thermal_driver);
}
postcore_initcall(qcom_cpufreq_thermal_init);

static void __exit qcom_cpufreq_thermal_exit(void)
{
	platform_driver_unregister(&qcom_cpufreq_thermal_driver);
}
module_exit(qcom_cpufreq_thermal_exit);

MODULE_DESCRIPTION("QCOM CPUFREQ Thermal Driver");
MODULE_LICENSE("GPL");
