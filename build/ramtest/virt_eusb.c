// SPDX-License-Identifier: GPL-2.0-only
/* Test-only power, reset and register providers for a diskless linux,dummy-virt guest. */
#include <linux/clk-provider.h>
#include <linux/io.h>
#include <linux/module.h>
#include <linux/of.h>
#include <linux/of_address.h>
#include <linux/of_platform.h>
#include <linux/platform_device.h>
#include <linux/regmap.h>
#include <linux/regulator/consumer.h>
#include <linux/regulator/driver.h>
#include <linux/regulator/machine.h>
#include <linux/reset-controller.h>
#include <linux/usb/phy.h>

#define MOCK_PHY_BASE	0x68000000
#define USB_HOST	BIT(0)
#define TARGET		"test,hummer-eusb2-virt"

struct supply {
	struct regulator_desc desc;
	int uv;
	int ua;
	bool on;
	int enables;
	int disables;
};

static const char * const names[] = { "refgen", "core", "analog", "low", "high" };
static struct supply rails[ARRAY_SIZE(names)];
static const int loads[] = { 7757, 7757, 5905, 32000, 3500 };
static const int voltages[] = { 880000, 880000, 1200000, 1800000, 3100000 };
static u8 pmic[256];
static int fail_reg = -1, skip_hits, fail_reset, polls, starts, stops;
static int fail_load = -1, fail_disable = -1, fail_enable = -1;
static int consumption[ARRAY_SIZE(rails)];
static int ready_at = 1, read_errors;
static bool attached;
static void __iomem *window;
static struct reset_controller_dev rc;

struct test_clk {
	struct clk_hw hw;
	int fail;
	bool prepared;
	bool enabled;
};

static struct test_clk clocks[2];
static unsigned long source_hz;

static struct test_clk *to_test_clk(struct clk_hw *hw)
{
	return container_of(hw, struct test_clk, hw);
}

static int test_prepare(struct clk_hw *hw)
{
	struct test_clk *c = to_test_clk(hw);

	if (c->fail == 1) {
		c->fail = 0;
		return -EREMOTEIO;
	}
	c->prepared = true;
	return 0;
}

static void test_unprepare(struct clk_hw *hw)
{
	to_test_clk(hw)->prepared = false;
}

static int test_enable(struct clk_hw *hw)
{
	struct test_clk *c = to_test_clk(hw);

	if (c->fail == 2) {
		c->fail = 0;
		return -EREMOTEIO;
	}
	c->enabled = true;
	return 0;
}

static void test_disable(struct clk_hw *hw)
{
	to_test_clk(hw)->enabled = false;
}

static unsigned long test_rate(struct clk_hw *hw, unsigned long parent_rate)
{
	return hw == &clocks[0].hw ? source_hz : 0;
}

static const struct clk_ops clock_ops = {
	.prepare = test_prepare,
	.unprepare = test_unprepare,
	.enable = test_enable,
	.disable = test_disable,
	.recalc_rate = test_rate,
};

static int setup_clocks(struct device *dev)
{
	static const char * const labels[] = { "virt-ref-clock", "virt-ref-gate" };
	struct clk_hw_onecell_data *data;
	int i, ret;
	u32 hz;

	ret = of_property_read_u32(dev->of_node, "clock-frequency", &hz);
	if (ret)
		return ret;
	source_hz = hz;
	data = devm_kzalloc(dev, struct_size(data, hws, ARRAY_SIZE(clocks)), GFP_KERNEL);
	if (!data)
		return -ENOMEM;
	data->num = ARRAY_SIZE(clocks);
	for (i = 0; i < data->num; i++) {
		struct clk_init_data init = {
			.name = labels[i],
			.ops = &clock_ops,
			.flags = CLK_GET_RATE_NOCACHE,
		};

		data->hws[i] = &clocks[i].hw;
		data->hws[i]->init = &init;
		ret = devm_clk_hw_register(dev, data->hws[i]);
		if (ret)
			return ret;
	}
	return devm_of_clk_add_hw_provider(dev, of_clk_hw_onecell_get, data);
}

static int mock_enable(struct regulator_dev *r)
{
	struct supply *s = rdev_get_drvdata(r);

	if (s->desc.id == fail_enable) {
		fail_enable = -1;
		return -EREMOTEIO;
	}
	s->enables++;
	s->on = true;
	return 0;
}

static int mock_disable(struct regulator_dev *r)
{
	struct supply *s = rdev_get_drvdata(r);

	if (s->desc.id == fail_disable) {
		fail_disable = -1;
		return -EREMOTEIO;
	}
	s->disables++;
	s->on = false;
	return 0;
}

static int mock_on(struct regulator_dev *r)
{
	struct supply *s = rdev_get_drvdata(r);

	return s->on;
}

static int mock_voltage(struct regulator_dev *r)
{
	struct supply *s = rdev_get_drvdata(r);

	return s->uv;
}

static int mock_set_voltage(struct regulator_dev *r, int min, int max, unsigned int *sel)
{
	struct supply *s = rdev_get_drvdata(r);

	if (max < min)
		return -EINVAL;
	s->uv = min;
	*sel = 0;
	return 0;
}

static int mock_load(struct regulator_dev *r, int ua)
{
	struct supply *s = rdev_get_drvdata(r);

	if (ua == consumption[s->desc.id] && s->desc.id == fail_load) {
		fail_load = -1;
		return -EREMOTEIO;
	}
	s->ua = ua;
	return 0;
}

static const struct regulator_ops supply_ops = {
	.enable = mock_enable,
	.disable = mock_disable,
	.is_enabled = mock_on,
	.get_voltage = mock_voltage,
	.set_voltage = mock_set_voltage,
	.set_load = mock_load,
};

static int setup_supplies(struct device *dev)
{
	int i;

	for (i = 0; i < ARRAY_SIZE(rails); i++) {
		struct supply *s = &rails[i];
		struct regulator_init_data init = {};
		struct regulator_config cfg = {};
		struct regulator_dev *r;

		s->uv = voltages[i];
		s->desc.name = names[i];
		s->desc.id = i;
		s->desc.ops = &supply_ops;
		s->desc.type = REGULATOR_VOLTAGE;
		s->desc.owner = THIS_MODULE;
		s->desc.n_voltages = 1;
		init.constraints.name = names[i];
		init.constraints.valid_ops_mask = REGULATOR_CHANGE_STATUS |
						 REGULATOR_CHANGE_VOLTAGE |
						 REGULATOR_CHANGE_DRMS;
		init.constraints.min_uV = voltages[i];
		init.constraints.max_uV = voltages[i] + 30000;
		cfg.of_node = of_get_child_by_name(dev->of_node, names[i]);
		if (!cfg.of_node)
			return -ENODEV;
		cfg.dev = dev;
		cfg.init_data = &init;
		cfg.driver_data = s;
		r = devm_regulator_register(dev, &s->desc, &cfg);
		of_node_put(cfg.of_node);
		if (IS_ERR(r))
			return dev_err_probe(dev, PTR_ERR(r), "register %s\n", names[i]);
	}
	return 0;
}

static int mock_assert(struct reset_controller_dev *controller, unsigned long id)
{
	starts++;
	if (fail_reset == 1) {
		fail_reset = 0;
		return -EREMOTEIO;
	}
	return 0;
}

static int mock_deassert(struct reset_controller_dev *controller, unsigned long id)
{
	stops++;
	if (fail_reset == 2) {
		fail_reset = 0;
		return -EREMOTEIO;
	}
	return 0;
}

static const struct reset_control_ops resets = {
	.assert = mock_assert,
	.deassert = mock_deassert,
};

static int mock_read(void *data, unsigned int reg, unsigned int *val)
{
	if (reg >= ARRAY_SIZE(pmic))
		return -EINVAL;
	if (reg == 8) {
		polls++;
		if (polls > 5 || (read_errors & BIT(polls - 1)))
			return -EREMOTEIO;
		*val = polls == ready_at ? 0x80 : 0;
	} else {
		*val = pmic[reg];
	}
	return 0;
}

static int mock_write(void *data, unsigned int reg, unsigned int val)
{
	if (reg >= ARRAY_SIZE(pmic))
		return -EINVAL;
	if (reg == fail_reg) {
		if (!skip_hits) {
			fail_reg = -1;
			return -EREMOTEIO;
		}
		skip_hits--;
	}
	pmic[reg] = val;
	return 0;
}

static const struct regmap_config map_cfg = {
	.reg_bits = 16,
	.val_bits = 8,
	.max_register = 255,
	.use_single_read = true,
	.use_single_write = true,
	.reg_read = mock_read,
	.reg_write = mock_write,
};

static int virt_eusb_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct device_node *mem;
	struct resource res;
	struct regmap *map;
	int err;

	if (!of_device_is_compatible(of_root, "linux,dummy-virt") ||
	    !of_property_read_bool(dev->of_node, "test,ram-only"))
		return -ENODEV;
	mem = of_parse_phandle(dev->of_node, "memory-region", 0);
	if (!mem)
		return -ENODEV;
	err = of_address_to_resource(mem, 0, &res);
	if (!of_property_read_bool(mem, "no-map"))
		err = -EINVAL;
	of_node_put(mem);
	if (err || res.start != MOCK_PHY_BASE || resource_size(&res) != 0x2000)
		return -EINVAL;
	window = devm_ioremap(dev, res.start, resource_size(&res));
	if (!window)
		return -ENOMEM;
	map = devm_regmap_init(dev, NULL, NULL, &map_cfg);
	if (IS_ERR(map))
		return PTR_ERR(map);
	err = setup_clocks(dev);
	if (err)
		return err;
	err = setup_supplies(dev);
	if (err)
		return err;
	rc.owner = THIS_MODULE;
	rc.ops = &resets;
	rc.nr_resets = 1;
	rc.dev = dev;
	rc.of_node = dev->of_node;
	err = devm_reset_controller_register(dev, &rc);
	if (err)
		return err;
	err = devm_of_platform_populate(dev);
	if (err)
		return err;
	attached = true;
	pr_info("VIRT_EUSB providers bound\n");
	return 0;
}

static const struct of_device_id ids[] = {
	{ .compatible = TARGET },
	{}
};

static void virt_eusb_remove(struct platform_device *pdev)
{
	attached = false;
}

static struct platform_driver virt_eusb_driver = {
	.probe = virt_eusb_probe,
	.remove = virt_eusb_remove,
	.driver = { .name = "virt-eusb", .of_match_table = ids },
};

static bool votes(bool active)
{
	int i;

	for (i = 0; i < ARRAY_SIZE(rails); i++) {
		struct supply *s = &rails[i];
		int expected = active ? loads[i] : 0;
		bool on = active || consumption[i];

		if (s->on != on || s->ua != expected + consumption[i] ||
		    s->enables != s->disables + on) {
			pr_err("VIRT_EUSB unexpected %s active=%d load=%d %d/%d want=%d\n",
			       names[i], s->on, s->ua, s->enables, s->disables, active);
			return false;
		}
	}
	return !!(readl(window + 0x1000) & 1) == active;
}

static int start_phy(struct usb_phy *phy)
{
	polls = 0;
	return usb_phy_init(phy);
}

static bool check_step(bool ok, int line)
{
	if (!ok)
		pr_err("VIRT_EUSB FAIL line %d\n", line);
	return ok;
}

#define EXPECT(expr) check_step(!!(expr), __LINE__)

static bool clock_votes(bool src, bool gate)
{
	return clocks[0].prepared == src && clocks[0].enabled == src &&
		clocks[1].prepared == gate && clocks[1].enabled == gate;
}

static int clock_errors(struct usb_phy *phy)
{
	int i, step;

	for (i = 0; i < ARRAY_SIZE(clocks); i++) {
		for (step = 1; step <= 2; step++) {
			clocks[i].fail = step;
			if (!EXPECT(start_phy(phy) == -EREMOTEIO && !clocks[i].fail))
				return -EINVAL;
			if (!EXPECT(votes(false) && clock_votes(false, false)))
				return -EINVAL;
			if (!EXPECT(!start_phy(phy) && votes(true) && clock_votes(true, true)))
				return -EINVAL;
			if (!EXPECT(!usb_phy_notify_connect(phy, USB_SPEED_HIGH)))
				return -EINVAL;
			clocks[i].fail = step;
			if (i == 1) {
				if (!EXPECT(usb_phy_set_suspend(phy, 1) == -EREMOTEIO))
					return -EINVAL;
				if (!EXPECT(!clocks[i].fail && clock_votes(true, true)))
					return -EINVAL;
			}
			if (!EXPECT(!usb_phy_set_suspend(phy, 1) && clock_votes(false, true)))
				return -EINVAL;
			if (i == 0) {
				if (!EXPECT(usb_phy_set_suspend(phy, 0) == -EREMOTEIO))
					return -EINVAL;
				if (!EXPECT(!clocks[i].fail && clock_votes(false, true)))
					return -EINVAL;
			}
			if (!EXPECT(votes(true) && !usb_phy_set_suspend(phy, 0)))
				return -EINVAL;
			if (!EXPECT(clock_votes(true, true)))
				return -EINVAL;
			if (!EXPECT(!usb_phy_notify_disconnect(phy, USB_SPEED_HIGH)))
				return -EINVAL;
			if (!EXPECT(!usb_phy_set_suspend(phy, 1) && votes(false)))
				return -EINVAL;
			if (!EXPECT(clock_votes(false, false)))
				return -EINVAL;
		}
	}
	pr_info("VIRT_EUSB PASS eight clock failures and retries\n");
	return 0;
}

static int reference_rates(struct usb_phy *phy)
{
	static const unsigned long invalid[] = { 0, 24000000, 76800000 };
	unsigned long saved = source_hz;
	u32 fsel = saved == 38400000 ? 0x60 : 0x40;
	int role, hot, i;

	for (role = 0; role < 2; role++) {
		for (hot = 0; hot < 2; hot++) {
			for (i = 0; i < ARRAY_SIZE(invalid); i++) {
				int ret;

				phy->flags = role ? USB_HOST : 0;
				if (hot && !EXPECT(!start_phy(phy)))
					return -EINVAL;
				writel(0x10, window + 0x54);
				source_hz = invalid[i];
				ret = start_phy(phy);
				source_hz = saved;
				if (!EXPECT(ret == -EINVAL && votes(hot) && clock_votes(hot, hot)))
					return -EINVAL;
				if (!EXPECT((readl(window + 0x54) & GENMASK(6, 4)) == 0x10))
					return -EINVAL;
				if (!EXPECT(!start_phy(phy) && votes(true)))
					return -EINVAL;
				if (!EXPECT(clock_votes(true, true)))
					return -EINVAL;
				if (!EXPECT((readl(window + 0x54) & GENMASK(6, 4)) == fsel))
					return -EINVAL;
				phy->flags = 0;
				if (!EXPECT(!usb_phy_set_suspend(phy, 1) && votes(false)))
					return -EINVAL;
				if (!EXPECT(clock_votes(false, false)))
					return -EINVAL;
			}
		}
	}
	pr_info("VIRT_EUSB PASS twelve unsupported rates and retries\n");
	return 0;
}

static int basic(struct usb_phy *phy)
{
	u32 fsel = 0;
	int i;

	if (!EXPECT(votes(false)))
		return -EINVAL;
	for (i = 0; i < 4; i++) {
		phy->flags = i % 2 ? USB_HOST : 0;
		ready_at = i + 1;
		writel(0, window + 0x54);
		if (!EXPECT(!start_phy(phy)))
			return -EINVAL;
		if (!i)
			fsel = readl(window + 0x54) & GENMASK(6, 4);
		if (!EXPECT(fsel && (readl(window + 0x54) & GENMASK(6, 4)) == fsel))
			return -EINVAL;
		if (!EXPECT(votes(true) && polls == ready_at && pmic[0x46] == 0x80))
			return -EINVAL;
		if (i % 2) {
			if (!EXPECT(pmic[0x51] == 7 && pmic[0x52] == 2 && pmic[0x53] == 7))
				return -EINVAL;
			if (!EXPECT(pmic[0x54] == 1 && !pmic[0x55] && pmic[0x57] == 1))
				return -EINVAL;
		} else {
			if (!EXPECT(pmic[0x51] == 14 && pmic[0x52] == 7 && pmic[0x53] == 7))
				return -EINVAL;
			if (!EXPECT(pmic[0x54] == 4 && pmic[0x55] == 2 && pmic[0x57] == 3))
				return -EINVAL;
		}
		if (!EXPECT(pmic[0xe8] == pmic[0xed] && pmic[0xe8] == (i % 2 ? 0x40 : 0)))
			return -EINVAL;
		if (!EXPECT(readl(window + 0x1a8) & 0x80))
			return -EINVAL;
		if (!EXPECT(!start_phy(phy) && votes(true)))
			return -EINVAL;
		if (!EXPECT(!usb_phy_notify_connect(phy, USB_SPEED_HIGH)))
			return -EINVAL;
		if (!EXPECT(!usb_phy_set_suspend(phy, 1) && votes(true)))
			return -EINVAL;
		if (!EXPECT(!usb_phy_set_suspend(phy, 0)))
			return -EINVAL;
		if (!EXPECT(!usb_phy_notify_disconnect(phy, USB_SPEED_HIGH)))
			return -EINVAL;
		phy->flags = 0;
		if (!EXPECT(!usb_phy_set_suspend(phy, 1) && votes(false)))
			return -EINVAL;
		if (!EXPECT(!usb_phy_set_suspend(phy, 1) && votes(false)))
			return -EINVAL;
	}
	ready_at = 1;
	if (!EXPECT(starts == stops))
		return -EINVAL;
	pr_info("VIRT_EUSB PASS M31 FSEL=%x in both roles\n", fsel);
	pr_info("VIRT_EUSB PASS device and host, repeated init, bus suspend and detach\n");
	return 0;
}

static int writes(struct usb_phy *phy)
{
	static const int offsets[] = {
		0x46, 0x51, 0x52, 0x53, 0x54, 0x55, 0x57, 0xe8, 0xed,
		0x51, 0x52, 0x53, 0x54, 0x55, 0x57, 0xe8, 0xed,
	};
	int i, hot;

	for (hot = 0; hot < 2; hot++) {
		for (i = 0; i < ARRAY_SIZE(offsets); i++) {
			int ret, count;

			phy->flags = 0;
			if (hot)
				if (!EXPECT(!start_phy(phy)))
					return -EINVAL;
			phy->flags = i < 15 ? USB_HOST : 0;
			pmic[0x46] = 0;
			pmic[0xe8] = i < 15 ? 0 : 0x40;
			pmic[0xed] = pmic[0xe8];
			skip_hits = i >= 9 && i < 15;
			count = starts;
			fail_reg = offsets[i];
			ret = start_phy(phy);
			if (!EXPECT(fail_reg < 0 && ret == -EREMOTEIO && !polls && count == starts))
				return -EINVAL;
			if (!EXPECT(votes(hot)))
				return -EINVAL;
			if (!EXPECT(!start_phy(phy) && votes(true)))
				return -EINVAL;
			phy->flags = 0;
			if (!EXPECT(!usb_phy_set_suspend(phy, 1) && votes(false)))
				return -EINVAL;
		}
	}
	pr_info("VIRT_EUSB PASS 34 PMIC write failures and retries\n");
	return 0;
}

static int check_reads(struct usb_phy *phy)
{
	static const struct {
		int ready;
		int errors;
		int expected;
	} cases[] = {
		{ 5, 0, 0 },
		{ 5, 0x0f, 0 },
		{ 0, 0, -ETIMEDOUT },
		{ 2, BIT(1), -ETIMEDOUT },
		{ 0, 0x0f, -ETIMEDOUT },
		{ 5, BIT(4), -EREMOTEIO },
		{ 0, 0x1f, -EREMOTEIO },
	};
	int i, hot;

	for (hot = 0; hot < 2; hot++) {
		for (i = 0; i < ARRAY_SIZE(cases); i++) {
			int before, ret;

			if (hot)
				if (!EXPECT(!start_phy(phy)))
					return -EINVAL;
			ready_at = cases[i].ready;
			read_errors = cases[i].errors;
			before = starts;
			ret = start_phy(phy);
			if (!EXPECT(polls == 5 && ret == cases[i].expected))
				return -EINVAL;
			if (!EXPECT(starts == before + !ret && votes(hot || !ret)))
				return -EINVAL;
			read_errors = 0;
			ready_at = 1;
			if (!EXPECT(!start_phy(phy) && votes(true)))
				return -EINVAL;
			if (!EXPECT(!usb_phy_set_suspend(phy, 1) && votes(false)))
				return -EINVAL;
		}
	}
	pr_info("VIRT_EUSB PASS 14 status read outcomes and retries\n");
	return 0;
}

static int reset_paths(struct usb_phy *phy)
{
	int step, hot;

	for (hot = 0; hot < 2; hot++) {
		for (step = 1; step <= 2; step++) {
			int ret, before;

			if (hot)
				if (!EXPECT(!start_phy(phy)))
					return -EINVAL;
			writel(0x35, window + 0x1a8);
			fail_reset = step;
			before = stops;
			ret = start_phy(phy);
			pr_info("VIRT_EUSB reset hot=%d step=%d status=%d deassert=%d se0=%x\n",
				hot, step, ret, stops - before, readl(window + 0x1a8));
			if (!EXPECT(!fail_reset && ret == -EREMOTEIO && votes(hot)))
				return -EINVAL;
			if (!EXPECT(stops - before == step - 1))
				return -EINVAL;
			if (!EXPECT(readl(window + 0x1a8) == 0x35))
				return -EINVAL;
			if (!EXPECT(!start_phy(phy) && votes(true)))
				return -EINVAL;
			if (!EXPECT(readl(window + 0x1a8) == 0xb5))
				return -EINVAL;
			if (!EXPECT(!usb_phy_set_suspend(phy, 1) && votes(false)))
				return -EINVAL;
		}
	}
	pr_info("VIRT_EUSB PASS reset errors, retry without stale votes\n");
	return 0;
}

static int power_paths(struct usb_phy *phy, int mode)
{
	int id, retry;

	for (retry = 0; retry < 2; retry++) {
		for (id = 0; id < ARRAY_SIZE(rails); id++) {
			int ret;

			if (!EXPECT(votes(false)))
				return -EINVAL;
			if (mode == 0) {
				fail_enable = id;
				ret = start_phy(phy);
				if (!EXPECT(fail_enable < 0))
					return -EINVAL;
			} else {
				if (!EXPECT(!start_phy(phy) && votes(true)))
					return -EINVAL;
				if (mode == 1)
					fail_load = id;
				if (mode == 2)
					fail_disable = id;
				ret = usb_phy_set_suspend(phy, 1);
				if (!EXPECT(fail_load < 0 && fail_disable < 0))
					return -EINVAL;
			}
			pr_info("VIRT_EUSB power %s mode=%d status=%d enabled=%d load=%d refs=%d\n",
				names[id], mode, ret, rails[id].on, rails[id].ua,
				rails[id].enables - rails[id].disables);
			if (!EXPECT(ret == -EREMOTEIO))
				return -EINVAL;
			if (!mode && !EXPECT(votes(false)))
				return -EINVAL;
			if (retry) {
				if (!EXPECT(!usb_phy_set_suspend(phy, 1) && votes(false)))
					return -EINVAL;
				if (!EXPECT(!usb_phy_set_suspend(phy, 1) && votes(false)))
					return -EINVAL;
			}
			if (!EXPECT(!start_phy(phy) && votes(true)))
				return -EINVAL;
			if (!EXPECT(!usb_phy_set_suspend(phy, 1) && votes(false)))
				return -EINVAL;
		}
	}
	pr_info("VIRT_EUSB PASS power path %d on all five supplies\n", mode);
	return 0;
}

static int check_shared_loads(struct usb_phy *phy)
{
	int id;

	if (!EXPECT(votes(false)))
		return -EINVAL;
	for (id = 0; id < ARRAY_SIZE(rails); id++) {
		if (!EXPECT(!start_phy(phy) && votes(true)))
			return -EINVAL;
		fail_load = id;
		if (!EXPECT(usb_phy_set_suspend(phy, 1) == -EREMOTEIO))
			return -EINVAL;
		if (!EXPECT(fail_load == -1 && rails[id].on))
			return -EINVAL;
		if (!EXPECT(rails[id].ua == loads[id] + consumption[id]))
			return -EINVAL;
		if (!EXPECT(!usb_phy_set_suspend(phy, 1) && votes(false)))
			return -EINVAL;
		if (!EXPECT(!start_phy(phy) && votes(true)))
			return -EINVAL;
		if (!EXPECT(!usb_phy_set_suspend(phy, 1) && votes(false)))
			return -EINVAL;
	}
	return 0;
}

static int shared(struct usb_phy *phy)
{
	struct regulator *hold[ARRAY_SIZE(rails)];
	int i, ret;

	if (!EXPECT(votes(false)))
		return -EINVAL;
	for (i = 0; i < ARRAY_SIZE(rails); ++i) {
		hold[i] = regulator_get(NULL, names[i]);
		if (IS_ERR(hold[i])) {
			ret = PTR_ERR(hold[i]);
			goto out;
		}
		consumption[i] = 500 + i;
		ret = regulator_set_load(hold[i], consumption[i]);
		if (!ret)
			ret = regulator_enable(hold[i]);
		if (ret) {
			consumption[i] = 0;
			regulator_put(hold[i]);
			goto out;
		}
	}
	ret = check_shared_loads(phy);
out:
	while (i--) {
		int err = regulator_disable(hold[i]);

		if (err && !ret)
			ret = err;
		consumption[i] = 0;
		regulator_put(hold[i]);
	}
	if (ret)
		return ret;
	if (!EXPECT(votes(false)))
		return -EINVAL;
	pr_info("VIRT_EUSB PASS five independent regulator consumers retained\n");
	return 0;
}

static int tuning(struct usb_phy *phy, bool changed)
{
	static const u32 offsets[] = { 0x16c, 0x17c, 0x168, 0x15c };
	static const u32 expected[] = { 0x2c, 0x2e, 0x25, 0x26 };
	static const u32 defaults[] = { 0x20, 0x27, 0x20, 0x24 };
	int i;

	for (i = 0; i < ARRAY_SIZE(offsets); i++)
		writel(0x24, window + offsets[i]);
	writel(0x35, window + 0x1a8);
	if (!EXPECT(!start_phy(phy) && votes(true)))
		return -EINVAL;
	if (!EXPECT(readl(window + 0x1a8) == 0xb5))
		return -EINVAL;
	for (i = 0; i < ARRAY_SIZE(offsets); i++)
		if (!EXPECT(readl(window + offsets[i]) ==
			    (changed ? expected[i] : defaults[i])))
			return -EINVAL;
	if (!EXPECT(!usb_phy_set_suspend(phy, 1) && votes(false)))
		return -EINVAL;
	pr_info("VIRT_EUSB PASS four debug tunings changed=%d, SE0 retained\n", changed);
	return 0;
}

static int run_test(struct usb_phy *phy, const char *value)
{
	if (sysfs_streq(value, "basic"))
		return basic(phy);
	if (sysfs_streq(value, "clocks"))
		return clock_errors(phy);
	if (sysfs_streq(value, "rates"))
		return reference_rates(phy);
	if (sysfs_streq(value, "writes"))
		return writes(phy);
	if (sysfs_streq(value, "reads"))
		return check_reads(phy);
	if (sysfs_streq(value, "shared"))
		return shared(phy);
	if (sysfs_streq(value, "tuned"))
		return tuning(phy, true);
	if (sysfs_streq(value, "default"))
		return tuning(phy, false);
	if (sysfs_streq(value, "reset"))
		return reset_paths(phy);
	if (sysfs_streq(value, "enable"))
		return power_paths(phy, 0);
	if (sysfs_streq(value, "load"))
		return power_paths(phy, 1);
	if (sysfs_streq(value, "disable"))
		return power_paths(phy, 2);
	return -EINVAL;
}

static int execute(const char *value, const struct kernel_param *kp)
{
	struct usb_phy *phy;
	int ret;

	if (!attached || !of_device_is_compatible(of_root, "linux,dummy-virt"))
		return -ENODEV;
	phy = usb_get_phy(USB_PHY_TYPE_USB2);
	if (IS_ERR(phy))
		return PTR_ERR(phy);
	if (of_device_is_compatible(phy->dev->of_node, "qcom,usb-m31-eusb2-phy") &&
	    of_property_read_bool(phy->dev->of_node, "test,ram-only"))
		ret = run_test(phy, value);
	else
		ret = -EINVAL;
	usb_put_phy(phy);
	return ret;
}

static const struct kernel_param_ops test_ops = {
	.set = execute,
};

module_param_cb(test_case, &test_ops, NULL, 0200);
module_platform_driver(virt_eusb_driver);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("Hummer USB regression test, QEMU dummy-virt only");
