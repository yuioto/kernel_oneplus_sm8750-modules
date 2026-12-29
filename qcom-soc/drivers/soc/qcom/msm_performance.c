// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2016-2021, The Linux Foundation. All rights reserved.
 * Copyright (c) 2023-2024 Qualcomm Innovation Center, Inc. All rights reserved.
 */

// Keep Sun's per-CPU sysfs votes independent of thermal and userspace limits.
// https://github.com/OnePlusOSS/android_kernel_oneplus_sm8750/blob/5e9ee92883e72901c014bf9f39bcfac27242a6a2/drivers/soc/qcom/msm_performance.c
#include <linux/cpu.h>
#include <linux/cpufreq.h>
#include <linux/cpumask.h>
#include <linux/kobject.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/pm_qos.h>
#include <linux/slab.h>

struct cpu_vote {
	struct freq_qos_request req;
	s32 value;
	s32 next;
};

struct perf_limit {
	struct kobj_attribute attr;
	enum freq_qos_req_type type;
	struct cpu_vote votes[NR_CPUS];
};

static DEFINE_MUTEX(vote_lock);
static struct kobject *perf_kobj;

static s32 idle_limit(const struct perf_limit *limit)
{
	return limit->type == FREQ_QOS_MIN ? FREQ_QOS_MIN_DEFAULT_VALUE :
					     FREQ_QOS_MAX_DEFAULT_VALUE;
}

static ssize_t limit_show(struct kobject *kobj, struct kobj_attribute *attr, char *buf)
{
	struct perf_limit *limit = container_of(attr, struct perf_limit, attr);
	unsigned int cpu;
	int len = 0;

	cpus_read_lock();
	mutex_lock(&vote_lock);
	for_each_present_cpu(cpu) {
		struct cpu_vote *vote = &limit->votes[cpu];
		s32 value = freq_qos_request_active(&vote->req) ?
			vote->value : idle_limit(limit);

		len += sysfs_emit_at(buf, len, "%u:%d ", cpu, value);
	}
	mutex_unlock(&vote_lock);
	cpus_read_unlock();

	return len + sysfs_emit_at(buf, len, "\n");
}

static int prepare_vote(struct perf_limit *limit, unsigned int cpu)
{
	struct cpu_vote *vote = &limit->votes[cpu];
	struct cpufreq_policy *policy;
	unsigned int other;
	int ret;

	/* An offline sibling still belongs to the shared policy. */
	for_each_online_cpu(other) {
		policy = cpufreq_cpu_get(other);
		if (!policy)
			continue;
		if (cpumask_test_cpu(cpu, policy->related_cpus)) {
			vote->value = idle_limit(limit);
			ret = freq_qos_add_request(&policy->constraints, &vote->req,
						   limit->type, vote->value);
			cpufreq_cpu_put(policy);
			return ret;
		}
		cpufreq_cpu_put(policy);
	}
	return -EAGAIN;
}

static int parse_votes(struct perf_limit *limit, char *input)
{
	unsigned int cpu, value;
	bool any = false;
	char *pair, *id;

	for_each_present_cpu(cpu)
		limit->votes[cpu].next = -1;

	while ((pair = strsep(&input, " \t\n"))) {
		if (!*pair)
			continue;
		id = strsep(&pair, ":");
		if (!pair || kstrtouint(id, 10, &cpu) || cpu >= nr_cpu_ids ||
		    !cpu_present(cpu) || kstrtouint(pair, 10, &value))
			return -EINVAL;

		if (limit->type == FREQ_QOS_MAX)
			value = min_t(u32, value, FREQ_QOS_MAX_DEFAULT_VALUE);
		else if (value > S32_MAX)
			return -ERANGE;

		limit->votes[cpu].next = value;
		any = true;
	}
	return any ? 0 : -EINVAL;
}

static int change_votes(struct perf_limit *limit, bool restore)
{
	unsigned int cpu, pass;

	/* Tighten before relaxing so a handoff between siblings keeps the limit. */
	for (pass = 0; pass < 2; pass++) {
		bool tighten = pass == 0;

		for_each_present_cpu(cpu) {
			struct cpu_vote *vote = &limit->votes[cpu];
			s32 from = restore ? vote->next : vote->value;
			s32 to = restore ? vote->value : vote->next;
			bool stricter;
			int ret;

			if (vote->next < 0 || from == to)
				continue;

			stricter = limit->type == FREQ_QOS_MIN ? to > from : to < from;
			if (stricter != tighten)
				continue;

			ret = freq_qos_update_request(&vote->req, to);
			if (ret < 0 && !restore)
				return ret;
		}
	}
	return 0;
}

static int apply_votes(struct perf_limit *limit)
{
	cpumask_t added;
	unsigned int cpu;
	int ret;

	cpumask_clear(&added);
	for_each_present_cpu(cpu) {
		struct cpu_vote *vote = &limit->votes[cpu];

		if (vote->next < 0 || freq_qos_request_active(&vote->req))
			continue;
		ret = prepare_vote(limit, cpu);
		if (ret < 0)
			goto discard;
		__cpumask_set_cpu(cpu, &added);
	}

	ret = change_votes(limit, false);
	if (ret < 0) {
		change_votes(limit, true);
		goto discard;
	}

	for_each_present_cpu(cpu) {
		if (limit->votes[cpu].next >= 0)
			limit->votes[cpu].value = limit->votes[cpu].next;
	}
	return 0;

discard:
	for_each_cpu(cpu, &added)
		freq_qos_remove_request(&limit->votes[cpu].req);
	return ret;
}

static ssize_t limit_store(struct kobject *kobj, struct kobj_attribute *attr,
			   const char *buf, size_t count)
{
	struct perf_limit *limit = container_of(attr, struct perf_limit, attr);
	char *input;
	int ret;

	if (count && memchr(buf, '\0', count - 1))
		return -EINVAL;
	input = kstrndup(buf, count, GFP_KERNEL);
	if (!input)
		return -ENOMEM;

	cpus_read_lock();
	mutex_lock(&vote_lock);
	ret = parse_votes(limit, input);
	if (!ret)
		ret = apply_votes(limit);
	mutex_unlock(&vote_lock);
	cpus_read_unlock();
	kfree(input);

	return ret < 0 ? ret : count;
}

static struct perf_limit min_freq = {
	.attr = __ATTR(cpu_min_freq, 0644, limit_show, limit_store),
	.type = FREQ_QOS_MIN,
};

static struct perf_limit max_freq = {
	.attr = __ATTR(cpu_max_freq, 0644, limit_show, limit_store),
	.type = FREQ_QOS_MAX,
};

static struct attribute *perf_attrs[] = {
	&min_freq.attr.attr,
	&max_freq.attr.attr,
	NULL,
};

static const struct attribute_group perf_group = {
	.name = "parameters",
	.attrs = perf_attrs,
};

static void drop_votes(struct freq_constraints *qos)
{
	unsigned int cpu;

	mutex_lock(&vote_lock);
	for_each_possible_cpu(cpu) {
		struct freq_qos_request *min = &min_freq.votes[cpu].req;
		struct freq_qos_request *max = &max_freq.votes[cpu].req;

		if (freq_qos_request_active(min) && (!qos || min->qos == qos))
			freq_qos_remove_request(min);
		if (freq_qos_request_active(max) && (!qos || max->qos == qos))
			freq_qos_remove_request(max);
	}
	mutex_unlock(&vote_lock);
}

static int policy_notify(struct notifier_block *nb, unsigned long event, void *data)
{
	struct cpufreq_policy *policy = data;

	if (event == CPUFREQ_REMOVE_POLICY)
		drop_votes(&policy->constraints);
	return NOTIFY_OK;
}

static struct notifier_block policy_nb = {
	.notifier_call = policy_notify,
};

static int __init msm_performance_init(void)
{
	int ret;

	perf_kobj = kobject_create_and_add("msm_performance", kernel_kobj);
	if (!perf_kobj)
		return -ENOMEM;

	ret = cpufreq_register_notifier(&policy_nb, CPUFREQ_POLICY_NOTIFIER);
	if (ret)
		goto put_kobj;

	ret = sysfs_create_group(perf_kobj, &perf_group);
	if (!ret)
		return 0;

	drop_votes(NULL);
	cpufreq_unregister_notifier(&policy_nb, CPUFREQ_POLICY_NOTIFIER);
put_kobj:
	kobject_put(perf_kobj);
	return ret;
}
module_init(msm_performance_init);

static void __exit msm_performance_exit(void)
{
	sysfs_remove_group(perf_kobj, &perf_group);
	drop_votes(NULL);
	cpufreq_unregister_notifier(&policy_nb, CPUFREQ_POLICY_NOTIFIER);
	kobject_put(perf_kobj);
}
module_exit(msm_performance_exit);

MODULE_DESCRIPTION("Qualcomm per-CPU frequency QoS votes");
MODULE_LICENSE("GPL");
