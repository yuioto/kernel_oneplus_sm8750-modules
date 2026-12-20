/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef _CAM_GPIO_COMPAT_H_
#define _CAM_GPIO_COMPAT_H_

#include <linux/version.h>
#include <linux/gpio.h>

#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 15, 0)
struct gpio {
	unsigned int gpio;
	unsigned long flags;
	const char *label;
};

static inline void gpio_free_array(const struct gpio *array, size_t num)
{
	while (num--)
		gpio_free((array++)->gpio);
}
#endif

#ifndef GPIO_DYNAMIC_BASE
#define GPIO_DYNAMIC_BASE 512
#endif

#endif /* _CAM_GPIO_COMPAT_H_ */
