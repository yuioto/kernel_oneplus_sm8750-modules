/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef _DEVICE_INFO_H
#define _DEVICE_INFO_H

#include <linux/list.h>
#include <linux/types.h>

#define INFO_LEN 24

typedef enum {
	DDR_TYPE_LPDDR1 = 0,
	DDR_TYPE_LPDDR2 = 2,
	DDR_TYPE_PCDDR2 = 3,
	DDR_TYPE_PCDDR3 = 4,
	DDR_TYPE_LPDDR3 = 5,
	DDR_TYPE_LPDDR4 = 6,
	DDR_TYPE_LPDDR4X = 7,
	DDR_TYPE_LPDDR5 = 8,
	DDR_TYPE_LPDDR5X = 9,
	DDR_TYPE_UNUSED = 0x7FFFFFFF
} DDR_TYPE __maybe_unused;

typedef enum dramc_top_type {
	DRAMC_TOP_TYPE_DDR1 = 1,
	DRAMC_TOP_TYPE_LPDDR2,
	DRAMC_TOP_TYPE_LPDDR3,
	DRAMC_TOP_TYPE_PCDDR3,
	DRAMC_TOP_TYPE_LPDDR4,
	DRAMC_TOP_TYPE_LPDDR4X,
	DRAMC_TOP_TYPE_LPDDR4P,
	DRAMC_TOP_TYPE_LPDDR5,
	DRAMC_TOP_TYPE_LPDDR5X,
} DRAMC_TOP_TYPE;

struct manufacture_info {
	char name[INFO_LEN];
	char *version;
	char *manufacture;
	char *fw_path;
};

struct o_hw_id {
	const char *label;
	const char *match;
	int id;
	struct list_head list;
};

struct o_ufsplus_status {
	int *hpb_status;
	int *tw_status;
};

static inline int register_device_proc(char *name, char *version, char *vendor)
{
	return 0;
}

static inline int register_device_proc_for_ufsplus(char *name, int *hpb_status, int *tw_status)
{
	return 0;
}

static inline int register_device_proc_for_emmc(char *emmc, char *emmc_fw, void *mmc)
{
	return 0;
}

static inline int register_devinfo(char *name, struct manufacture_info *info)
{
	return 0;
}

static inline bool check_id_match(const char *label, const char *id_match, int id)
{
	return false;
}

#endif /* _DEVICE_INFO_H */
