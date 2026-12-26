// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2021, The Linux Foundation. All rights reserved.
 */

#include <linux/cpu.h>
#include <linux/devm-helpers.h>
#include <linux/idle_inject.h>
#include <linux/jiffies.h>
#include <linux/module.h>
#include <linux/of.h>
#include <linux/platform_device.h>
#include <linux/slab.h>
#include <linux/thermal.h>

/* Serve the Sun pause bindings with ACK idle injection on non-WALT schedulers. */
/* https://github.com/OnePlusOSS/android_kernel_oneplus_sm8750/blob/5e9ee92883e72901c014bf9f39bcfac27242a6a2/drivers/thermal/qcom/thermal_pause.c */
struct pause_cpu {
	struct idle_inject_device *inject;
	unsigned int votes;
};

struct pause_controller {
	struct device *dev;
	struct workqueue_struct *wq;
	struct pause_cpu cpu[];
};

struct pause_group {
	struct pause_controller *ctrl;
	cpumask_t cpus;
	struct work_struct work;
	bool requested;
	bool active;
};

static int pause_get_max_state(struct thermal_cooling_device *cdev, unsigned long *state)
{
	*state = 1;
	return 0;
}

static int pause_get_cur_state(struct thermal_cooling_device *cdev, unsigned long *state)
{
	struct pause_group *group = cdev->devdata;

	*state = READ_ONCE(group->active);
	return 0;
}

static int pause_set_cur_state(struct thermal_cooling_device *cdev, unsigned long state)
{
	struct pause_group *group = cdev->devdata;

	if (state > 1)
		return -EINVAL;

	WRITE_ONCE(group->requested, state);
	queue_work(group->ctrl->wq, &group->work);
	return 0;
}

static const struct thermal_cooling_device_ops pause_ops = {
	.get_max_state = pause_get_max_state,
	.get_cur_state = pause_get_cur_state,
	.set_cur_state = pause_set_cur_state,
};

static void pause_put_cpu(struct pause_cpu *data)
{
	if (!--data->votes)
		idle_inject_stop(data->inject);
}

/* The ordered queue serializes overlapping masks outside thermal and hotplug locks. */
static void pause_apply(struct work_struct *work)
{
	struct pause_group *group = container_of(work, struct pause_group, work);
	struct pause_controller *ctrl = group->ctrl;
	bool requested = READ_ONCE(group->requested);
	int cpu, rollback, ret;

	if (group->active == requested)
		return;

	for_each_cpu(cpu, &group->cpus) {
		struct pause_cpu *data = &ctrl->cpu[cpu];

		if (!requested) {
			pause_put_cpu(data);
			continue;
		}
		if (!data->votes) {
			ret = idle_inject_start(data->inject);
			if (ret)
				goto undo;
		}
		data->votes++;
	}
	WRITE_ONCE(group->active, requested);
	return;

undo:
	for_each_cpu(rollback, &group->cpus) {
		if (rollback == cpu)
			break;
		pause_put_cpu(&ctrl->cpu[rollback]);
	}
	dev_err_ratelimited(ctrl->dev, "cannot throttle CPU%d: %d\n", cpu, ret);
}

static void pause_release(void *arg)
{
	struct pause_controller *ctrl = arg;
	int cpu;

	for_each_possible_cpu(cpu)
		if (ctrl->cpu[cpu].inject)
			idle_inject_unregister(ctrl->cpu[cpu].inject);
}

static int pause_init_cpus(struct pause_group *group, struct device_node *child)
{
	int count = of_count_phandle_with_args(child, "qcom,cpus", NULL);
	int cpu, i;

	if (count <= 0)
		return -EINVAL;

	for (i = 0; i < count; i++) {
		struct device_node *np __free(device_node) =
			of_parse_phandle(child, "qcom,cpus", i);
		cpumask_t mask = CPU_MASK_NONE;
		struct pause_cpu *data;

		if (!np)
			return -EINVAL;
		cpu = of_cpu_node_to_id(np);
		if (cpu < 0 || !get_cpu_device(cpu))
			return -ENODEV;
		if (cpumask_test_and_set_cpu(cpu, &group->cpus))
			return -EINVAL;

		data = &group->ctrl->cpu[cpu];
		if (data->inject)
			continue;
		cpumask_set_cpu(cpu, &mask);
		data->inject = idle_inject_register(&mask);
		if (!data->inject)
			return -EBUSY;

		/* Target 90% idle while keeping a run interval even under all-core votes. */
		idle_inject_set_duration(data->inject, DIV_ROUND_UP(TICK_USEC, 9), TICK_USEC);
	}

	return 0;
}

static int pause_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct pause_controller *ctrl;
	bool found = false;
	int ret;

	ctrl = devm_kzalloc(dev, struct_size(ctrl, cpu, nr_cpu_ids), GFP_KERNEL);
	if (!ctrl)
		return -ENOMEM;
	ctrl->dev = dev;
	ctrl->wq = devm_alloc_ordered_workqueue(dev, "thermal-pause", WQ_FREEZABLE);
	if (!ctrl->wq)
		return -ENOMEM;
	ret = devm_add_action_or_reset(dev, pause_release, ctrl);
	if (ret)
		return ret;

	for_each_available_child_of_node_scoped(dev->of_node, child) {
		struct thermal_cooling_device *cdev;
		struct pause_group *group;
		const char *name;

		group = devm_kzalloc(dev, sizeof(*group), GFP_KERNEL);
		if (!group)
			return -ENOMEM;
		group->ctrl = ctrl;
		ret = pause_init_cpus(group, child);
		if (ret)
			return dev_err_probe(dev, ret, "cannot bind CPUs for %pOF\n", child);
		ret = devm_work_autocancel(dev, &group->work, pause_apply);
		if (ret)
			return ret;

		if (of_property_read_string(child, "qcom,cdev-alias", &name)) {
			name = devm_kasprintf(dev, GFP_KERNEL, "thermal-pause-%lX",
					      cpumask_bits(&group->cpus)[0]);
			if (!name)
				return -ENOMEM;
		}
		cdev = devm_thermal_of_child_cooling_device_register(dev, child, name, group,
								     &pause_ops);
		if (IS_ERR(cdev))
			return dev_err_probe(dev, PTR_ERR(cdev), "cannot register %pOF\n", child);
		found = true;
	}

	return found ? 0 : -ENODEV;
}

static const struct of_device_id pause_match[] = {
	{ .compatible = "qcom,thermal-pause" },
	{}
};
MODULE_DEVICE_TABLE(of, pause_match);

static struct platform_driver pause_driver = {
	.probe = pause_probe,
	.driver = {
		.name = KBUILD_MODNAME,
		.of_match_table = pause_match,
	},
};
module_platform_driver(pause_driver);

MODULE_IMPORT_NS("IDLE_INJECT");
MODULE_DESCRIPTION("Qualcomm group cooling through idle injection");
MODULE_LICENSE("GPL");
