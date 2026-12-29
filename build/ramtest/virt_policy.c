// SPDX-License-Identifier: GPL-2.0-only
/* Test-only CPUFreq policies for a diskless QEMU virt machine. */
#include <linux/atomic.h>
#include <linux/cpu.h>
#include <linux/cpufreq.h>
#include <linux/module.h>
#include <linux/of.h>

#define F(khz) { .frequency = (khz) }
static struct cpufreq_frequency_table cluster0[] = {
	F(384000), F(556800), F(748800), F(960000), F(1152000), F(1363200),
	F(1555200), F(1785600), F(1996800), F(2227200), F(2400000),
	F(2745600), F(2918400), F(3072000), F(3321600), F(3532800),
	F(CPUFREQ_TABLE_END),
};

static struct cpufreq_frequency_table cluster6[] = {
	F(1017600), F(1209600), F(1401600), F(1689600), F(1958400),
	F(2246400), F(2438400), F(2649600), F(2841600), F(3072000),
	F(3283200), F(3513600), F(3801600), F(4089600), F(4204800), F(4320000),
	F(CPUFREQ_TABLE_END),
};

static unsigned int requested[] = { 384000, 1017600 };

static atomic_t transitions = ATOMIC_INIT(0);

static int count_transition(struct notifier_block *nb, unsigned long val, void *data)
{
	atomic_inc(&transitions);
	return NOTIFY_OK;
}

static struct notifier_block floor_nb = { .notifier_call = count_transition };
static struct notifier_block cap_nb = { .notifier_call = count_transition };

static int read_count(char *buf, const struct kernel_param *kp)
{
	return sysfs_emit(buf, "%d\n", atomic_read(&transitions));
}

static const struct kernel_param_ops count_ops = { .get = read_count };
module_param_cb(transitions, &count_ops, NULL, 0444);

static int virt_setup(struct cpufreq_policy *policy)
{
	bool big = policy->cpu >= 6;
	unsigned int cpu;
	int ret;

	cpufreq_generic_init(policy, big ? cluster6 : cluster0, 100000);
	cpumask_clear(policy->cpus);
	for_each_present_cpu(cpu)
		if (big ? cpu >= 6 : cpu < 6)
			cpumask_set_cpu(cpu, policy->cpus);

	if (big)
		return 0;
	ret = freq_qos_add_notifier(&policy->constraints, FREQ_QOS_MIN, &floor_nb);
	if (ret)
		return ret;
	ret = freq_qos_add_notifier(&policy->constraints, FREQ_QOS_MAX, &cap_nb);
	if (ret)
		freq_qos_remove_notifier(&policy->constraints, FREQ_QOS_MIN, &floor_nb);
	return ret;
}

static void virt_exit(struct cpufreq_policy *policy)
{
	if (policy->cpu >= 6)
		return;
	freq_qos_remove_notifier(&policy->constraints, FREQ_QOS_MAX, &cap_nb);
	freq_qos_remove_notifier(&policy->constraints, FREQ_QOS_MIN, &floor_nb);
}

static int virt_target(struct cpufreq_policy *policy, unsigned int index)
{
	WRITE_ONCE(requested[policy->cpu >= 6], policy->freq_table[index].frequency);
	return 0;
}

static unsigned int virt_read(unsigned int cpu)
{
	return READ_ONCE(requested[cpu >= 6]);
}

static struct cpufreq_driver virt_driver = {
	.name = "virt_policy",
	.init = virt_setup,
	.exit = virt_exit,
	.verify = cpufreq_generic_frequency_table_verify,
	.target_index = virt_target,
	.get = virt_read,
};

static int __init virt_policy_init(void)
{
	if (!of_device_is_compatible(of_root, "linux,dummy-virt") || num_present_cpus() != 8)
		return -ENODEV;
	return cpufreq_register_driver(&virt_driver);
}
module_init(virt_policy_init);

static void __exit virt_policy_exit(void)
{
	cpufreq_unregister_driver(&virt_driver);
}
module_exit(virt_policy_exit);
MODULE_DESCRIPTION("Shared CPUFreq policies for the Hummer QEMU tests");
MODULE_LICENSE("GPL");
