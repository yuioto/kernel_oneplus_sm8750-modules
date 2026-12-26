// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2016-2021, The Linux Foundation. All rights reserved.
 * Copyright (c) 2022-2024, Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/gpio.h>
#include <linux/io.h>
#include <linux/module.h>
#include <linux/of.h>
#include <linux/pinctrl/pinconf-generic.h>
#include <linux/pinctrl/pinconf.h>
#include <linux/pinctrl/pinmux.h>
#include <linux/platform_device.h>
#include <linux/slab.h>
#include <linux/types.h>
#include <linux/bitfield.h>
#include <linux/clk.h>
#include <linux/bitops.h>
#include <linux/delay.h>
#include <soc/snd_event.h>
#include <dsp/digital-cdc-rsc-mgr.h>
#include <linux/pm_runtime.h>
#include <dsp/audio_notifier.h>
#include <linux/gpio/driver.h>

#include "core.h"
#include "pinctrl-utils.h"

#define LPI_AUTO_SUSPEND_DELAY           100 /* delay in msec */
#define LPI_ADDRESS_SIZE		0x20000
#define LPI_SLEW_OFFSET_INVALID		U32_MAX
#define LPI_SLEW_RATE_MAX		3U

#define LPI_CONFIG			0x0
#define LPI_PULL			GENMASK(1, 0)
#define LPI_FUNCTION			GENMASK(5, 2)
#define LPI_DRIVE			GENMASK(8, 6)
#define LPI_OUTPUT_ENABLE		BIT(9)
#define LPI_DATA			0x4
#define LPI_INPUT			BIT(0)
#define LPI_OUTPUT			BIT(1)

#define LPI_GPIO_BIAS_DISABLE		0
#define LPI_GPIO_PULL_DOWN		1
#define LPI_GPIO_KEEPER			2
#define LPI_GPIO_PULL_UP		3

struct lpi_gpio_pad {
	void __iomem *base;
	void __iomem *slew;
	u32 shift;
};

struct lpi_gpio_state {
	struct device *dev;
	struct pinctrl_dev *ctrl;
	struct gpio_chip chip;
	struct clk *core;
	struct clk *audio;
	struct mutex lock;
	struct notifier_block service_nb;
	bool voted;
	bool online;
	bool removing;
	bool reset_pending;
};

static const char *const lpi_gpio_groups[] = {
	"gpio0", "gpio1", "gpio2", "gpio3", "gpio4", "gpio5", "gpio6", "gpio7",
	"gpio8", "gpio9", "gpio10", "gpio11", "gpio12", "gpio13", "gpio14",
	"gpio15", "gpio16", "gpio17", "gpio18", "gpio19", "gpio20", "gpio21",
	"gpio22", "gpio23", "gpio24", "gpio25", "gpio26", "gpio27", "gpio28",
	"gpio29", "gpio30", "gpio31",
};

static const char *const lpi_gpio_functions[] = {
	"gpio", "func1", "func2", "func3", "func4", "func5",
};

static int lpi_vote(struct lpi_gpio_state *state)
{
	int ret;

	lockdep_assert_held(&state->lock);
	if (!state->online || state->removing)
		return -ENETRESET;
	if (state->voted)
		return 0;
	ret = digital_cdc_rsc_mgr_hw_vote_enable(state->core ?: state->audio, state->dev);
	if (!ret)
		state->voted = true;
	return ret;
}

static void lpi_unvote(struct lpi_gpio_state *state)
{
	lockdep_assert_held(&state->lock);
	if (state->voted) {
		digital_cdc_rsc_mgr_hw_vote_disable(state->core ?: state->audio, state->dev);
		state->voted = false;
	}
}

static int lpi_begin(struct lpi_gpio_state *state)
{
	int ret = pm_runtime_resume_and_get(state->dev);

	if (ret < 0)
		return ret;
	mutex_lock(&state->lock);
	ret = lpi_vote(state);
	if (ret) {
		mutex_unlock(&state->lock);
		pm_runtime_put_autosuspend(state->dev);
	}
	return ret;
}

static void lpi_end(struct lpi_gpio_state *state)
{
	mutex_unlock(&state->lock);
	pm_runtime_put_autosuspend(state->dev);
}

static int lpi_gpio_get_groups_count(struct pinctrl_dev *pctldev)
{
	/* Every PIN is a group */
	return pctldev->desc->npins;
}

static const char *lpi_gpio_get_group_name(struct pinctrl_dev *pctldev,
					   unsigned int pin)
{
	return pctldev->desc->pins[pin].name;
}

static int lpi_gpio_get_group_pins(struct pinctrl_dev *pctldev,
				   unsigned int pin,
				   const unsigned int **pins,
				   unsigned int *num_pins)
{
	*pins = &pctldev->desc->pins[pin].number;
	*num_pins = 1;
	return 0;
}

static const struct pinctrl_ops lpi_gpio_pinctrl_ops = {
	.get_groups_count	= lpi_gpio_get_groups_count,
	.get_group_name		= lpi_gpio_get_group_name,
	.get_group_pins		= lpi_gpio_get_group_pins,
	.dt_node_to_map		= pinconf_generic_dt_node_to_map_group,
	.dt_free_map		= pinctrl_utils_free_map,
};

static int lpi_gpio_get_functions_count(struct pinctrl_dev *pctldev)
{
	return ARRAY_SIZE(lpi_gpio_functions);
}

static const char *lpi_gpio_get_function_name(struct pinctrl_dev *pctldev,
					      unsigned int function)
{
	return lpi_gpio_functions[function];
}

static int lpi_gpio_get_function_groups(struct pinctrl_dev *pctldev,
					unsigned int function,
					const char *const **groups,
					unsigned *const num_qgroups)
{
	*groups = lpi_gpio_groups;
	*num_qgroups = pctldev->desc->npins;
	return 0;
}

static int lpi_gpio_set_mux(struct pinctrl_dev *pctldev, unsigned int function,
			    unsigned int pin)
{
	struct lpi_gpio_state *state = pinctrl_dev_get_drvdata(pctldev);
	struct lpi_gpio_pad *pad = pctldev->desc->pins[pin].drv_data;
	int ret;
	u32 cfg;

	if (function >= ARRAY_SIZE(lpi_gpio_functions))
		return -EINVAL;
	ret = lpi_begin(state);
	if (ret)
		return ret;
	cfg = ioread32(pad->base + LPI_CONFIG);
	cfg = (cfg & ~LPI_FUNCTION) | FIELD_PREP(LPI_FUNCTION, function);
	iowrite32(cfg, pad->base + LPI_CONFIG);
	lpi_end(state);
	return 0;
}

static const struct pinmux_ops lpi_gpio_pinmux_ops = {
	.get_functions_count	= lpi_gpio_get_functions_count,
	.get_function_name	= lpi_gpio_get_function_name,
	.get_function_groups	= lpi_gpio_get_function_groups,
	.set_mux		= lpi_gpio_set_mux,
};

static int lpi_config_get(struct pinctrl_dev *pctldev,
			  unsigned int pin, unsigned long *config)
{
	struct lpi_gpio_state *state = pinctrl_dev_get_drvdata(pctldev);
	struct lpi_gpio_pad *pad = pctldev->desc->pins[pin].drv_data;
	unsigned int param = pinconf_to_config_param(*config);
	u32 cfg, arg = 1;
	int ret;

	ret = lpi_begin(state);
	if (ret)
		return ret;
	cfg = ioread32(pad->base + LPI_CONFIG);
	switch (param) {
	case PIN_CONFIG_BIAS_DISABLE:
		arg = (cfg & LPI_PULL) == LPI_GPIO_BIAS_DISABLE;
		break;
	case PIN_CONFIG_BIAS_PULL_DOWN:
		arg = (cfg & LPI_PULL) == LPI_GPIO_PULL_DOWN;
		break;
	case PIN_CONFIG_BIAS_BUS_HOLD:
		arg = (cfg & LPI_PULL) == LPI_GPIO_KEEPER;
		break;
	case PIN_CONFIG_BIAS_PULL_UP:
		arg = (cfg & LPI_PULL) == LPI_GPIO_PULL_UP;
		break;
	case PIN_CONFIG_INPUT_ENABLE:
		arg = !(cfg & LPI_OUTPUT_ENABLE);
		break;
	case PIN_CONFIG_LEVEL:
		if (!(cfg & LPI_OUTPUT_ENABLE))
			ret = -EINVAL;
		else
			arg = !!(ioread32(pad->base + LPI_DATA) & LPI_OUTPUT);
		break;
	case PIN_CONFIG_DRIVE_STRENGTH:
		arg = (FIELD_GET(LPI_DRIVE, cfg) + 1) * 2;
		break;
	case PIN_CONFIG_SLEW_RATE:
		if (!pad->slew)
			ret = -ENOTSUPP;
		else
			arg = (ioread32(pad->slew) >> pad->shift) & LPI_SLEW_RATE_MAX;
		break;
	default:
		ret = -ENOTSUPP;
	}
	lpi_end(state);
	if (ret)
		return ret;
	if (!arg && param != PIN_CONFIG_LEVEL && param != PIN_CONFIG_SLEW_RATE)
		return -EINVAL;
	*config = pinconf_to_config_packed(param, arg);
	return 0;
}

static int lpi_config_set(struct pinctrl_dev *pctldev, unsigned int pin,
			  unsigned long *configs, unsigned int nconfs)
{
	struct lpi_gpio_state *state = pinctrl_dev_get_drvdata(pctldev);
	struct lpi_gpio_pad *pad = pctldev->desc->pins[pin].drv_data;
	u32 mask = 0, fields = 0, slew_mask = 0, slew = 0, cfg;
	bool high = false;
	unsigned int i;
	int ret;

	for (i = 0; i < nconfs; i++) {
		u32 param = pinconf_to_config_param(configs[i]);
		u32 arg = pinconf_to_config_argument(configs[i]);

		switch (param) {
		case PIN_CONFIG_BIAS_DISABLE:
			fields &= ~LPI_PULL;
			mask |= LPI_PULL;
			break;
		case PIN_CONFIG_BIAS_PULL_DOWN:
			fields = (fields & ~LPI_PULL) | LPI_GPIO_PULL_DOWN;
			mask |= LPI_PULL;
			break;
		case PIN_CONFIG_BIAS_BUS_HOLD:
			fields = (fields & ~LPI_PULL) | LPI_GPIO_KEEPER;
			mask |= LPI_PULL;
			break;
		case PIN_CONFIG_BIAS_PULL_UP:
			fields = (fields & ~LPI_PULL) | LPI_GPIO_PULL_UP;
			mask |= LPI_PULL;
			break;
		case PIN_CONFIG_INPUT_ENABLE:
			fields &= ~LPI_OUTPUT_ENABLE;
			mask |= LPI_OUTPUT_ENABLE;
			break;
		case PIN_CONFIG_LEVEL:
			fields |= LPI_OUTPUT_ENABLE;
			mask |= LPI_OUTPUT_ENABLE;
			high = !!arg;
			break;
		case PIN_CONFIG_DRIVE_STRENGTH:
			arg = clamp(arg, 2U, 16U) / 2 - 1;
			fields = (fields & ~LPI_DRIVE) | FIELD_PREP(LPI_DRIVE, arg);
			mask |= LPI_DRIVE;
			break;
		case PIN_CONFIG_SLEW_RATE:
			if (!pad->slew)
				return -ENOTSUPP;
			if (arg > LPI_SLEW_RATE_MAX)
				return -EINVAL;
			slew_mask = LPI_SLEW_RATE_MAX << pad->shift;
			slew = arg << pad->shift;
			break;
		default:
			return -ENOTSUPP;
		}
	}

	ret = lpi_begin(state);
	if (ret)
		return ret;
	if (slew_mask) {
		if (pad->slew == pad->base + LPI_CONFIG) {
			mask |= slew_mask;
			fields |= slew;
		} else {
			cfg = ioread32(pad->slew);
			iowrite32((cfg & ~slew_mask) | slew, pad->slew);
		}
	}
	/* Program the output latch before enabling the driver, including low. */
	if (fields & LPI_OUTPUT_ENABLE)
		iowrite32(high ? LPI_OUTPUT : 0, pad->base + LPI_DATA);
	if (mask) {
		cfg = ioread32(pad->base + LPI_CONFIG);
		iowrite32((cfg & ~mask) | fields, pad->base + LPI_CONFIG);
	}
	lpi_end(state);
	return 0;
}

static const struct pinconf_ops lpi_gpio_pinconf_ops = {
	.is_generic			= true,
	.pin_config_group_get		= lpi_config_get,
	.pin_config_group_set		= lpi_config_set,
};

static int lpi_gpio_direction_input(struct gpio_chip *chip, unsigned int pin)
{
	struct lpi_gpio_state *state = gpiochip_get_data(chip);
	unsigned long config;

	config = pinconf_to_config_packed(PIN_CONFIG_INPUT_ENABLE, 1);

	return lpi_config_set(state->ctrl, pin, &config, 1);
}

static int lpi_gpio_direction_output(struct gpio_chip *chip,
				     unsigned int pin, int val)
{
	struct lpi_gpio_state *state = gpiochip_get_data(chip);
	unsigned long config;

	config = pinconf_to_config_packed(PIN_CONFIG_LEVEL, val);

	return lpi_config_set(state->ctrl, pin, &config, 1);
}

static int lpi_gpio_get(struct gpio_chip *chip, unsigned int pin)
{
	struct lpi_gpio_state *state = gpiochip_get_data(chip);
	struct lpi_gpio_pad *pad = state->ctrl->desc->pins[pin].drv_data;
	int ret;

	ret = lpi_begin(state);
	if (ret)
		return ret;
	ret = !!(ioread32(pad->base + LPI_DATA) & LPI_INPUT);
	lpi_end(state);
	return ret;
}

static int lpi_gpio_set(struct gpio_chip *chip, unsigned int pin, int value)
{
	struct lpi_gpio_state *state = gpiochip_get_data(chip);
	unsigned long config;

	config = pinconf_to_config_packed(PIN_CONFIG_LEVEL, value);

	return lpi_config_set(state->ctrl, pin, &config, 1);
}

static void lpi_pinctrl_ssr_disable(struct device *dev, void *data)
{
	struct lpi_gpio_state *state = dev_get_drvdata(dev);

	guard(mutex)(&state->lock);
	state->online = false;
	lpi_unvote(state);
}

static int lpi_pinctrl_ssr_enable(struct device *dev, void *data)
{
	struct lpi_gpio_state *state = dev_get_drvdata(dev);

	guard(mutex)(&state->lock);
	if (state->removing)
		return -ENODEV;
	if (state->reset_pending) {
		if (state->core)
			digital_cdc_rsc_mgr_hw_vote_reset(state->core);
		if (state->audio)
			digital_cdc_rsc_mgr_hw_vote_reset(state->audio);
		state->reset_pending = false;
	}
	state->online = true;
	return 0;
}

static int lpi_notifier_service_cb(struct notifier_block *this,
				   unsigned long opcode, void *data)
{
	struct lpi_gpio_state *state = container_of(this, struct lpi_gpio_state, service_nb);

	switch (opcode) {
	case AUDIO_NOTIFIER_SERVICE_DOWN:
		scoped_guard(mutex, &state->lock) {
			state->reset_pending = true;
			state->online = false;
			lpi_unvote(state);
		}
		snd_event_notify(state->dev, SND_EVENT_DOWN);
		break;
	case AUDIO_NOTIFIER_SERVICE_UP:
		if (!lpi_pinctrl_ssr_enable(state->dev, NULL))
			snd_event_notify(state->dev, SND_EVENT_UP);
		break;
	}
	return NOTIFY_OK;
}

static const struct snd_event_ops lpi_pinctrl_ssr_ops = {
	.disable = lpi_pinctrl_ssr_disable,
	.enable = lpi_pinctrl_ssr_enable,
};

#ifdef CONFIG_DEBUG_FS
#include <linux/seq_file.h>

static void lpi_gpio_dbg_show_one(struct seq_file *s, struct gpio_chip *chip,
				  unsigned int offset)
{
	static const char * const pulls[] = { "no pull", "pull down", "keeper", "pull up" };
	struct lpi_gpio_state *state = gpiochip_get_data(chip);
	struct lpi_gpio_pad *pad = state->ctrl->desc->pins[offset].drv_data;
	u32 cfg;

	if (lpi_begin(state))
		return;
	cfg = ioread32(pad->base + LPI_CONFIG);
	lpi_end(state);
	seq_printf(s, " %-8s: %-3s %lu %lumA %s", state->ctrl->desc->pins[offset].name,
		   cfg & LPI_OUTPUT_ENABLE ? "out" : "in", FIELD_GET(LPI_FUNCTION, cfg),
		   (FIELD_GET(LPI_DRIVE, cfg) + 1) * 2, pulls[cfg & LPI_PULL]);
}

static void lpi_gpio_dbg_show(struct seq_file *s, struct gpio_chip *chip)
{
	unsigned int i;

	for (i = 0; i < chip->ngpio; i++) {
		lpi_gpio_dbg_show_one(s, chip, i);
		seq_puts(s, "\n");
	}
}

#else
#define lpi_gpio_dbg_show NULL
#endif

static const struct gpio_chip lpi_gpio_template = {
	.direction_input	= lpi_gpio_direction_input,
	.direction_output	= lpi_gpio_direction_output,
	.get			= lpi_gpio_get,
	.set			= lpi_gpio_set,
	.request		= gpiochip_generic_request,
	.free			= gpiochip_generic_free,
	.dbg_show		= lpi_gpio_dbg_show,
};

static int lpi_map_pads(struct device *dev, struct pinctrl_pin_desc *pins, u32 npins)
{
	struct device_node *np = dev->of_node;
	u32 offsets[ARRAY_SIZE(lpi_gpio_groups)];
	u32 shifts[ARRAY_SIZE(lpi_gpio_groups)];
	u32 regs[ARRAY_SIZE(lpi_gpio_groups)] = {};
	struct lpi_gpio_pad *pads;
	void __iomem *base;
	u32 reg, shared = 0, i;
	int ret;

	if (!npins || npins > ARRAY_SIZE(lpi_gpio_groups))
		return -EINVAL;
	ret = of_property_read_u32(np, "reg", &reg);
	if (ret || !IS_ALIGNED(reg, sizeof(u32)))
		return -EINVAL;
	ret = of_property_read_u32_array(np, "qcom,lpi-offset-tbl", offsets, npins);
	if (ret)
		return ret;
	memset(shifts, 0xff, sizeof(shifts));
	if (of_property_present(np, "qcom,lpi-slew-offset-tbl") &&
	    of_property_read_u32_array(np, "qcom,lpi-slew-offset-tbl", shifts, npins))
		return -EINVAL;
	if (of_property_present(np, "qcom,lpi-slew-base-tbl") &&
	    of_property_read_u32_array(np, "qcom,lpi-slew-base-tbl", regs, npins))
		return -EINVAL;
	of_property_read_u32(np, "qcom,slew-reg", &shared);

	pads = devm_kcalloc(dev, npins, sizeof(*pads), GFP_KERNEL);
	if (!pads)
		return -ENOMEM;
	base = devm_ioremap(dev, reg, LPI_ADDRESS_SIZE);
	if (!base)
		return -ENOMEM;

	for (i = 0; i < npins; i++) {
		u32 addr = regs[i] && regs[i] != U32_MAX ? regs[i] : shared;

		if (!IS_ALIGNED(offsets[i], sizeof(u32)) ||
		    offsets[i] > LPI_ADDRESS_SIZE - LPI_DATA - sizeof(u32))
			return -EINVAL;
		pins[i].number = i;
		pins[i].name = lpi_gpio_groups[i];
		pins[i].drv_data = &pads[i];
		pads[i].base = base + offsets[i];
		if (shifts[i] == LPI_SLEW_OFFSET_INVALID || !addr)
			continue;
		if (shifts[i] > 30 || !IS_ALIGNED(addr, sizeof(u32)))
			return -EINVAL;
		pads[i].shift = shifts[i];
		if (addr >= reg && addr - reg < LPI_ADDRESS_SIZE) {
			if (addr - reg == offsets[i] && shifts[i] < 10)
				return -EINVAL;
			pads[i].slew = base + (addr - reg);
		} else {
			pads[i].slew = devm_ioremap(dev, addr, sizeof(u32));
			if (!pads[i].slew)
				return -ENOMEM;
		}
	}
	return 0;
}

static void lpi_pm_cleanup(void *data)
{
	struct lpi_gpio_state *state = data;

	pm_runtime_disable(state->dev);
	scoped_guard(mutex, &state->lock) {
		state->removing = true;
		lpi_unvote(state);
	}
	pm_runtime_dont_use_autosuspend(state->dev);
	pm_runtime_set_suspended(state->dev);
}

static int lpi_pinctrl_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct pinctrl_pin_desc *pins;
	struct pinctrl_desc *desc;
	struct lpi_gpio_state *state;
	u32 npins;
	int ret;

	if (!audio_notifier_probe_status())
		return -EPROBE_DEFER;

	ret = of_property_read_u32(dev->of_node, "qcom,gpios-count", &npins);
	if (ret || !npins || npins > ARRAY_SIZE(lpi_gpio_groups))
		return -EINVAL;

	state = devm_kzalloc(dev, sizeof(*state), GFP_KERNEL);
	desc = devm_kzalloc(dev, sizeof(*desc), GFP_KERNEL);
	pins = devm_kcalloc(dev, npins, sizeof(*pins), GFP_KERNEL);
	if (!state || !desc || !pins)
		return -ENOMEM;

	state->dev = dev;
	mutex_init(&state->lock);
	platform_set_drvdata(pdev, state);
	state->core = devm_clk_get_optional(dev, "lpass_core_hw_vote");
	if (IS_ERR(state->core))
		return PTR_ERR(state->core);
	state->audio = devm_clk_get_optional(dev, "lpass_audio_hw_vote");
	if (IS_ERR(state->audio))
		return PTR_ERR(state->audio);
	if (!state->core && !state->audio)
		return -ENODEV;

	ret = lpi_map_pads(dev, pins, npins);
	if (ret)
		return ret;

	state->online = true;
	pm_runtime_set_autosuspend_delay(dev, LPI_AUTO_SUSPEND_DELAY);
	pm_runtime_use_autosuspend(dev);
	pm_runtime_set_suspended(dev);
	pm_runtime_enable(dev);
	ret = devm_add_action_or_reset(dev, lpi_pm_cleanup, state);
	if (ret)
		return ret;

	desc->pctlops = &lpi_gpio_pinctrl_ops;
	desc->pmxops = &lpi_gpio_pinmux_ops;
	desc->confops = &lpi_gpio_pinconf_ops;
	desc->owner = THIS_MODULE;
	desc->name = dev_name(dev);
	desc->pins = pins;
	desc->npins = npins;
	state->ctrl = devm_pinctrl_register(dev, desc, state);
	if (IS_ERR(state->ctrl))
		return PTR_ERR(state->ctrl);

	state->chip = lpi_gpio_template;
	state->chip.parent = dev;
	state->chip.base = -1;
	state->chip.ngpio = npins;
	state->chip.label = dev_name(dev);
	state->chip.of_gpio_n_cells = 2;
	state->chip.can_sleep = true;
	ret = devm_gpiochip_add_data(dev, &state->chip, state);
	if (ret)
		return ret;
	ret = gpiochip_add_pin_range(&state->chip, dev_name(dev), 0, 0, npins);
	if (ret)
		return ret;

	ret = snd_event_client_register(dev, &lpi_pinctrl_ssr_ops, NULL);
	if (ret)
		return ret;
	snd_event_notify(dev, SND_EVENT_UP);

	state->service_nb.notifier_call = lpi_notifier_service_cb;
	state->service_nb.priority = -INT_MAX;
	ret = audio_notifier_register("lpi_tlmm", AUDIO_NOTIFIER_ADSP_DOMAIN,
				      &state->service_nb);
	if (ret)
		snd_event_client_deregister(dev);
	return ret;
}

static void lpi_pinctrl_remove(struct platform_device *pdev)
{
	struct lpi_gpio_state *state = platform_get_drvdata(pdev);

	audio_notifier_deregister("lpi_tlmm");
	snd_event_client_deregister(&pdev->dev);
	guard(mutex)(&state->lock);
	state->removing = true;
	lpi_unvote(state);
}

static const struct of_device_id lpi_pinctrl_of_match[] = {
	{ .compatible = "qcom,lpi-pinctrl" }, /* Generic */
	{ },
};

MODULE_DEVICE_TABLE(of, lpi_pinctrl_of_match);

static int lpi_pinctrl_runtime_resume(struct device *dev)
{
	struct lpi_gpio_state *state = dev_get_drvdata(dev);

	guard(mutex)(&state->lock);
	return lpi_vote(state);
}

static int lpi_pinctrl_runtime_suspend(struct device *dev)
{
	struct lpi_gpio_state *state = dev_get_drvdata(dev);

	guard(mutex)(&state->lock);
	lpi_unvote(state);
	return 0;
}

static const struct dev_pm_ops lpi_pinctrl_dev_pm_ops = {
	SYSTEM_SLEEP_PM_OPS(pm_runtime_force_suspend, pm_runtime_force_resume)
	RUNTIME_PM_OPS(lpi_pinctrl_runtime_suspend, lpi_pinctrl_runtime_resume, NULL)
};

static struct platform_driver lpi_pinctrl_driver = {
	.driver = {
		   .name = "qcom-lpi-pinctrl",
		   .pm = &lpi_pinctrl_dev_pm_ops,
		   .of_match_table = lpi_pinctrl_of_match,
		   .suppress_bind_attrs = true,
	},
	.probe = lpi_pinctrl_probe,
	.remove = lpi_pinctrl_remove,
};

module_platform_driver(lpi_pinctrl_driver);

MODULE_DESCRIPTION("QTI LPI GPIO pin control driver");
MODULE_LICENSE("GPL v2");
