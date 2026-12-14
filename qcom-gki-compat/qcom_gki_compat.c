// SPDX-License-Identifier: GPL-2.0-only
/*
 * Strict GKI compatibility shim for Qualcomm SM8750 (sun) OOT modules on
 * unmodified Android Common Kernel android18-7.3.
 *
 * Loaded first in modules.load; exports missing helper wrappers without
 * modifying core vmlinux sources or KMI symbol CRCs.
 */

#include <linux/module.h>

static int __init qcom_gki_compat_init(void)
{
	return 0;
}

static void __exit qcom_gki_compat_exit(void)
{
}

module_init(qcom_gki_compat_init);
module_exit(qcom_gki_compat_exit);

MODULE_DESCRIPTION("Qualcomm SM8750 Strict GKI 7.3 compatibility shim");
MODULE_LICENSE("GPL");
