// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (C) 2018-2021 Oplus. All rights reserved.
 */

#include <linux/init.h>
#include <linux/module.h>
#include <linux/kernel.h>
#include <linux/spi/spi.h>
#include <linux/spi/spidev.h>
#include <linux/of.h>
#include <linux/of_device.h>
#include <linux/miscdevice.h>
#include <linux/cdev.h>
#include <linux/device.h>
#include <linux/of_gpio.h>
#include <linux/uaccess.h>
#include <linux/slab.h>
#include <linux/version.h>

#include "oplus_ir_core.h"
#include "oplus_ir_spi.h"

#define SPI_IR_MAX_SIZE                (4096 * 1024 - 1) /*4M max size*/
#define SPI_IR_STACTIC_PAGE_MAX_SIZE   500000 /*5M spi send 800ms data byte*/
#define KOOKONG_IR_MIN_SIZE            8u
#define ONESECOND                      1000000
#define SPIFREQUENCY                   5000000
#define SPI_FREQ_MIN                   999999
#define SPI_FREQ_MAX                   10000001
#define SPI_DEFAULT_FREQ               5000000
#define BITS_PER_BYTE                  8

struct hw_spi_config_t {
	u32 duty_cycle; /* 1/2 vule is 2, 1/3 value is 3 */
	int spi_frep;
	int spi_mode;
};

struct oplus_ir_spi_t {
	u8 *tx_buf;
	u8 *tx_static_buf;
	struct page *static_page;
	struct spi_device *spi;
	struct hw_spi_config_t hw_config;
};

static int parse_hw_spi_config(struct device *dev, struct oplus_ir_spi_t *spi_ir)
{
	int retval = 0;
	u32 value = 0;
	struct device_node *np = dev->of_node;

	if (!spi_ir) {
		pr_err("oplus_ir: parse_hw_config error, spi_ir is null!\n");
		return -EPERM;
	} else {
		retval = of_property_read_u32(np, "spi-max-frequency", &value);
		if (retval < 0) {
			spi_ir->hw_config.spi_frep = SPI_DEFAULT_FREQ;
		} else {
			spi_ir->hw_config.spi_frep = value;
		}

		retval = of_property_read_u32(np, "ir-spi-mode", &value);
		if (retval < 0) {
			spi_ir->hw_config.spi_mode = SPI_MODE_0;
		} else {
			spi_ir->hw_config.spi_mode = value;
		}

		retval = of_property_read_u32(np, "duty-cycle", &value);
		if (retval < 0) {
			spi_ir->hw_config.duty_cycle = IR_DEFAULT_DUTY_CYCLE;
		} else {
			spi_ir->hw_config.duty_cycle = value;
		}


		pr_info("oplus_spi_ir: %s: spi-max-frequency is %u\n", __func__, spi_ir->hw_config.spi_frep);
		pr_info("oplus_spi_ir: %s: ir-spi-mode is %u\n", __func__, spi_ir->hw_config.spi_mode);
		pr_info("oplus_spi_ir: %s: duty_cycle is %u\n", __func__, spi_ir->hw_config.duty_cycle);
	}

	return 0;
}

static int oplus_ir_spi_write(struct oplus_ir_spi_t *spidev, unsigned int length)
{
	int retval = 0;
	struct spi_message msg;
	struct spi_transfer xfer = {};

	if (!spidev) {
		return -EINVAL;
	}

	spi_message_init(&msg);
	xfer.len = length;
	xfer.tx_buf = spidev->tx_buf;
	xfer.speed_hz = spidev->hw_config.spi_frep;
	spi_message_add_tail(&xfer, &msg);
	spidev->spi->mode = spidev->hw_config.spi_mode;
	retval = spi_sync(spidev->spi, &msg);
	if (retval == 0)
		retval = msg.actual_length == length ? (int)length : -EIO;
	else {
		pr_err("oplus_spi_ir: Failed to complete SPI transfer, error = %d\n", retval);
	}

	return retval;
}

static int ir_spi_file_write(void *priv, struct pattern_params *param, enum ir_interface inf)
{
	int retval;
	u32 i, order = 0;
	u64 spis_num, spi_wave_len, total_time = 0;
	u32 spi_frequency;
	struct page *page = NULL;
	struct ir_to_hw_t ir_to_hw;
	struct oplus_ir_spi_t *ir_spi = (struct oplus_ir_spi_t*)priv;

	if ((!ir_spi) || (!param)) {
		return -EINVAL;
	}

	for (i = 0; i < param->size; i++)
		total_time += param->pattern[i];
	if (total_time > U32_MAX)
		return -ELNRNG;

	if ((ir_spi->hw_config.spi_frep > SPI_FREQ_MIN) && (ir_spi->hw_config.spi_frep < SPI_FREQ_MAX)) {
		spi_frequency = ir_spi->hw_config.spi_frep;
	} else {
		spi_frequency = SPIFREQUENCY;
		ir_spi->hw_config.spi_frep = SPIFREQUENCY;
	}
	spi_wave_len = ONESECOND_X100000 / (u64) spi_frequency;

	spis_num = total_time * IR_CALCUL_WAVE_GAIN / (spi_wave_len * BITS_PER_BYTE);
	spis_num += KOOKONG_IR_MIN_SIZE;
	if (spis_num > SPI_IR_MAX_SIZE)
		return -ELNRNG;

	if (spis_num < SPI_IR_STACTIC_PAGE_MAX_SIZE) {
		memset(ir_spi->tx_static_buf, 0, spis_num);
		ir_spi->tx_buf = ir_spi->tx_static_buf;
	} else {
		order = get_order(spis_num);
		page = alloc_pages(GFP_KERNEL | __GFP_ZERO, order);
		if (!page)
			return -ENOMEM;
		ir_spi->tx_buf = page_address(page);
	}

	ir_to_hw.duty_cycle = ir_spi->hw_config.duty_cycle;
	ir_to_hw.hw_data = ir_spi->tx_buf;
	ir_to_hw.hw_data_num = spis_num;
	ir_to_hw.hw_frequency = spi_frequency;
	ir_to_hw.ir_frequency = param->carrier_freq;
	ir_to_hw.pattern = &param->pattern[0];
	ir_to_hw.pattern_length = param->size;
	retval = oplus_ir_to_hw_data(&ir_to_hw, IR_HW_SPI);
	if (retval < 0) {
		pr_info("oplus_ir_to_hw_data error! = %d\n", retval);
		goto out;
	}

	retval = oplus_ir_spi_write(ir_spi, spis_num);

out:
	ir_spi->tx_buf = NULL;
	if (page)
		__free_pages(page, order);
	return retval;
}

static struct device_ops spi_ops = {
	.send = ir_spi_file_write,
};

static int oplus_ir_spi_probe(struct spi_device *spi)
{
	struct oplus_ir_spi_t *ir;
	u32 order = get_order(SPI_IR_STACTIC_PAGE_MAX_SIZE);
	int ret;

	ir = kzalloc(sizeof(*ir), GFP_KERNEL);
	if (!ir)
		return -ENOMEM;

	ir->spi = spi;
	ret = parse_hw_spi_config(&spi->dev, ir);
	if (ret)
		goto free_ir;

	ir->static_page = alloc_pages(GFP_KERNEL, order);
	if (!ir->static_page) {
		ret = -ENOMEM;
		goto free_ir;
	}
	ir->tx_static_buf = page_address(ir->static_page);

	ret = ir_register_device(&spi_ops, IR_HW_SPI, ir, "SPI");
	if (ret)
		goto free_pages;

	spi_set_drvdata(spi, ir);
	return 0;

free_pages:
	__free_pages(ir->static_page, order);
free_ir:
	kfree(ir);
	return ret;
}

#if (LINUX_VERSION_CODE >= KERNEL_VERSION(6, 1, 0))
static void oplus_ir_spi_remove(struct spi_device *spi)
#else /* KERNEL_VERSION(6, 1, 0) */
static int oplus_ir_spi_remove(struct spi_device *spi)
#endif /* KERNEL_VERSION(6, 1, 0) */
{
	struct oplus_ir_spi_t *ir = spi_get_drvdata(spi);

	ir_unregister_device(IR_HW_SPI);
	__free_pages(ir->static_page, get_order(SPI_IR_STACTIC_PAGE_MAX_SIZE));
	kfree(ir);

#if (LINUX_VERSION_CODE < KERNEL_VERSION(6, 1, 0))
	return 0;
#endif /* KERNEL_VERSION(6, 1, 0) */
}

static const struct spi_device_id oplus_ir_spi_id_table[] = {
	{SPI_MODULE_NAME, 0},
	{},
};
MODULE_DEVICE_TABLE(spi, oplus_ir_spi_id_table);

static struct of_device_id oplus_spi_ir_of_match_table[] = {
	{
		.compatible = "oplus,kookong_ir_spi",/*"kookong,ir-spi",*/
	},
	{},
};
MODULE_DEVICE_TABLE(of, oplus_spi_ir_of_match_table);


static struct spi_driver oplus_ir_spi_driver = {
	.driver = {
		.name = SPI_MODULE_NAME,
		.owner = THIS_MODULE,
		.of_match_table = oplus_spi_ir_of_match_table,
	},
	.probe = oplus_ir_spi_probe,
	.remove = oplus_ir_spi_remove,
	.id_table = oplus_ir_spi_id_table,
};

module_spi_driver(oplus_ir_spi_driver);

MODULE_AUTHOR("oplus, Inc.");
MODULE_DESCRIPTION("oplus kookong SPI Bus Module");
MODULE_LICENSE("GPL");
