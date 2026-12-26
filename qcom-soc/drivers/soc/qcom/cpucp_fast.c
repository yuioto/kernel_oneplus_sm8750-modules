// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2024, Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/cpumask.h>
#include <linux/cpufreq.h>
#include <linux/mailbox_client.h>
#include <linux/module.h>
#include <linux/of.h>
#include <linux/platform_device.h>
#include <linux/sched/walt.h>

struct qcom_cpucp_fast {
	uint8_t last_cpu;
	cpumask_t fast_cpus;
	struct mbox_client cl;
	struct mbox_chan *ch;
};

#define FAST_MBOX_CPUMASK 0xFF

static inline
struct qcom_cpucp_fast *to_qcom_cpucp_fast_info(struct mbox_client *cl)
{
	return container_of(cl, struct qcom_cpucp_fast, cl);
}

static void qcom_cpucp_fast_rx(struct mbox_client *cl, void *msg)
{
	struct qcom_cpucp_fast *data = to_qcom_cpucp_fast_info(cl);
	u32 cpu;

	if (!msg)
		return;

	cpu = *(u64 *)msg & FAST_MBOX_CPUMASK;
	if (cpu == FAST_MBOX_CPUMASK) {
		if (data->last_cpu == FAST_MBOX_CPUMASK)
			return;
	} else if (cpu >= nr_cpu_ids || !cpumask_test_cpu(cpu, &data->fast_cpus)) {
		return;
	}

	data->last_cpu = cpu;
	sched_walt_oscillate(cpu);
}

static int qcom_cpucp_fast_probe(struct platform_device *pdev)
{
	struct qcom_cpucp_fast *data;
	struct device *dev = &pdev->dev;
	struct cpufreq_policy *policy;
	u32 cpu;
	int ret;

	ret = of_property_read_u32(dev->of_node, "qcom,policy-cpus", &cpu);
	if (ret)
		return dev_err_probe(dev, ret, "Missing FAST policy CPU\n");
	if (cpu >= nr_cpu_ids || !cpu_present(cpu))
		return dev_err_probe(dev, -EINVAL, "Invalid FAST CPU %u\n", cpu);

	data = devm_kzalloc(dev, sizeof(*data), GFP_KERNEL);
	if (!data)
		return -ENOMEM;

	policy = cpufreq_cpu_get(cpu);
	if (!policy)
		return -EPROBE_DEFER;

	cpumask_copy(&data->fast_cpus, policy->related_cpus);
	cpufreq_cpu_put(policy);

	data->last_cpu = FAST_MBOX_CPUMASK;
	data->cl.dev = dev;
	data->cl.rx_callback = qcom_cpucp_fast_rx;
	data->ch = mbox_request_channel(&data->cl, 0);
	if (IS_ERR(data->ch))
		return dev_err_probe(dev, PTR_ERR(data->ch), "Cannot request FAST mailbox\n");

	platform_set_drvdata(pdev, data);
	return 0;
}

static void qcom_cpucp_fast_remove(struct platform_device *pdev)
{
	struct qcom_cpucp_fast *data = platform_get_drvdata(pdev);

	mbox_free_channel(data->ch);
}

static const struct of_device_id qcom_cpucp_fast_match[] = {
	{ .compatible = "qcom,cpucp_fast" },
	{}
};
MODULE_DEVICE_TABLE(of, qcom_cpucp_fast_match);

static struct platform_driver qcom_cpucp_fast_driver = {
	.probe = qcom_cpucp_fast_probe,
	.remove = qcom_cpucp_fast_remove,
	.driver = {
		.name = "qcom-cpucp-fast",
		.of_match_table = qcom_cpucp_fast_match,
	},
};
module_platform_driver(qcom_cpucp_fast_driver);

MODULE_DESCRIPTION("QCOM CPUCP FAST Driver");
MODULE_LICENSE("GPL");
