// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include "phy-qcom-ufs-qmp-v4-sun.h"

#define UFS_PHY_NAME "ufs_phy_qmp_v4_sun"

static inline void ufs_qcom_phy_qmp_v4_start_serdes(struct ufs_qcom_phy *phy);
static int ufs_qcom_phy_qmp_v4_is_pcs_ready(struct ufs_qcom_phy *phy_common);

static int ufs_qcom_phy_qmp_v4_phy_calibrate(struct phy *generic_phy)
{
	struct ufs_qcom_phy *ufs_qcom_phy = get_ufs_qcom_phy(generic_phy);
	struct device *dev = ufs_qcom_phy->dev;
	bool is_rate_B;
	int submode;
	int err;

	err = reset_control_assert(ufs_qcom_phy->ufs_reset);
	if (err) {
		dev_err(dev, "Failed to assert UFS PHY reset %d\n", err);
		goto out;
	}

	/* For UFS PHY's submode, 2 = G5, 1 = G4, 0 = non-G4/G5 */
	submode = ufs_qcom_phy->submode;
	if (submode != UFS_QCOM_PHY_SUBMODE_G4 &&
		submode != UFS_QCOM_PHY_SUBMODE_G5) {
		dev_err(dev, "%s: unsupported submode.\n", __func__);
		return -EOPNOTSUPP;
	}

	is_rate_B = (ufs_qcom_phy->mode == PHY_MODE_UFS_HS_B) ? true : false;

	writel_relaxed(0x01, ufs_qcom_phy->mmio + UFS_PHY_SW_RESET);
	/* Ensure PHY is in reset before writing PHY calibration data */
	wmb();
	/*
	 * Writing PHY calibration in this order:
	 * 1. Write Rate-A calibration first (1-lane mode).
	 * 2. Write 2nd lane configuration if needed.
	 * 3. Write Rate-B calibration overrides
	 */

	/* Same PHY HSG5 settings are used for HSG4 */
	ufs_qcom_phy_write_tbl(ufs_qcom_phy, phy_cal_table_rate_A_g5,
			       ARRAY_SIZE(phy_cal_table_rate_A_g5));
	if (submode == UFS_QCOM_PHY_SUBMODE_G4)
		ufs_qcom_phy_write_tbl(ufs_qcom_phy, phy_cal_table_rate_A_g4,
				       ARRAY_SIZE(phy_cal_table_rate_A_g4));
	if (ufs_qcom_phy->lanes_per_direction == 2)
		ufs_qcom_phy_write_tbl(ufs_qcom_phy,
				phy_cal_table_2nd_lane,
				ARRAY_SIZE(phy_cal_table_2nd_lane));
	if (is_rate_B)
		ufs_qcom_phy_write_tbl(ufs_qcom_phy, phy_cal_table_rate_B,
				       ARRAY_SIZE(phy_cal_table_rate_B));

	writel_relaxed(0x00, ufs_qcom_phy->mmio + UFS_PHY_SW_RESET);
	/* flush buffered writes */
	wmb();

	err = reset_control_deassert(ufs_qcom_phy->ufs_reset);
	if (err) {
		dev_err(dev, "Failed to deassert UFS PHY reset %d\n", err);
		goto out;
	}

	ufs_qcom_phy_qmp_v4_start_serdes(ufs_qcom_phy);

	err = ufs_qcom_phy_qmp_v4_is_pcs_ready(ufs_qcom_phy);

out:
	return err;
}

static int ufs_qcom_phy_qmp_v4_init(struct phy *generic_phy)
{
	/* The host publishes the reset controller just before phy_init(). */
	return ufs_qcom_phy_get_reset(get_ufs_qcom_phy(generic_phy));
}

static int ufs_qcom_phy_qmp_v4_exit(struct phy *generic_phy)
{
	struct ufs_qcom_phy *phy = get_ufs_qcom_phy(generic_phy);

	reset_control_put(phy->ufs_reset);
	phy->ufs_reset = NULL;
	return 0;
}

static
int ufs_qcom_phy_qmp_v4_set_mode(struct phy *generic_phy,
				   enum phy_mode mode, int submode)
{
	struct ufs_qcom_phy *phy_common = get_ufs_qcom_phy(generic_phy);

	phy_common->mode = PHY_MODE_INVALID;

	if (mode > 0)
		phy_common->mode = mode;

	phy_common->submode = submode;

	return 0;
}

static inline
void ufs_qcom_phy_qmp_v4_tx_pull_down_ctrl(struct ufs_qcom_phy *phy,
						bool enable)
{
	u32 temp;

	temp = readl_relaxed(phy->mmio + QSERDES_RX0_RX_INTERFACE_MODE);
	if (enable)
		temp |= QSERDES_RX_INTERFACE_MODE_CLOCK_EDGE_BIT;
	else
		temp &= ~QSERDES_RX_INTERFACE_MODE_CLOCK_EDGE_BIT;
	writel_relaxed(temp, phy->mmio + QSERDES_RX0_RX_INTERFACE_MODE);

	if (phy->lanes_per_direction == 1)
		goto out;

	temp = readl_relaxed(phy->mmio + QSERDES_RX1_RX_INTERFACE_MODE);
	if (enable)
		temp |= QSERDES_RX_INTERFACE_MODE_CLOCK_EDGE_BIT;
	else
		temp &= ~QSERDES_RX_INTERFACE_MODE_CLOCK_EDGE_BIT;
	writel_relaxed(temp, phy->mmio + QSERDES_RX1_RX_INTERFACE_MODE);

out:
	/* ensure register value is committed */
	mb();
}

static
void ufs_qcom_phy_qmp_v4_power_control(struct ufs_qcom_phy *phy,
					 bool power_ctrl)
{
	struct device *dev = phy->dev;
	int err;

	if (!power_ctrl) {
		/* apply analog power collapse */
		writel_relaxed(0x0, phy->mmio + UFS_PHY_POWER_DOWN_CONTROL);
		/*
		 * Make sure that PHY knows its analog rail is going to be
		 * powered OFF.
		 */
		mb();
		ufs_qcom_phy_qmp_v4_tx_pull_down_ctrl(phy, true);

		/*
		 * The Sun's platform supports the retention of the PHY registers
		 * when the phy power is collapsed.
		 * Ensure the target's "gcc_ufs_phy_gdsc" DT entry has the support
		 * by having the "qcom,retain-regs" flag. The gdsc driver would
		 * enable the ufs phy retention support during its probe.
		 * Turn off the PHY gdsc here as the phy retention support is
		 * platform specific.
		 */
		if (phy->vdd_phy_gdsc.reg) {
			err = ufs_qcom_phy_disable_vreg(dev, &phy->vdd_phy_gdsc);
			if (err)
				dev_err(dev, "%s disable phy_gdsc err = %d\n",
				__func__, err);
		}

	} else {
		ufs_qcom_phy_qmp_v4_tx_pull_down_ctrl(phy, false);
		/* bring PHY out of analog power collapse */
		writel_relaxed(0x1, phy->mmio + UFS_PHY_POWER_DOWN_CONTROL);

		/*
		 * Before any transactions involving PHY, ensure PHY knows
		 * that it's analog rail is powered ON.
		 */
		mb();
	}
}

static inline
void ufs_qcom_phy_qmp_v4_set_tx_lane_enable(struct ufs_qcom_phy *phy, u32 val)
{
	/*
	 * v4 PHY does not have TX_LANE_ENABLE register.
	 * Implement this function so as not to propagate error to caller.
	 */
}

static
void ufs_qcom_phy_qmp_v4_ctrl_rx_linecfg(struct ufs_qcom_phy *phy, bool ctrl)
{
	u32 temp;

	temp = readl_relaxed(phy->mmio + UFS_PHY_LINECFG_DISABLE);

	if (ctrl) /* enable RX LineCfg */
		temp &= ~UFS_PHY_RX_LINECFG_DISABLE_BIT;
	else /* disable RX LineCfg */
		temp |= UFS_PHY_RX_LINECFG_DISABLE_BIT;

	writel_relaxed(temp, phy->mmio + UFS_PHY_LINECFG_DISABLE);
	/* make sure that RX LineCfg config applied before we return */
	mb();
}

static inline void ufs_qcom_phy_qmp_v4_start_serdes(struct ufs_qcom_phy *phy)
{
	u32 tmp;

	tmp = readl_relaxed(phy->mmio + UFS_PHY_PHY_START);
	tmp &= ~MASK_SERDES_START;
	tmp |= (1 << OFFSET_SERDES_START);
	writel_relaxed(tmp, phy->mmio + UFS_PHY_PHY_START);
	/* Ensure register value is committed */
	mb();
}

static int ufs_qcom_phy_qmp_v4_is_pcs_ready(struct ufs_qcom_phy *phy_common)
{
	int err = 0;
	u32 val;

	err = readl_poll_timeout(phy_common->mmio + UFS_PHY_PCS_READY_STATUS,
		val, (val & MASK_PCS_READY), 10, 1000000);
	if (err) {
		dev_err(phy_common->dev, "%s: poll for pcs failed err = %d\n",
			__func__, err);
		goto out;
	}

out:
	return err;
}


static void ufs_qcom_phy_qmp_v4_dbg_register_dump(struct ufs_qcom_phy *phy)
{
	ufs_qcom_phy_dump_regs(phy, COM_BASE, COM_SIZE,
					"PHY QSERDES COM Registers ");
	ufs_qcom_phy_dump_regs(phy, PCS2_BASE, PCS2_SIZE,
					"PHY PCS2 Registers ");
	ufs_qcom_phy_dump_regs(phy, PHY_BASE, PHY_SIZE,
					"PHY Registers ");
	ufs_qcom_phy_dump_regs(phy, RX_BASE(0), RX_SIZE,
					"PHY RX0 Registers ");
	ufs_qcom_phy_dump_regs(phy, TX_BASE(0), TX_SIZE,
					"PHY TX0 Registers ");
	ufs_qcom_phy_dump_regs(phy, RX_BASE(1), RX_SIZE,
					"PHY RX1 Registers ");
	ufs_qcom_phy_dump_regs(phy, TX_BASE(1), TX_SIZE,
					"PHY TX1 Registers ");
}

static void ufs_qcom_phy_qmp_v4_dbg_register_save(struct ufs_qcom_phy *phy)
{
	ufs_qcom_phy_save_regs(phy, COM_BASE, COM_SIZE,
					"PHY QSERDES COM Registers ");
	ufs_qcom_phy_save_regs(phy, PCS2_BASE, PCS2_SIZE,
					"PHY PCS2 Registers ");
	ufs_qcom_phy_save_regs(phy, PHY_BASE, PHY_SIZE,
					"PHY Registers ");
	ufs_qcom_phy_save_regs(phy, RX_BASE(0), RX_SIZE,
					"PHY RX0 Registers ");
	ufs_qcom_phy_save_regs(phy, TX_BASE(0), TX_SIZE,
					"PHY TX0 Registers ");
	ufs_qcom_phy_save_regs(phy, RX_BASE(1), RX_SIZE,
					"PHY RX1 Registers ");
	ufs_qcom_phy_save_regs(phy, TX_BASE(1), TX_SIZE,
					"PHY TX1 Registers ");
}

static const struct phy_ops ufs_qcom_phy_qmp_v4_phy_ops = {
	.init		= ufs_qcom_phy_qmp_v4_init,
	.exit		= ufs_qcom_phy_qmp_v4_exit,
	.power_on	= ufs_qcom_phy_power_on,
	.power_off	= ufs_qcom_phy_power_off,
	.set_mode	= ufs_qcom_phy_qmp_v4_set_mode,
	.calibrate	= ufs_qcom_phy_qmp_v4_phy_calibrate,
	.owner		= THIS_MODULE,
};

static struct ufs_qcom_phy_specific_ops phy_v4_ops = {
	.start_serdes		= ufs_qcom_phy_qmp_v4_start_serdes,
	.is_physical_coding_sublayer_ready = ufs_qcom_phy_qmp_v4_is_pcs_ready,
	.set_tx_lane_enable	= ufs_qcom_phy_qmp_v4_set_tx_lane_enable,
	.ctrl_rx_linecfg	= ufs_qcom_phy_qmp_v4_ctrl_rx_linecfg,
	.power_control		= ufs_qcom_phy_qmp_v4_power_control,
	.dbg_register_dump	= ufs_qcom_phy_qmp_v4_dbg_register_dump,
	.dbg_register_save	= ufs_qcom_phy_qmp_v4_dbg_register_save,
};

static void ufs_qcom_phy_sun_put_clk(void *data)
{
	clk_put(data);
}

static int ufs_qcom_phy_sun_parent(struct device *dev, struct device_node *gcc,
				  struct clk *mux, struct clk **src, const char *name,
				  bool xo)
{
	struct clk *parent;
	int ret;

	if (clk_has_parent(mux, *src))
		return 0;

	/* Older Sun DTs name the XO pad and the three GCC branch outputs. */
	parent = of_clk_get_by_name(gcc, name);
	if (IS_ERR(parent))
		return PTR_ERR(parent);

	if (!clk_has_parent(mux, parent) ||
	    (xo ? !clk_is_match(clk_get_parent(parent), *src) :
		  !clk_is_match(clk_get_parent(*src), mux))) {
		clk_put(parent);
		return -EINVAL;
	}

	ret = devm_add_action_or_reset(dev, ufs_qcom_phy_sun_put_clk, parent);
	if (ret)
		return ret;

	devm_clk_put(dev, *src);
	*src = parent;
	return 0;
}

static int ufs_qcom_phy_sun_init_parents(struct ufs_qcom_phy *phy)
{
	struct device *dev = phy->dev;
	const struct {
		struct clk *mux;
		struct clk **src;
		const char *name;
	} lanes[] = {
		{ phy->rx_sym0_mux_clk, &phy->rx_sym0_phy_clk, "ufs_phy_rx_symbol_0_clk" },
		{ phy->rx_sym1_mux_clk, &phy->rx_sym1_phy_clk, "ufs_phy_rx_symbol_1_clk" },
		{ phy->tx_sym0_mux_clk, &phy->tx_sym0_phy_clk, "ufs_phy_tx_symbol_0_clk" },
	};
	struct of_phandle_args args;
	unsigned int i;
	int idx, ret;

	idx = of_property_match_string(dev->of_node, "clock-names", "rx_sym0_mux_clk");
	if (idx < 0)
		return idx;

	ret = of_parse_phandle_with_args(dev->of_node, "clocks", "#clock-cells", idx, &args);
	if (ret)
		return ret;

	if (!of_device_is_compatible(args.np, "qcom,sun-gcc")) {
		ret = -EINVAL;
		goto put_node;
	}

	ret = ufs_qcom_phy_sun_parent(dev, args.np, lanes[0].mux, &phy->ref_clk_src,
				     "bi_tcxo", true);
	if (ret)
		goto put_node;

	for (i = 0; i < ARRAY_SIZE(lanes); i++) {
		ret = ufs_qcom_phy_sun_parent(dev, args.np, lanes[i].mux, lanes[i].src,
					     lanes[i].name, false);
		if (ret)
			break;
		if (!clk_has_parent(lanes[i].mux, phy->ref_clk_src) ||
		    clk_is_match(*lanes[i].src, phy->ref_clk_src)) {
			ret = -EINVAL;
			break;
		}
	}

put_node:
	of_node_put(args.np);
	return ret;
}

static int ufs_qcom_phy_qmp_v4_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct phy *generic_phy;
	struct ufs_qcom_phy_qmp_v4 *phy;
	int err;

	phy = devm_kzalloc(dev, sizeof(*phy), GFP_KERNEL);
	if (!phy)
		return -ENOMEM;

	phy->common_cfg.dev = dev;
	strscpy(phy->common_cfg.name, UFS_PHY_NAME,
		sizeof(phy->common_cfg.name));

	err = ufs_qcom_phy_init_clks(&phy->common_cfg);
	if (err)
		return err;

	err = ufs_qcom_phy_sun_init_parents(&phy->common_cfg);
	if (err)
		return dev_err_probe(dev, err, "invalid UFS Hibern8 clocks\n");

	err = ufs_qcom_phy_init_vregulators(&phy->common_cfg);
	if (err)
		return err;

	generic_phy = ufs_qcom_phy_generic_probe(pdev, &phy->common_cfg,
				&ufs_qcom_phy_qmp_v4_phy_ops, &phy_v4_ops);

	return PTR_ERR_OR_ZERO(generic_phy);
}

static const struct of_device_id ufs_qcom_phy_qmp_v4_of_match[] = {
	{.compatible = "qcom,ufs-phy-qmp-v4-sun"},
	{},
};
MODULE_DEVICE_TABLE(of, ufs_qcom_phy_qmp_v4_of_match);

static struct platform_driver ufs_qcom_phy_qmp_v4_driver = {
	.probe = ufs_qcom_phy_qmp_v4_probe,
	.driver = {
		.of_match_table = ufs_qcom_phy_qmp_v4_of_match,
		.name = "ufs_qcom_phy_qmp_v4_sun",
	},
};

module_platform_driver(ufs_qcom_phy_qmp_v4_driver);

MODULE_DESCRIPTION("Universal Flash Storage (UFS) QCOM PHY QMP v4 SUN");
MODULE_LICENSE("GPL");
