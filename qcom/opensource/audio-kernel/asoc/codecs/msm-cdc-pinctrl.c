// SPDX-License-Identifier: GPL-2.0-only
/* Copyright (c) 2016-2020, The Linux Foundation. All rights reserved.
 * Copyright (c) 2023-2024, Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/kernel.h>
#include <linux/init.h>
#include <linux/io.h>
#include <linux/err.h>
#include <linux/module.h>
#include <linux/of.h>
#include <linux/of_device.h>
#include <linux/platform_device.h>
#include <linux/gpio.h>
#include <linux/of_gpio.h>
#include <linux/of_platform.h>
#include <linux/gpio/consumer.h>
#include <linux/rculist.h>
#include <linux/srcu.h>
#include <linux/pinctrl/qcom-pinctrl.h>
#include <linux/pinctrl/consumer.h>
#include <asoc/msm-cdc-pinctrl.h>

#define MAX_GPIOS 16

enum cdc_pin_mode {
	CDC_SLEEP,
	CDC_ACTIVE,
	CDC_ALT_ACTIVE,
	CDC_NUM_MODES,
};

struct msm_cdc_pinctrl_info {
	struct list_head node;
	struct device_node *np;
	struct pinctrl *pinctrl;
	struct pinctrl_state *states[CDC_NUM_MODES];
	struct gpio_desc *gpio;
	struct mutex lock;
	bool active;
	u32 tlmm_gpio[MAX_GPIOS];
	void __iomem *wakeup_reg[MAX_GPIOS];
	u32 maskbit[MAX_GPIOS];
	unsigned int count;
	unsigned int wakeup_count;
};

static LIST_HEAD(cdc_pins);
static DEFINE_MUTEX(cdc_pins_lock);
DEFINE_STATIC_SRCU(cdc_pins_srcu);

static struct msm_cdc_pinctrl_info *msm_cdc_pinctrl_get_gpiodata(struct device_node *np)
{
	struct msm_cdc_pinctrl_info *pins;

	list_for_each_entry_srcu(pins, &cdc_pins, node, srcu_read_lock_held(&cdc_pins_srcu))
		if (pins->np == np)
			return pins;
	return NULL;
}

int msm_cdc_get_gpio_state(struct device_node *np)
{
	struct msm_cdc_pinctrl_info *pins;

	guard(srcu)(&cdc_pins_srcu);
	pins = msm_cdc_pinctrl_get_gpiodata(np);
	if (!pins || !pins->gpio)
		return -EINVAL;
	return gpiod_get_raw_value_cansleep(pins->gpio);
}
EXPORT_SYMBOL(msm_cdc_get_gpio_state);

static int cdc_select_state(struct device_node *np, enum cdc_pin_mode mode)
{
	struct msm_cdc_pinctrl_info *pins;
	int ret;

	guard(srcu)(&cdc_pins_srcu);
	pins = msm_cdc_pinctrl_get_gpiodata(np);
	if (!pins || !pins->states[mode])
		return -EINVAL;
	guard(mutex)(&pins->lock);
	ret = pinctrl_select_state(pins->pinctrl, pins->states[mode]);
	if (!ret)
		WRITE_ONCE(pins->active, mode != CDC_SLEEP);
	return ret;
}

int msm_cdc_pinctrl_select_sleep_state(struct device_node *np)
{
	return cdc_select_state(np, CDC_SLEEP);
}
EXPORT_SYMBOL(msm_cdc_pinctrl_select_sleep_state);

int msm_cdc_pinctrl_select_alt_active_state(struct device_node *np)
{
	return cdc_select_state(np, CDC_ALT_ACTIVE);
}
EXPORT_SYMBOL(msm_cdc_pinctrl_select_alt_active_state);

int msm_cdc_pinctrl_select_active_state(struct device_node *np)
{
	return cdc_select_state(np, CDC_ACTIVE);
}
EXPORT_SYMBOL(msm_cdc_pinctrl_select_active_state);

int msm_cdc_pinctrl_get_state(struct device_node *np)
{
	struct msm_cdc_pinctrl_info *pins;

	guard(srcu)(&cdc_pins_srcu);
	pins = msm_cdc_pinctrl_get_gpiodata(np);
	return pins ? READ_ONCE(pins->active) : -EINVAL;
}
EXPORT_SYMBOL(msm_cdc_pinctrl_get_state);

static void cdc_set_wake_bit(struct msm_cdc_pinctrl_info *pins, unsigned int i, bool enable)
{
	u32 mask = BIT(pins->maskbit[i]);
	u32 value = ioread32(pins->wakeup_reg[i]);

	iowrite32(enable ? value | mask : value & ~mask, pins->wakeup_reg[i]);
}

int msm_cdc_pinctrl_set_wakeup_capable(struct device_node *np, bool enable)
{
	struct msm_cdc_pinctrl_info *pins;
	unsigned int i;
	int ret;

	guard(srcu)(&cdc_pins_srcu);
	pins = msm_cdc_pinctrl_get_gpiodata(np);
	if (!pins)
		return -EINVAL;

	guard(mutex)(&cdc_pins_lock);
	for (i = 0; i < pins->count; i++) {
		ret = msm_gpio_mpm_wake_set(pins->tlmm_gpio[i], enable);
		if (ret)
			return ret;
	}
	for (i = 0; i < pins->wakeup_count; i++)
		cdc_set_wake_bit(pins, i, enable);
	return 0;
}
EXPORT_SYMBOL(msm_cdc_pinctrl_set_wakeup_capable);

static int cdc_read_array(struct device_node *np, const char *name, u32 *out)
{
	int n;

	if (!of_property_present(np, name))
		return 0;
	n = of_property_count_u32_elems(np, name);
	if (n <= 0 || n > MAX_GPIOS || of_property_read_u32_array(np, name, out, n))
		return -EINVAL;
	return n;
}

static int msm_cdc_pinctrl_probe(struct platform_device *pdev)
{
	static const char * const names[] = { "aud_sleep", "aud_active", "aud_alt_active" };
	struct device *dev = &pdev->dev;
	struct device_node *np = dev->of_node;
	struct msm_cdc_pinctrl_info *pins;
	u32 regs[MAX_GPIOS], defaults[MAX_GPIOS];
	int i, count, n, ret;

	if (!np)
		return -EINVAL;
	pins = devm_kzalloc(dev, sizeof(*pins), GFP_KERNEL);
	if (!pins)
		return -ENOMEM;
	mutex_init(&pins->lock);
	pins->np = np;
	pins->pinctrl = devm_pinctrl_get(dev);
	if (IS_ERR(pins->pinctrl))
		return PTR_ERR(pins->pinctrl);
	for (i = 0; i < CDC_NUM_MODES; i++) {
		pins->states[i] = pinctrl_lookup_state(pins->pinctrl, names[i]);
		if (!IS_ERR(pins->states[i]))
			continue;
		ret = PTR_ERR(pins->states[i]);
		if (i != CDC_ALT_ACTIVE || ret == -EPROBE_DEFER)
			return ret;
		pins->states[i] = NULL;
	}

	ret = cdc_read_array(np, "qcom,tlmm-pins", pins->tlmm_gpio);
	if (ret < 0)
		return ret;
	pins->count = ret;
	count = cdc_read_array(np, "qcom,chip-wakeup-reg", regs);
	if (count < 0)
		return count;
	pins->wakeup_count = count;
	if (cdc_read_array(np, "qcom,chip-wakeup-maskbit", pins->maskbit) != count)
		return -EINVAL;
	n = cdc_read_array(np, "qcom,chip-wakeup-default-val", defaults);
	if (n && n != count)
		return -EINVAL;
	for (i = 0; i < count; i++) {
		if (pins->maskbit[i] >= 32 || !IS_ALIGNED(regs[i], sizeof(u32)))
			return -EINVAL;
		pins->wakeup_reg[i] = devm_ioremap(dev, regs[i], sizeof(u32));
		if (!pins->wakeup_reg[i])
			return -ENOMEM;
	}

	if (!of_property_read_bool(np, "qcom,lpi-gpios")) {
		ret = pinctrl_select_state(pins->pinctrl, pins->states[CDC_SLEEP]);
		if (ret)
			return ret;
	}
	pins->gpio = devm_gpiod_get_optional(dev, "qcom,cdc-rst-n", GPIOD_ASIS);
	if (IS_ERR(pins->gpio))
		return PTR_ERR(pins->gpio);

	guard(mutex)(&cdc_pins_lock);
	for (i = 0; i < n; i++)
		cdc_set_wake_bit(pins, i, defaults[i]);
	platform_set_drvdata(pdev, pins);
	list_add_tail_rcu(&pins->node, &cdc_pins);
	return 0;
}

static void msm_cdc_pinctrl_remove(struct platform_device *pdev)
{
	struct msm_cdc_pinctrl_info *pins = platform_get_drvdata(pdev);

	scoped_guard(mutex, &cdc_pins_lock)
		list_del_rcu(&pins->node);
	synchronize_srcu(&cdc_pins_srcu);
}

static const struct of_device_id msm_cdc_pinctrl_match[] = {
	{.compatible = "qcom,msm-cdc-pinctrl"},
	{}
};

static struct platform_driver msm_cdc_pinctrl_driver = {
	.driver = {
		.name = "msm-cdc-pinctrl",
		.owner = THIS_MODULE,
		.of_match_table = msm_cdc_pinctrl_match,
		.suppress_bind_attrs = true,
	},
	.probe = msm_cdc_pinctrl_probe,
	.remove = msm_cdc_pinctrl_remove,
};

int msm_cdc_pinctrl_drv_init(void)
{
	return platform_driver_register(&msm_cdc_pinctrl_driver);
}

void msm_cdc_pinctrl_drv_exit(void)
{
	platform_driver_unregister(&msm_cdc_pinctrl_driver);
}
MODULE_DESCRIPTION("MSM CODEC pin control platform driver");
MODULE_LICENSE("GPL v2");
