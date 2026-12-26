// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2021, The Linux Foundation. All rights reserved.
 * Copyright (c) 2021-2023, Qualcomm Innovation Center, Inc. All rights reserved.
 */
#define pr_fmt(fmt) "%s:%s " fmt, KBUILD_MODNAME, __func__

#include <linux/cpu.h>
#include <linux/cpufreq.h>
#include <linux/module.h>
#include <linux/of.h>
#include <linux/platform_device.h>
#include <linux/pm_qos.h>
#include <linux/slab.h>
#include <linux/sort.h>
#include <linux/thermal.h>
#include <linux/workqueue.h>

#define CPUFREQ_CDEV "qcom-cpufreq-cdev"

struct cpufreq_cdev_device {
	struct hlist_node hp_node;
	struct notifier_block policy_nb;
	cpumask_t cpus;
	struct thermal_cooling_device *cdev;
	unsigned long cur_state;
	unsigned long max_state;
	unsigned int *freq_table;
	struct freq_qos_request qos_max_freq_req;
	char cdev_name[THERMAL_NAME_LENGTH];
	struct cpufreq_policy *policy;
	struct work_struct reg_work;
};

static enum cpuhp_state cpu_hp_online;

static unsigned int state_to_cpufreq(struct cpufreq_cdev_device *cdev_data,
					   unsigned long state)
{
	return cdev_data->freq_table[state];
}

static int cpufreq_cdev_set_state(struct thermal_cooling_device *cdev,
					unsigned long state)
{
	struct cpufreq_cdev_device *cdev_data = cdev->devdata;
	int ret = 0;
	unsigned int freq;

	if (state > cdev_data->max_state)
		return -EINVAL;
	if (state == cdev_data->cur_state)
		return 0;

	if (!freq_qos_request_active(&cdev_data->qos_max_freq_req))
		return -ENODEV;
	freq = state_to_cpufreq(cdev_data, state);
	pr_debug("cdev:%s Limit:%u\n", cdev->type, freq);
	ret = freq_qos_update_request(&cdev_data->qos_max_freq_req,
					freq);
	if (ret < 0) {
		pr_err("Error placing qos request:%u. cdev:%s err:%d\n",
			freq, cdev->type, ret);
		return ret;
	}
	WRITE_ONCE(cdev_data->cur_state, state);

	return 0;
}

static int cpufreq_cdev_get_state(struct thermal_cooling_device *cdev,
					unsigned long *state)
{
	struct cpufreq_cdev_device *cdev_data = cdev->devdata;

	*state = READ_ONCE(cdev_data->cur_state);
	return 0;
}

static int cpufreq_cdev_get_max_state(struct thermal_cooling_device *cdev,
					unsigned long *state)
{
	struct cpufreq_cdev_device *cdev_data = cdev->devdata;

	*state = cdev_data->max_state;
	return 0;
}

static const struct thermal_cooling_device_ops cpufreq_cdev_ops = {
	.set_cur_state = cpufreq_cdev_set_state,
	.get_cur_state = cpufreq_cdev_get_state,
	.get_max_state = cpufreq_cdev_get_max_state,
};

static int descending_freq(const void *a, const void *b)
{
	unsigned int left = *(const unsigned int *)a;
	unsigned int right = *(const unsigned int *)b;

	return (left < right) - (left > right);
}

static int cpufreq_cdev_get_table(struct cpufreq_cdev_device *data,
				  struct cpufreq_policy *policy)
{
	struct cpufreq_frequency_table *entry;
	unsigned int *table;
	int count, i, n = 0;

	guard(cpufreq_policy_read)(policy);
	if (cpumask_empty(policy->cpus))
		return -ENODEV;
	count = cpufreq_table_count_valid_entries(policy);
	if (!count)
		return -EINVAL;

	table = kmalloc_array(count, sizeof(*table), GFP_KERNEL);
	if (!table)
		return -ENOMEM;
	cpufreq_for_each_valid_entry(entry, policy->freq_table)
		table[n++] = entry->frequency;

	/* State zero is the least restrictive limit, even for unsorted LUTs. */
	sort(table, n, sizeof(*table), descending_freq, NULL);
	for (i = 1, n = 1; i < count; i++)
		if (table[i] != table[n - 1])
			table[n++] = table[i];

	data->freq_table = table;
	data->max_state = n - 1;
	data->cur_state = 0;
	return 0;
}

static void cpufreq_cdev_unregister(struct cpufreq_cdev_device *data)
{
	if (!data->cdev)
		return;

	thermal_cooling_device_unregister(data->cdev);
	freq_qos_remove_request(&data->qos_max_freq_req);
	cpufreq_cpu_put(data->policy);
	kfree(data->freq_table);
	data->freq_table = NULL;
	data->policy = NULL;
	data->cdev = NULL;
}

static void cpufreq_cdev_register(struct work_struct *work)
{
	struct cpufreq_cdev_device *data = container_of(work,
			struct cpufreq_cdev_device, reg_work);
	struct cpufreq_policy *policy = NULL;
	struct thermal_cooling_device *cdev;
	int cpu, ret;

	if (data->cdev)
		return;
	for_each_cpu(cpu, &data->cpus) {
		policy = cpufreq_cpu_get(cpu);
		if (policy)
			break;
	}
	if (!policy)
		return;

	ret = cpufreq_cdev_get_table(data, policy);
	if (ret)
		goto put_policy;

	ret = freq_qos_add_request(&policy->constraints, &data->qos_max_freq_req,
				   FREQ_QOS_MAX, state_to_cpufreq(data, 0));
	if (ret < 0)
		goto free_table;

	cdev = thermal_cooling_device_register(data->cdev_name, data,
					       &cpufreq_cdev_ops);
	if (IS_ERR(cdev)) {
		ret = PTR_ERR(cdev);
		freq_qos_remove_request(&data->qos_max_freq_req);
		goto free_table;
	}
	data->policy = policy;
	data->cdev = cdev;
	return;

free_table:
	kfree(data->freq_table);
	data->freq_table = NULL;
put_policy:
	cpufreq_cpu_put(policy);
	pr_err("cannot register %s: %d\n", data->cdev_name, ret);
}

static int cpufreq_cdev_hp_online(unsigned int cpu, struct hlist_node *node)
{
	struct cpufreq_cdev_device *data =
		hlist_entry(node, struct cpufreq_cdev_device, hp_node);

	if (cpumask_test_cpu(cpu, &data->cpus))
		queue_work(system_highpri_wq, &data->reg_work);
	return 0;
}

static int cpufreq_cdev_policy_changed(struct notifier_block *nb,
				       unsigned long event, void *arg)
{
	struct cpufreq_cdev_device *data =
		container_of(nb, struct cpufreq_cdev_device, policy_nb);
	struct cpufreq_policy *policy = arg;

	if (!cpumask_intersects(&data->cpus, policy->related_cpus))
		return NOTIFY_DONE;

	if (event == CPUFREQ_CREATE_POLICY)
		queue_work(system_highpri_wq, &data->reg_work);
	else if (event == CPUFREQ_REMOVE_POLICY) {
		cancel_work_sync(&data->reg_work);
		if (data->policy == policy)
			cpufreq_cdev_unregister(data);
	}
	return NOTIFY_OK;
}

static void cpufreq_cdev_cleanup(void *arg)
{
	struct cpufreq_cdev_device *data = arg;

	cpuhp_state_remove_instance_nocalls(cpu_hp_online, &data->hp_node);
	cpufreq_unregister_notifier(&data->policy_nb, CPUFREQ_POLICY_NOTIFIER);
	cancel_work_sync(&data->reg_work);
	cpufreq_cdev_unregister(data);
}

static int cpufreq_cdev_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct cpufreq_cdev_device *data;
	int count, i, cpu, ret;

	for_each_available_child_of_node_scoped(dev->of_node, child) {
		count = of_count_phandle_with_args(child, "qcom,cpus", NULL);
		if (count <= 0)
			return dev_err_probe(dev, -EINVAL, "missing CPUs for %pOF\n", child);
		data = devm_kzalloc(dev, sizeof(*data), GFP_KERNEL);
		if (!data)
			return -ENOMEM;

		for (i = 0; i < count; i++) {
			struct device_node *np __free(device_node) =
				of_parse_phandle(child, "qcom,cpus", i);

			if (!np)
				return -EINVAL;
			cpu = of_cpu_node_to_id(np);
			if (cpu >= 0 && cpu < nr_cpu_ids && cpu_possible(cpu))
				cpumask_set_cpu(cpu, &data->cpus);
		}
		if (cpumask_empty(&data->cpus))
			continue;

		ret = strscpy(data->cdev_name, child->name);
		if (ret < 0)
			return ret;
		INIT_WORK(&data->reg_work, cpufreq_cdev_register);
		data->policy_nb.notifier_call = cpufreq_cdev_policy_changed;
		ret = cpufreq_register_notifier(&data->policy_nb, CPUFREQ_POLICY_NOTIFIER);
		if (ret)
			return ret;

		ret = cpuhp_state_add_instance(cpu_hp_online, &data->hp_node);
		if (ret) {
			cpufreq_unregister_notifier(&data->policy_nb, CPUFREQ_POLICY_NOTIFIER);
			cancel_work_sync(&data->reg_work);
			cpufreq_cdev_unregister(data);
			return ret;
		}
		ret = devm_add_action_or_reset(dev, cpufreq_cdev_cleanup, data);
		if (ret)
			return ret;
	}
	return 0;
}

static const struct of_device_id cpufreq_cdev_match[] = {
	{ .compatible = "qcom,cpufreq-cdev" },
	{}
};
MODULE_DEVICE_TABLE(of, cpufreq_cdev_match);

static struct platform_driver cpufreq_cdev_driver = {
	.probe          = cpufreq_cdev_probe,
	.driver         = {
		.name   = CPUFREQ_CDEV,
		.of_match_table = cpufreq_cdev_match,
	},
};

static int __init cpufreq_cdev_init(void)
{
	int ret;

	ret = cpuhp_setup_state_multi(CPUHP_AP_ONLINE_DYN, "thermal-cpu/cdev:online",
				      cpufreq_cdev_hp_online, NULL);
	if (ret < 0)
		return ret;
	cpu_hp_online = ret;
	ret = platform_driver_register(&cpufreq_cdev_driver);
	if (ret)
		cpuhp_remove_multi_state(cpu_hp_online);
	return ret;
}
module_init(cpufreq_cdev_init);

static void __exit cpufreq_cdev_exit(void)
{
	platform_driver_unregister(&cpufreq_cdev_driver);
	cpuhp_remove_multi_state(cpu_hp_online);
}
module_exit(cpufreq_cdev_exit);

MODULE_DESCRIPTION("Qualcomm Technologies, Inc. cpufreq cooling driver");
MODULE_LICENSE("GPL");
