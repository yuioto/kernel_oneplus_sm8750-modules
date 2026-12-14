/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * Out-of-tree Kconfig macro definitions for Qualcomm SM8750 (sun) SoC modules
 * built against an unmodified Strict GKI android18-7.3 kernel.
 */
#ifndef __QCOM_SOC_CONFIG_H__
#define __QCOM_SOC_CONFIG_H__

#define CONFIG_ARCH_SUN 1
#define CONFIG_QCOM_COMMAND_DB_MODULE 1
#define CONFIG_QCOM_SMEM_MODULE 1
#define CONFIG_QCOM_LLCC_MODULE 1
#define CONFIG_SPMI_MSM_PMIC_ARB_MODULE 1
#define CONFIG_QCOM_TZMEM_MODULE 1
#define CONFIG_QCOM_TZMEM_MODE_GENERIC 1
#define CONFIG_QCOM_IPCC_MODULE 1
#define CONFIG_HWSPINLOCK_QCOM_MODULE 1
#define CONFIG_POWER_RESET_QCOM_REBOOT_REASON_MODULE 1

#endif /* __QCOM_SOC_CONFIG_H__ */
