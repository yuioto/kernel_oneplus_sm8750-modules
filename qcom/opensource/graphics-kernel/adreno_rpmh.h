// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2021, The Linux Foundation. All rights reserved.
 * Copyright (c) 2022-2024, Qualcomm Innovation Center, Inc. All rights reserved.
 */

#ifndef _ADRENO_GMU_RPMH_H
#define _ADRENO_GMU_RPMH_H

struct rpmh_arc_vals {
	u32 num;
	const u16 *val;
};

struct bcm {
	const char *name;
	u32 buswidth;
	u32 channels;
	u32 unit;
	u16 width;
	u8 vcd;
	bool fixed;
};

struct bcm_data {
	__le32 unit;
	__le16 width;
	u8 vcd;
	u8 reserved;
};

#define ARC_VOTE_SET(pri, sec, vlvl) \
	(FIELD_PREP(GENMASK(31, 16), vlvl) | \
	 FIELD_PREP(GENMASK(15, 8), sec) | \
	 FIELD_PREP(GENMASK(7, 0), pri))

/**
 * adreno_rpmh_arc_cmds - Read RPMh ARC values from command DB
 * @arc: Pointer to the rpmh_arc_vals structure
 * @res_id: Resource ID for which ARC values are requested
 *
 * Return: 0 on success or negative error on failure
 */
int adreno_rpmh_arc_cmds(struct rpmh_arc_vals *arc, const char *res_id);

/**
 * adreno_rpmh_setup_volt_dependency_tbl - Set up voltage dependency table
 * @votes: Pointer to an array to store the resulting ARC votes
 * @pri_rail: Pointer to the primary rail ARC values
 * @sec_rail: Pointer to the secondary rail ARC values
 * @vlvl: Array of voltage levels corresponding to each frequency corner
 * @num_entries: Number of entries in the voltage dependency table
 *
 * Return: 0 on success or negative error on failure
 */
int adreno_rpmh_setup_volt_dependency_tbl(u32 *votes, struct rpmh_arc_vals *pri_rail,
		struct rpmh_arc_vals *sec_rail, u16 *vlvl, u32 num_entries);

/**
 * adreno_rpmh_to_cx_hlvl - Convert RPMh VLVL to CX HLVL level
 * @cx_rail: Pointer to the RPMh ARC values for the CX rail
 * @vlvl: Voltage level to convert
 * @hlvl: Pointer to store the resulting CX level
 *
 * Return: 0 on success or negative error on failure
 */
int adreno_rpmh_to_cx_hlvl(struct rpmh_arc_vals *cx_rail, u32 vlvl, u32 *hlvl);

int adreno_rpmh_build_bw_table_cmd(struct adreno_device *adreno_dev,
		struct hfi_bwtable_cmd *cmd, u32 perfmode_vote, u32 perfmode_lvl);
#endif
