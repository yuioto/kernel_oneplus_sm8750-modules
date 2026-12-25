// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2021, The Linux Foundation. All rights reserved.
 * Copyright (c) 2023-2024, Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/types.h>
#include <soc/qcom/cmd-db.h>
#include <soc/qcom/tcs.h>

#include "adreno.h"
#include "adreno_rpmh.h"
#include "kgsl_device.h"

int adreno_rpmh_arc_cmds(struct rpmh_arc_vals *arc, const char *res_id)
{
	size_t len = 0;
	bool dummy_res = true;

	arc->val = cmd_db_read_aux_data(res_id, &len);
	if (IS_ERR(arc->val))
		return PTR_ERR(arc->val);
	if (!len)
		return -ENODATA;
	if (!arc->val || len % sizeof(*arc->val))
		return -EINVAL;

	/*
	 * cmd_db_read_aux_data() gives us a zero-padded table of
	 * size len that contains the arc values. To determine the
	 * number of arc values, we loop through the table and count
	 * them until we get to the end of the buffer or hit the
	 * zero padding.
	 */
	for (arc->num = 1; arc->num < (len >> 1); arc->num++) {
		if (arc->val[arc->num] != 0)
			dummy_res = false;

		if (arc->val[arc->num - 1] != 0 && arc->val[arc->num] == 0)
			break;
	}

	/* Dummy resource entry in cmd_db with all zeros */
	if (dummy_res)
		return -ENODATA;

	if (arc->num > 256)
		return -EOVERFLOW;

	return 0;
}

int adreno_rpmh_setup_volt_dependency_tbl(u32 *votes, struct rpmh_arc_vals *pri_rail,
		struct rpmh_arc_vals *sec_rail, u16 *vlvl, u32 num_entries)
{
	int i, j, k;
	uint16_t cur_vlvl;
	bool found_match;

	/*
	 * i tracks current KGSL GPU frequency table entry
	 * j tracks secondary rail voltage table entry
	 * k tracks primary rail voltage table entry
	 */
	for (i = 0; i < num_entries; i++) {
		found_match = false;

		/* Look for a primary rail voltage that matches a VLVL level */
		for (k = 0; k < pri_rail->num; k++) {
			if (pri_rail->val[k] >= vlvl[i]) {
				cur_vlvl = pri_rail->val[k];
				found_match = true;
				break;
			}
		}

		/* If we did not find a matching VLVL level then abort */
		if (!found_match)
			return -EINVAL;

		/*
		 * Look for a secondary rail index whose VLVL value
		 * is greater than or equal to the VLVL value of the
		 * corresponding index of the primary rail
		 */
		for (j = 0; j < sec_rail->num; j++) {
			if (sec_rail->val[j] >= cur_vlvl ||
					j + 1 == sec_rail->num)
				break;
		}

		if (j == sec_rail->num)
			j = 0;

		votes[i] = ARC_VOTE_SET(k, j, cur_vlvl);
	}

	return 0;
}

/* Generate a set of bandwidth votes for the list of BCMs */
static void tcs_cmd_data(struct bcm *bcms, int count, u32 ab, u32 ib, u32 *data,
		u32 perfmode_vote)
{
	int i;

	for (i = 0; i < count; i++) {
		bool valid = true;
		bool commit = false;
		u64 avg, peak, x, y;

		if (i == count - 1 || bcms[i].vcd != bcms[i + 1].vcd)
			commit = true;

		if (bcms[i].fixed) {
			if (!ab && !ib)
				data[i] = BCM_TCS_CMD(commit, false, 0x0, 0x0);
			else
				data[i] = BCM_TCS_CMD(commit, true, 0x0, perfmode_vote);
			continue;
		}

		/* Multiple the bandwidth by the width of the connection */
		avg = ((u64) ab) * bcms[i].width;

		/* And then divide by the total width */
		do_div(avg, bcms[i].buswidth);

		peak = ((u64) ib) * bcms[i].width;
		do_div(peak, bcms[i].buswidth);

		/* Input bandwidth value is in KBps */
		x = avg * 1000ULL;
		do_div(x, bcms[i].unit);

		/* Input bandwidth value is in KBps */
		y = peak * 1000ULL;
		do_div(y, bcms[i].unit);

		/*
		 * If a bandwidth value was specified but the calculation ends
		 * rounding down to zero, set a minimum level
		 */
		if (ab && x == 0)
			x = 1;

		if (ib && y == 0)
			y = 1;

		x = min_t(u64, x, BCM_TCS_CMD_VOTE_MASK);
		y = min_t(u64, y, BCM_TCS_CMD_VOTE_MASK);

		if (!x && !y)
			valid = false;

		data[i] = BCM_TCS_CMD(commit, valid, x, y);
	}
}

static int read_bcms(struct bcm *bcms, size_t count, u32 *addrs, u32 *wait_mask)
{
	size_t i;

	for (i = 0; i < count; i++) {
		const struct bcm_data *data;
		size_t len;

		data = cmd_db_read_aux_data(bcms[i].name, &len);
		if (IS_ERR(data))
			return PTR_ERR(data);
		if (!data || len < sizeof(*data))
			return -EINVAL;

		addrs[i] = cmd_db_read_addr(bcms[i].name);
		if (!addrs[i])
			return -ENOENT;

		bcms[i].unit = le32_to_cpu(data->unit);
		bcms[i].width = le16_to_cpu(data->width);
		bcms[i].vcd = data->vcd;
		if (!bcms[i].fixed &&
		    (!bcms[i].unit || !bcms[i].width || !bcms[i].buswidth))
			return -EINVAL;

		if (i && bcms[i - 1].vcd != bcms[i].vcd)
			*wait_mask |= BIT(i - 1);
	}
	*wait_mask |= BIT(count - 1);
	return 0;
}

int adreno_rpmh_to_cx_hlvl(struct rpmh_arc_vals *cx_rail, u32 vlvl, u32 *hlvl)
{
	u32 i;

	/*
	 * This means that the Gx level doesn't have a dependency on Cx level.
	 * Return the same value to disable cx voting at GMU.
	 */
	if (vlvl == 0xffffffff) {
		*hlvl = vlvl;
		return 0;
	}

	for (i = 0; i < cx_rail->num; i++) {
		if (cx_rail->val[i] >= vlvl) {
			*hlvl = i;
			return 0;
		}
	}

	return -EINVAL;
}

int adreno_rpmh_build_bw_table_cmd(struct adreno_device *adreno_dev,
		struct hfi_bwtable_cmd *cmd, u32 perfmode_vote, u32 perfmode_lvl)
{
	struct kgsl_device *device = KGSL_DEVICE(adreno_dev);
	struct kgsl_pwrctrl *pwr = &device->pwrctrl;
	struct device_node *np = device->pdev->dev.of_node;
	struct bcm ddr[] = {
		{ .name = "SH0", .buswidth = 16 },
		{ .name = "MC0", .buswidth = 4 },
		{ .name = "ACV", .fixed = true },
	};
	struct bcm cnoc[] = { { .name = "CN0", .buswidth = 4 } };
	u32 levels[MAX_CNOC_LEVELS];
	int count = 0, ret, i;

	BUILD_BUG_ON(ARRAY_SIZE(ddr) > MAX_BW_CMDS);
	BUILD_BUG_ON(ARRAY_SIZE(cnoc) > MAX_CNOC_CMDS);

	if (pwr->ddr_table_count < 2 || pwr->ddr_table_count > MAX_BW_LEVELS)
		return -EINVAL;

	if (of_property_present(np, "qcom,bus-table-cnoc")) {
		count = of_property_count_u32_elems(np, "qcom,bus-table-cnoc");
		if (count <= 0 || count > MAX_CNOC_LEVELS)
			return -EINVAL;

		ret = of_property_read_u32_array(np, "qcom,bus-table-cnoc", levels, count);
		if (ret)
			return ret;
	}

	memset(cmd, 0, sizeof(*cmd));
	ret = CMD_MSG_HDR(*cmd, H2F_MSG_BW_VOTE_TBL);
	if (ret)
		return ret;

	ret = read_bcms(ddr, ARRAY_SIZE(ddr), cmd->ddr_cmd_addrs, &cmd->ddr_wait_bitmask);
	if (ret)
		return ret;

	cmd->bw_level_num = pwr->ddr_table_count;
	cmd->ddr_cmds_num = ARRAY_SIZE(ddr);
	for (i = 0; i < pwr->ddr_table_count; i++) {
		u32 ib = pwr->ddr_table[i];

		tcs_cmd_data(ddr, ARRAY_SIZE(ddr), adreno_dev->gmu_ab ? ib : 0, ib,
				cmd->ddr_cmd_data[i], i >= perfmode_lvl ? perfmode_vote : 0);
	}

	if (!count)
		return 0;

	ret = read_bcms(cnoc, ARRAY_SIZE(cnoc), cmd->cnoc_cmd_addrs, &cmd->cnoc_wait_bitmask);
	if (ret)
		return ret;

	cmd->cnoc_cmds_num = ARRAY_SIZE(cnoc);
	for (i = 0; i < count; i++)
		tcs_cmd_data(cnoc, ARRAY_SIZE(cnoc), adreno_dev->gmu_ab ? levels[i] : 0,
				levels[i], cmd->cnoc_cmd_data[i], 0);

	return 0;
}
