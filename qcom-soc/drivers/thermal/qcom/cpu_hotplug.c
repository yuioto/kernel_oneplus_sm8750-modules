// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2020-2021, The Linux Foundation. All rights reserved.
 * Copyright (c) 2021-2023, Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/cpu.h>
#include <linux/cpuhotplug.h>
#include <linux/module.h>
#include <linux/of.h>
#include <linux/platform_device.h>
#include <linux/slab.h>
#include <linux/thermal.h>
#include <linux/workqueue.h>

/* Preserve the Sun hotplug votes without taking CPU locks under a zone lock. */
/* https://github.com/OnePlusOSS/android_kernel_oneplus_sm8750/blob/5e9ee92883e72901c014bf9f39bcfac27242a6a2/drivers/thermal/qcom/cpu_hotplug.c */
#define HOTPLUG_RETRIES 5

struct cpu_hot_controller {
	struct device *dev;
	struct hlist_node node;
	int hp_state;
	struct workqueue_struct *wq;
	struct delayed_work work;
	cpumask_t requested;
	cpumask_t owned;
	unsigned int retries;
};

struct cpu_hot_cdev {
	struct cpu_hot_controller *ctrl;
	unsigned int cpu;
};

static int cpu_hot_get_max_state(struct thermal_cooling_device *cdev, unsigned long *state)
{
	*state = 1;
	return 0;
}

static int cpu_hot_get_cur_state(struct thermal_cooling_device *cdev, unsigned long *state)
{
	struct cpu_hot_cdev *data = cdev->devdata;

	*state = cpumask_test_cpu(data->cpu, &data->ctrl->requested);
	return 0;
}

static int cpu_hot_set_cur_state(struct thermal_cooling_device *cdev, unsigned long state)
{
	struct cpu_hot_cdev *data = cdev->devdata;
	struct cpu_hot_controller *ctrl = data->ctrl;
	bool old;

	if (state > 1)
		return -EINVAL;

	if (state)
		old = cpumask_test_and_set_cpu(data->cpu, &ctrl->requested);
	else
		old = cpumask_test_and_clear_cpu(data->cpu, &ctrl->requested);

	if (state != old)
		mod_delayed_work(ctrl->wq, &ctrl->work, 0);

	return 0;
}

static const struct thermal_cooling_device_ops cpu_hot_ops = {
	.get_max_state = cpu_hot_get_max_state,
	.get_cur_state = cpu_hot_get_cur_state,
	.set_cur_state = cpu_hot_set_cur_state,
};

static int cpu_hot_prepare(unsigned int cpu, struct hlist_node *node)
{
	struct cpu_hot_controller *ctrl = hlist_entry(node, struct cpu_hot_controller, node);

	if (!cpuhp_tasks_frozen && cpumask_test_cpu(cpu, &ctrl->requested))
		return -EBUSY;

	/* Retry a vote on the last online CPU once another CPU comes back. */
	if (cpuhp_tasks_frozen || (num_online_cpus() == 1 &&
	    cpumask_test_cpu(cpumask_first(cpu_online_mask), &ctrl->requested)))
		queue_delayed_work(ctrl->wq, &ctrl->work, 0);

	return 0;
}

static bool cpu_hot_apply(struct cpu_hot_controller *ctrl, int cpu, bool offline)
{
	int ret = offline ? remove_cpu(cpu) : add_cpu(cpu);

	if (ret < 0) {
		if ((ret == -EBUSY || ret == -EAGAIN) && ctrl->retries < HOTPLUG_RETRIES)
			return true;
		dev_err_ratelimited(ctrl->dev, "cannot %s CPU%d: %d\n",
				    offline ? "offline" : "online", cpu, ret);
	} else if (!offline) {
		cpumask_clear_cpu(cpu, &ctrl->owned);
	} else if (!ret) {
		/* device_offline() returns 1 for a CPU already offline. */
		cpumask_set_cpu(cpu, &ctrl->owned);
	}

	return false;
}

static void cpu_hot_work(struct work_struct *work)
{
	struct cpu_hot_controller *ctrl = container_of(to_delayed_work(work),
						       struct cpu_hot_controller, work);
	bool retry = false;
	int cpu;

	/* Restore released CPUs first so a swap can keep one CPU online. */
	for_each_cpu(cpu, &ctrl->owned)
		if (!cpumask_test_cpu(cpu, &ctrl->requested))
			retry |= cpu_hot_apply(ctrl, cpu, false);

	for_each_possible_cpu(cpu)
		if (cpu_online(cpu) && cpumask_test_cpu(cpu, &ctrl->requested))
			retry |= cpu_hot_apply(ctrl, cpu, true);

	if (retry) {
		ctrl->retries++;
		queue_delayed_work(ctrl->wq, &ctrl->work, msecs_to_jiffies(100));
	} else {
		ctrl->retries = 0;
	}
}

static void cpu_hot_release(void *arg)
{
	struct cpu_hot_controller *ctrl = arg;
	int cpu, ret;

	cpuhp_state_remove_instance_nocalls(ctrl->hp_state, &ctrl->node);
	cpuhp_remove_multi_state(ctrl->hp_state);
	cancel_delayed_work_sync(&ctrl->work);
	for_each_cpu(cpu, &ctrl->owned) {
		ret = add_cpu(cpu);
		if (ret < 0)
			dev_err(ctrl->dev, "cannot restore CPU%d: %d\n", cpu, ret);
	}
}

static int cpu_hot_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct cpu_hot_controller *ctrl;
	cpumask_t registered = CPU_MASK_NONE;
	int ret;

	ctrl = devm_kzalloc(dev, sizeof(*ctrl), GFP_KERNEL);
	if (!ctrl)
		return -ENOMEM;

	ctrl->dev = dev;
	INIT_DELAYED_WORK(&ctrl->work, cpu_hot_work);
	ctrl->wq = devm_alloc_ordered_workqueue(dev, "cpu-hotplug-cdev", WQ_FREEZABLE);
	if (!ctrl->wq)
		return -ENOMEM;

	ret = cpuhp_setup_state_multi(CPUHP_BP_PREPARE_DYN, "thermal/cpu-hotplug:prepare",
				      cpu_hot_prepare, NULL);
	if (ret < 0)
		return ret;
	ctrl->hp_state = ret;
	ret = cpuhp_state_add_instance_nocalls(ctrl->hp_state, &ctrl->node);
	if (ret) {
		cpuhp_remove_multi_state(ctrl->hp_state);
		return ret;
	}
	ret = devm_add_action_or_reset(dev, cpu_hot_release, ctrl);
	if (ret)
		return ret;

	for_each_available_child_of_node_scoped(dev->of_node, child) {
		struct device_node *np __free(device_node) = of_parse_phandle(child, "qcom,cpu", 0);
		struct thermal_cooling_device *cdev;
		struct cpu_hot_cdev *data;
		const char *name;
		int cpu;

		if (!np || of_count_phandle_with_args(child, "qcom,cpu", NULL) != 1)
			return dev_err_probe(dev, -EINVAL, "bad CPU for %pOF\n", child);
		cpu = of_cpu_node_to_id(np);
		if (cpu < 0 || !get_cpu_device(cpu))
			return dev_err_probe(dev, -ENODEV, "unknown CPU for %pOF\n", child);
		if (cpumask_test_and_set_cpu(cpu, &registered))
			return dev_err_probe(dev, -EINVAL, "duplicate CPU%d\n", cpu);

		data = devm_kzalloc(dev, sizeof(*data), GFP_KERNEL);
		if (!data)
			return -ENOMEM;
		data->ctrl = ctrl;
		data->cpu = cpu;
		if (of_property_read_string(child, "qcom,cdev-alias", &name)) {
			name = devm_kasprintf(dev, GFP_KERNEL, "cpu-hotplug%d", cpu);
			if (!name)
				return -ENOMEM;
		}
		cdev = devm_thermal_of_child_cooling_device_register(dev, child, name, data,
								     &cpu_hot_ops);
		if (IS_ERR(cdev))
			return dev_err_probe(dev, PTR_ERR(cdev), "cannot register %pOF\n", child);
	}

	return cpumask_empty(&registered) ? -ENODEV : 0;
}

static const struct of_device_id cpu_hot_match[] = {
	{ .compatible = "qcom,cpu-hotplug" },
	{}
};
MODULE_DEVICE_TABLE(of, cpu_hot_match);

static struct platform_driver cpu_hot_driver = {
	.probe = cpu_hot_probe,
	.driver = {
		.name = KBUILD_MODNAME,
		.of_match_table = cpu_hot_match,
	},
};
module_platform_driver(cpu_hot_driver);

MODULE_DESCRIPTION("Qualcomm CPU hotplug cooling devices");
MODULE_LICENSE("GPL");
