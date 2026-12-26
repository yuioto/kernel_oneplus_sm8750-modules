/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef __QCOM_GLINK_MEMSHARE_H__
#define __QCOM_GLINK_MEMSHARE_H__

#include <linux/types.h>

struct qcom_glink_mem_entry;
void *qcom_glink_mem_get(u64 da, size_t len, struct qcom_glink_mem_entry **borrowed);
void qcom_glink_mem_put(struct qcom_glink_mem_entry *mem, void *data, size_t len);
void *qcom_glink_prepare_da_for_cpu(u64 da, size_t len);

#endif
