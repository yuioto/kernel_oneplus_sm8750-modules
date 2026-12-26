// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) Qualcomm Technologies, Inc. and/or its subsidiaries.
 */

#include <linux/debugfs.h>
#include <linux/io.h>
#include <linux/of.h>
#include <linux/platform_device.h>
#include <soc/qcom/cpuss_telemetry.h>

#define CPUNAME_SZ 6
#define CLUSTERNAME_SZ 10
#define MAX_POSSIBLE_CPUS 8
#define MAX_POSSIBLE_CLUSTERS 2
#define NAME_LENGTH 0x12
#define REGS_MAX 3

#define QCOM_CORE_SLEEP_STATS_SHOW(name)	\
static int qcom_stats_core_##name##_show(struct seq_file *s, void *d)	\
{									\
	u32 *id = s->private;						\
	u32 val;							\
	val = get_telemetry_counter_value(*id);				\
	seq_printf(s, "%u\n", val);					\
									\
	return 0;							\
}									\
DEFINE_SHOW_ATTRIBUTE(qcom_stats_core_##name)				\

#define QCOM_SLEEP_STATS_SHOW(name)	\
static int qcom_stats_cluster_cpuss_##name##_show(struct seq_file *s, void *d)	\
{									\
	u32 *id = s->private;						\
	u64 val;							\
	val = get_telemetry_counter_value(*id);				\
	seq_printf(s, "%llu\n", val);					\
									\
	return 0;							\
}									\
DEFINE_SHOW_ATTRIBUTE(qcom_stats_cluster_cpuss_##name)			\

struct regs_config {
	void __iomem *base;
	u32 offset;
	char name[NAME_LENGTH];
	u32 residency_lo_hi_distance;
};

struct stats_config {
	struct regs_config count_regs[REGS_MAX];
	struct regs_config residency_regs[REGS_MAX];
};

struct core_stats_id {
	u32 c2_count_id;
	u32 c2_residency_id;
	u32 c4_count_id;
	u32 c4_residency_id;
};

struct cluster_stats_id {
	u32 cl5_count_id;
	u32 cl5_residency_id;
};

struct cpuss_stats_id {
	u32 ss3_count_id;
	u32 ss3_residency_id;
};

struct qcom_stats_prvdata {
	u32 ncpu;
	u32 ncluster;
	void __iomem *base;
	struct stats_config offset;
	struct core_stats_id core_id[MAX_POSSIBLE_CPUS];
	struct cluster_stats_id cluster_id[MAX_POSSIBLE_CLUSTERS];
	struct cpuss_stats_id cpuss_id;
	struct dentry *rootdir;
	struct dentry *cpu_dir[MAX_POSSIBLE_CPUS];
	struct dentry *cluster_dir[MAX_POSSIBLE_CLUSTERS];
	struct dentry *cpuss_dir;
};

QCOM_CORE_SLEEP_STATS_SHOW(count);
QCOM_CORE_SLEEP_STATS_SHOW(residency);
QCOM_SLEEP_STATS_SHOW(count);
QCOM_SLEEP_STATS_SHOW(residency);

static int qcom_stats_count_show(struct seq_file *s, void *d)
{
	struct regs_config *reg = s->private;
	u32 val;

	val = readl_relaxed(reg->base + reg->offset);
	seq_printf(s, "%u\n", val);

	return 0;
}
DEFINE_SHOW_ATTRIBUTE(qcom_stats_count);

static int qcom_stats_residency_show(struct seq_file *s, void *d)
{
	struct regs_config *reg = s->private;
	void __iomem *lo = reg->base + reg->offset;
	void __iomem *hi = lo + reg->residency_lo_hi_distance;
	u32 upper, lower;
	int i;

	for (i = 0; i < 3; i++) {
		upper = readl_relaxed(hi);
		lower = readl_relaxed(lo);
		if (upper == readl_relaxed(hi)) {
			seq_printf(s, "%llu\n", ((u64)upper << 32) | lower);
			return 0;
		}
	}

	return -EAGAIN;
}
DEFINE_SHOW_ATTRIBUTE(qcom_stats_residency);

static void qcom_create_count_file(struct qcom_stats_prvdata *pdata)
{
	int i;

	for (i = 0; i < pdata->ncluster; i++) {
		pdata->cluster_id[i].cl5_count_id = 36 + i * 2;
		debugfs_create_file("CL5_Count", 0400, pdata->cluster_dir[i],
			(void *)&pdata->cluster_id[i].cl5_count_id,
			&qcom_stats_cluster_cpuss_count_fops);
	}

	pdata->cpuss_id.ss3_count_id = 44;
	debugfs_create_file("SS3_Count", 0400, pdata->cpuss_dir,
		(void *)&pdata->cpuss_id.ss3_count_id,
		&qcom_stats_cluster_cpuss_count_fops);

	for (i = 0; i < pdata->ncpu; i++) {
		pdata->core_id[i].c2_count_id = i * 2;
		debugfs_create_file("C2_Count", 0400, pdata->cpu_dir[i],
				(void *)&pdata->core_id[i].c2_count_id,
				&qcom_stats_core_count_fops);

		pdata->core_id[i].c4_count_id = 16 + i * 2;
		debugfs_create_file("C4_Count", 0400, pdata->cpu_dir[i],
				(void *)&pdata->core_id[i].c4_count_id,
				&qcom_stats_core_count_fops);
	}
}

static void qcom_create_residency_file(struct qcom_stats_prvdata *pdata)
{
	int i;

	for (i = 0; i < pdata->ncluster; i++) {
		pdata->cluster_id[i].cl5_residency_id = 37 + i * 2;
		debugfs_create_file("CL5_Residency", 0400, pdata->cluster_dir[i],
			(void *)&pdata->cluster_id[i].cl5_residency_id,
			&qcom_stats_cluster_cpuss_residency_fops);
	}

	pdata->cpuss_id.ss3_residency_id = 45;
	debugfs_create_file("SS3_Residency", 0400, pdata->cpuss_dir,
		(void *)&pdata->cpuss_id.ss3_residency_id,
		&qcom_stats_cluster_cpuss_residency_fops);

	for (i = 0; i < pdata->ncpu; i++) {
		pdata->core_id[i].c2_residency_id = 1 + i * 2;
		debugfs_create_file("C2_Residency", 0400, pdata->cpu_dir[i],
				(void *)&pdata->core_id[i].c2_residency_id,
				&qcom_stats_core_residency_fops);

		pdata->core_id[i].c4_residency_id = 17 + i * 2;
		debugfs_create_file("C4_Residency", 0400, pdata->cpu_dir[i],
				(void *)&pdata->core_id[i].c4_residency_id,
				&qcom_stats_core_residency_fops);
	}
}

static void qcom_create_cpuss_dir(struct qcom_stats_prvdata *pdata)
{
	int i;
	char cpu_name[CPUNAME_SZ] = {0};
	char cluster_name[CLUSTERNAME_SZ] = {0};

	for (i = 0; i < pdata->ncpu; i++) {
		snprintf(cpu_name, sizeof(cpu_name), "pcpu%u", i);
		pdata->cpu_dir[i] = debugfs_create_dir(cpu_name, pdata->rootdir);
	}

	for (i = 0; i < pdata->ncluster; i++) {
		snprintf(cluster_name, sizeof(cluster_name), "cluster%u", i);
		pdata->cluster_dir[i] = debugfs_create_dir(cluster_name, pdata->rootdir);
	}

	pdata->cpuss_dir = debugfs_create_dir("cpuss", pdata->rootdir);
}

static int qcom_cpuss_init_mmio(struct platform_device *pdev, struct qcom_stats_prvdata *pdata,
				 const struct stats_config *config)
{
	struct resource *res;
	int i;

	pdata->base = devm_platform_get_and_ioremap_resource(pdev, 0, &res);
	if (IS_ERR(pdata->base))
		return PTR_ERR(pdata->base);

	pdata->offset = *config;
	pdata->ncluster = MAX_POSSIBLE_CLUSTERS;
	for (i = 0; i < REGS_MAX; i++) {
		struct regs_config *count = &pdata->offset.count_regs[i];
		struct regs_config *time = &pdata->offset.residency_regs[i];

		if (count->offset + sizeof(u32) > resource_size(res) ||
		    time->offset + time->residency_lo_hi_distance + sizeof(u32) > resource_size(res))
			return -EINVAL;
		count->base = pdata->base;
		time->base = pdata->base;
	}
	return 0;
}

static void qcom_cpuss_create_mmio_files(struct qcom_stats_prvdata *pdata)
{
	int i;

	/* The first two rows describe clusters, followed by the CPUSS row. */
	for (i = 0; i < REGS_MAX; i++) {
		struct regs_config *count = &pdata->offset.count_regs[i];
		struct regs_config *time = &pdata->offset.residency_regs[i];
		struct dentry *dir = i < pdata->ncluster ? pdata->cluster_dir[i] : pdata->cpuss_dir;

		debugfs_create_file(count->name, 0400, dir, count, &qcom_stats_count_fops);
		debugfs_create_file(time->name, 0400, dir, time, &qcom_stats_residency_fops);
	}
}

static int qcom_cpuss_sleep_stats_v4_probe(struct platform_device *pdev)
{
	const struct stats_config *config = of_device_get_match_data(&pdev->dev);
	struct qcom_stats_prvdata *pdata;
	int ret;

	pdata = devm_kzalloc(&pdev->dev, sizeof(*pdata), GFP_KERNEL);
	if (!pdata)
		return -ENOMEM;

	if (config) {
		ret = qcom_cpuss_init_mmio(pdev, pdata, config);
		if (ret)
			return ret;
	} else {
		pdata->ncpu = nr_cpu_ids;
		ret = of_property_read_u32(pdev->dev.of_node, "num-clusters", &pdata->ncluster);
		if (ret)
			return ret;
		if (!pdata->ncluster || pdata->ncluster > MAX_POSSIBLE_CLUSTERS ||
		    pdata->ncpu > MAX_POSSIBLE_CPUS)
			return -EINVAL;
	}

	pdata->rootdir = debugfs_create_dir("qcom_cpuss_sleep_stats", NULL);
	if (IS_ERR_OR_NULL(pdata->rootdir))
		return 0;

	platform_set_drvdata(pdev, pdata->rootdir);
	qcom_create_cpuss_dir(pdata);
	if (config) {
		qcom_cpuss_create_mmio_files(pdata);
	} else {
		qcom_create_count_file(pdata);
		qcom_create_residency_file(pdata);
	}

	return 0;
}

static void qcom_cpuss_sleep_stats_remove(struct platform_device *pdev)
{
	struct dentry *root = platform_get_drvdata(pdev);

	debugfs_remove_recursive(root);
}

static const struct stats_config qcom_cpuss_cntr_offsets = {
	.count_regs = {
		{
			.offset = 0x1220,
			.name = "CL0_CL5_Count",
		},
		{
			.offset = 0x1224,
			.name = "CL1_CL5_Count",
		},
		{
			.offset = 0x1018,
			.name = "SS3_Count",
		},
	},
	.residency_regs = {
		{
			.offset = 0x1320,
			.name = "CL0_CL5_Residency",
			.residency_lo_hi_distance = 0x10,
		},
		{
			.offset = 0x1324,
			.name = "CL1_CL5_Residency",
			.residency_lo_hi_distance = 0x10,
		},
		{
			.offset = 0x1118,
			.name = "SS3_Residency",
			.residency_lo_hi_distance = 0x4,
		},
	},
};

static const struct of_device_id qcom_cpuss_stats_v4_table[] = {
	{ .compatible = "qcom,cpuss-sleep-stats-v4", .data = &qcom_cpuss_cntr_offsets },
	{ .compatible = "qcom,cpuss-sleep-stats-v6" },
	{ },
};

static struct platform_driver qcom_cpuss_sleep_stats_v4 = {
	.probe = qcom_cpuss_sleep_stats_v4_probe,
	.remove = qcom_cpuss_sleep_stats_remove,
	.driver	= {
		.name = "qcom_cpuss_sleep_stats_v4",
		.of_match_table	= qcom_cpuss_stats_v4_table,
	},
};

module_platform_driver(qcom_cpuss_sleep_stats_v4);

MODULE_DESCRIPTION("Qualcomm Technologies, Inc. (QTI) CPUSS sleep stats v4 driver");
MODULE_LICENSE("GPL");
