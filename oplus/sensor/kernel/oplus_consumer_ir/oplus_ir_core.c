/* SPDX-License-Identifier: GPL-2.0-only  */
/*
 * Copyright (C) 2018-2021 Oplus. All rights reserved.
 */
#include <linux/kernel.h>
#include <linux/kref.h>
#include <linux/of.h>
#include <linux/of_device.h>
#include <linux/init.h>
#include <linux/module.h>
#include <linux/uaccess.h>
#include <linux/slab.h>
#include <linux/vmalloc.h>
#include <linux/regulator/consumer.h>
#include <linux/of_gpio.h>
#include <linux/gpio.h>
#include <linux/version.h>
#include "oplus_ir_core.h"

#define IR_BYTE_POS_INDEX                0
#define IR_BIT_POS_INDEX                 1
#define IR_POS_NUM                       2
#define IR_HIGHT_HW_DATA_INDEX           2
#define BITS_PER_BYTE                    8
#define IR_DEFAULT_VDD_TYPE              0
#define IR_EXTERNAL_VDD_TYPE             1
#define IR_NO_VDD_TYPE                   2
#define IR_GPIO_VDD_TYPE                 3
#define IR_PARAM_MAX_SIZE                256*1024
#define MIN_FREQUENCY 20000
#define MAX_FREQUENCY 60000

#if(defined (OPLUS_FEATURE_CAMERA_COMMON) && defined (CONFIG_OPLUS_PMIC_COMMON)) || (defined (CONFIG_OPLUS_SENSOR_IR_USE_WL2868C))
enum wl2868c_ldo_num {
	WL2868C_LDO1 = 1,
	WL2868C_LDO2 = 2,
	WL2868C_LDO3 = 3,
	WL2868C_LDO4 = 4,
	WL2868C_LDO5 = 5,
	WL2868C_LDO6 = 6,
	WL2868C_LDO7 = 7,
};

extern int wl2868c_test_i2c_enable(void);
extern int wl2868c_voltage_output(unsigned int ldo_num, int vol);
extern int wl2868c_ldo_set_disable(unsigned int ldo_num);
#endif

struct hw_core_config_t {
	int vdd_type;
	int vdd_min_vol;
	int vdd_max_vol;
	struct regulator *vdd_3v0;
	int use_ldo_gpio;
};

struct ir_core {
	struct hw_core_config_t core_config;
	struct miscdevice misc_dev;
	struct kref refs;
	bool vdd_enabled;
};

/* The SPI transport can stay bound while the power provider reprobes. */
static DEFINE_MUTEX(ir_lock);
static struct {
	enum ir_interface inf;
	struct device_ops *ops;
	void *priv;
	char *name;
} transport = { .inf = IR_HW_UNKOWN };

struct ir_convert_data_t {
	u8* hw_data;
	u32 hw_data_num;
	u32 byte_pos;
	u32 bit_pos;
	u32 bit_num;
	u8 high;
	u32 *pos_record;
};

struct ir_convert_hl_data_t {
	u8* hw_data;
	u32 hw_data_num;
	u32 byte_pos;
	u32 bit_pos;
	u32 hw_data_high_num;
	u32 hw_data_low_num;
	u8 high;
};

static struct ir_core* g_ir = NULL;

static int parse_hw_core_config(struct device *dev, struct ir_core* ir_core)
{
	int retval = 0;
	u32 value = 0;
	int ret = 0;
	struct device_node *np = dev->of_node;

	if (!ir_core) {
		pr_err("oplus_ir_core: parse_hw_core_config error, ir_core is null!\n");
		return -EINVAL;
	} else {
		retval = of_property_read_u32(np, "vdd-min-vol", &value);
		if (retval < 0) {
			ir_core->core_config.vdd_min_vol = IR_DEFAULT_VDD_MIN_VOL;
		} else {
			ir_core->core_config.vdd_min_vol = value;
		}

		retval = of_property_read_u32(np, "vdd-max-vol", &value);
		if (retval < 0) {
			ir_core->core_config.vdd_max_vol = IR_DEFAULT_VDD_MAX_VOL;
		} else {
			ir_core->core_config.vdd_max_vol = value;
		}

		retval = of_property_read_u32(np, "vdd-type", &value);
		if (retval < 0) {
			ir_core->core_config.vdd_type = IR_DEFAULT_VDD_TYPE;
		} else {
			ir_core->core_config.vdd_type = value;
		}

		if (ir_core->core_config.vdd_type != IR_DEFAULT_VDD_TYPE) {
			ir_core->core_config.vdd_3v0 = NULL;
			pr_info("oplus_ir_core: %s: ir_core->core_config.vdd_3v0 is NULL\n", __func__);
			if(ir_core->core_config.vdd_type == IR_GPIO_VDD_TYPE) {
				retval = of_get_named_gpio(np, "ir-ldo-ctrl", 0);
				if (retval < 0) {
					pr_err("not use_extern_ldo\n");
				} else {
					ir_core->core_config.use_ldo_gpio = retval;
					pr_err("use_extern_ldo = %d\n", ir_core->core_config.use_ldo_gpio);
					if (gpio_is_valid(ir_core->core_config.use_ldo_gpio)) {
						ret = gpio_request(ir_core->core_config.use_ldo_gpio, "ir-ldo-ctrl");
						if (ret < 0) {
							pr_err("failed to request ldo-gpio\n");
						}
					}
				}
			}
		} else {
			ir_core->core_config.vdd_3v0 = devm_regulator_get(dev, "vdd");
			if (IS_ERR(ir_core->core_config.vdd_3v0))
				return PTR_ERR(ir_core->core_config.vdd_3v0);

			return regulator_set_voltage(ir_core->core_config.vdd_3v0,
					ir_core->core_config.vdd_min_vol,
					ir_core->core_config.vdd_max_vol);
		}

		pr_info("oplus_ir_core: %s: vdd-type is %u\n", __func__, ir_core->core_config.vdd_type);
		pr_info("oplus_ir_core: %s: vdd-min-vol is %u\n", __func__, ir_core->core_config.vdd_max_vol);
		pr_info("oplus_ir_core: %s: vdd-max-vol is %u\n", __func__, ir_core->core_config.vdd_min_vol);
	}

	return 0;
}

static int enable_ir_vdd(struct ir_core *ir_core)
{
	int ret = 0;

	if (ir_core->vdd_enabled)
		return 0;
	if(ir_core->core_config.vdd_type == IR_GPIO_VDD_TYPE) {
		pr_err("oplus_ir_core: enable ir vdd\n");
		if (ir_core->core_config.use_ldo_gpio > 0) {
			pr_err("oplus_ir_core: set gpio value %d\n", ir_core->core_config.use_ldo_gpio);
			ret = gpio_direction_output(ir_core->core_config.use_ldo_gpio, 1);
			if (ret) {
				pr_err("oplus_ir_core: set gpio value fail %d\n", ret);
			}
		}
	}

	if (ir_core->core_config.vdd_3v0 != NULL) {
		ret = regulator_enable(ir_core->core_config.vdd_3v0);
		if (!ret)
			ir_core->vdd_enabled = true;
		return ret;
	}

#if(defined (OPLUS_FEATURE_CAMERA_COMMON) && defined (CONFIG_OPLUS_PMIC_COMMON)) || (defined (CONFIG_OPLUS_SENSOR_IR_USE_WL2868C))
	if ((true ==  wl2868c_test_i2c_enable()) && (ir_core->core_config.vdd_type == IR_EXTERNAL_VDD_TYPE)) {
		wl2868c_voltage_output(WL2868C_LDO5, ir_core->core_config.vdd_max_vol);
		pr_info("oplus_ir_core:wl2868c config value %d \n", ir_core->core_config.vdd_max_vol);
	} else {
		pr_info("oplus_ir_core:wl2868c error status!\n");
	}
#endif
	return ret;
}

static int disable_ir_vdd(struct ir_core *ir_core)
{
	int ret = 0;

	if (ir_core->core_config.vdd_3v0) {
		if (!ir_core->vdd_enabled)
			return 0;
		ret = regulator_disable(ir_core->core_config.vdd_3v0);
		if (!ret)
			ir_core->vdd_enabled = false;
		return ret;
	}
	if(ir_core->core_config.vdd_type == IR_GPIO_VDD_TYPE) {
		if (ir_core->core_config.use_ldo_gpio > 0) {
			pr_err("oplus_ir_core: disable gpio value %d\n", ir_core->core_config.use_ldo_gpio);
			ret = gpio_direction_output(ir_core->core_config.use_ldo_gpio, 0);
			if (ret) {
				pr_err("oplus_ir_core: disable gpio failed.\n");
			}
		}
	}
#if(defined (OPLUS_FEATURE_CAMERA_COMMON) && defined (CONFIG_OPLUS_PMIC_COMMON)) || (defined (CONFIG_OPLUS_SENSOR_IR_USE_WL2868C))
	if ((true ==  wl2868c_test_i2c_enable()) && (ir_core->core_config.vdd_type == IR_EXTERNAL_VDD_TYPE)) {
		pr_info("oplus_ir_core:wl2868c disable seq type EXT_LDO5");
		wl2868c_ldo_set_disable(WL2868C_LDO5);
	} else {
		pr_info("oplus_ir_core: wl2868c ERROR status\n");
	}
#endif
	return ret;
}

static u32* append_pulse(struct ir_convert_data_t *convert_data, enum ir_interface hw_intf)
{
	u8 b = 0;
	u32 left_bits = 0;
	u32 mask_bits = 0;
	u32 i = 0;
	static u32 s_rets[IR_POS_NUM] = {0, 0};

	while (convert_data->bit_num > 0) {
		if (convert_data->byte_pos >= convert_data->hw_data_num) {
			s_rets[IR_BYTE_POS_INDEX] = convert_data->byte_pos;
			s_rets[1] = convert_data->bit_pos;
			convert_data->pos_record[IR_BYTE_POS_INDEX] = s_rets[IR_BYTE_POS_INDEX];
			convert_data->pos_record[IR_BIT_POS_INDEX] = s_rets[IR_BIT_POS_INDEX];
			return(s_rets);
		}

		b = 0;
		if (convert_data->bit_pos > 0) {
			b = convert_data->hw_data[convert_data->byte_pos];
		}

		left_bits	= BITS_PER_BYTE - (convert_data->bit_pos);
		mask_bits	= (left_bits < convert_data->bit_num) ? left_bits : convert_data->bit_num;
		left_bits	= BITS_PER_BYTE - mask_bits - convert_data->bit_pos;
		if (convert_data->high == true) {
			for (i = 0; i < mask_bits; i++) {
				if (hw_intf == IR_HW_SPI) {
					b |= (1 << (left_bits + i));
				} else {
					if (mask_bits < BITS_PER_BYTE) {
						b |= (1 << (BITS_PER_BYTE - left_bits - mask_bits + i));
					} else {
						b |= (1 << (left_bits + i));
					}
				}
			}
		}

		convert_data->hw_data[convert_data->byte_pos] = b;
		convert_data->bit_pos += mask_bits;
		convert_data->bit_pos %= BITS_PER_BYTE;
		if (convert_data->bit_pos == 0) {
		  convert_data->byte_pos++;
		}

		convert_data->bit_num -= mask_bits;
	}

	s_rets[IR_BYTE_POS_INDEX] = convert_data->byte_pos;
	s_rets[IR_BIT_POS_INDEX] = convert_data->bit_pos;
	convert_data->pos_record[IR_BYTE_POS_INDEX] = s_rets[IR_BYTE_POS_INDEX];
	convert_data->pos_record[IR_BIT_POS_INDEX] = s_rets[IR_BIT_POS_INDEX];
	return(s_rets);
}

static u32* append_pulse_hl(struct ir_convert_hl_data_t *convert_hl_data, enum ir_interface hw_intf)
{
	u32 *rets = NULL;
	u32 pos_record[IR_POS_NUM] = {0, 0};
	struct ir_convert_data_t convert_data;

	if (convert_hl_data->high == true) {
		convert_data.hw_data = convert_hl_data->hw_data;
		convert_data.hw_data_num = convert_hl_data->hw_data_num;
		convert_data.byte_pos = convert_hl_data->byte_pos;
		convert_data.bit_pos = convert_hl_data->bit_pos;
		convert_data.bit_num = convert_hl_data->hw_data_high_num;
		convert_data.high = true;
		convert_data.pos_record = pos_record;
		rets = append_pulse(&convert_data, hw_intf);

		convert_data.hw_data = convert_hl_data->hw_data;
		convert_data.hw_data_num = convert_hl_data->hw_data_num;
		convert_data.byte_pos = pos_record[IR_BYTE_POS_INDEX];
		convert_data.bit_pos = pos_record[IR_BIT_POS_INDEX];
		convert_data.bit_num = convert_hl_data->hw_data_low_num;
		convert_data.high = false;
		convert_data.pos_record = pos_record;
		rets = append_pulse(&convert_data, hw_intf);
	} else {
		convert_data.hw_data = convert_hl_data->hw_data;
		convert_data.hw_data_num = convert_hl_data->hw_data_num;
		convert_data.byte_pos = convert_hl_data->byte_pos;
		convert_data.bit_pos = convert_hl_data->bit_pos;
		convert_data.bit_num = convert_hl_data->hw_data_high_num + convert_hl_data->hw_data_low_num;
		convert_data.high = false;
		convert_data.pos_record = pos_record;
		rets = append_pulse(&convert_data, hw_intf);
	}

	return rets;
}

int oplus_ir_to_hw_data(struct ir_to_hw_t *ir_to_hw_config, enum ir_interface hw_intf)
{
	u8 divide = 0;
	u32 bit_pos = 0;
	u32 byte_pos = 0;
	u32 i = 0;
	u32 j = 0;
	u32 ir_wave_num = 0;
	u32 add_hw_low_num = 0;
	u32 *rets = NULL;
	u32 high_hw_num_per_ir = 0;
	u32 low_hw_num_per_ir = 0;
	u32 hw_num_per_ir_int = 0;

	u64 p = 0;
	u64 left_time = 0;
	u64 hw_wave_len_x_gain = 0;
	u64 ir_wave_len_x_gain = 0;
	u64 hw_num_per_ir_double = 0;

	u32 pos_record[IR_POS_NUM] = {0, 0};

	struct ir_convert_data_t convert_data;
	struct ir_convert_hl_data_t convert_hl_data;

	if (!ir_to_hw_config) {
		pr_info("oplus_ir_core: parse_hw_config error, ir_to_hw_config is null!\n");
		return -EINVAL;
	}

	hw_wave_len_x_gain = (u64)((u64)ONESECOND*(u64)IR_CALCUL_WAVE_GAIN / (u64)ir_to_hw_config->hw_frequency);
	ir_wave_len_x_gain = (u64)((u64)ONESECOND*(u64)IR_CALCUL_WAVE_GAIN / (u64)ir_to_hw_config->ir_frequency);
	hw_num_per_ir_double = ir_wave_len_x_gain * IR_CALCUL_WAVE_GAIN / hw_wave_len_x_gain;

	if (hw_intf == IR_HW_PWM) {
		hw_num_per_ir_int = ir_to_hw_config->duty_cycle;
	} else {
		hw_num_per_ir_int = (u32) ((hw_num_per_ir_double + (IR_CALCUL_WAVE_GAIN/2)) / IR_CALCUL_WAVE_GAIN);
	}

	ir_wave_len_x_gain = hw_num_per_ir_int * hw_wave_len_x_gain;

	high_hw_num_per_ir = hw_num_per_ir_int / ir_to_hw_config->duty_cycle;
	low_hw_num_per_ir = hw_num_per_ir_int - high_hw_num_per_ir;

	bit_pos = 0;
	byte_pos = 0;
	left_time = 0;
	for (i = 0; i < ir_to_hw_config->pattern_length; i++) {
		if (i % IR_HIGHT_HW_DATA_INDEX == 0) {
			p = (u64)ir_to_hw_config->pattern[i] * IR_CALCUL_WAVE_GAIN;
			divide = true;
		} else {
			p = (u64)ir_to_hw_config->pattern[i] * IR_CALCUL_WAVE_GAIN + left_time;
			left_time = 0;
			divide = false;
		}

		ir_wave_num = (u32) (p / ir_wave_len_x_gain);
		for (j = 0; j < ir_wave_num; j++) {
			convert_hl_data.hw_data = ir_to_hw_config->hw_data;
			convert_hl_data.hw_data_num = ir_to_hw_config->hw_data_num;
			convert_hl_data.byte_pos = byte_pos;
			convert_hl_data.bit_pos = bit_pos;
			convert_hl_data.hw_data_high_num = high_hw_num_per_ir;
			convert_hl_data.hw_data_low_num = low_hw_num_per_ir;
			convert_hl_data.high = divide;
			rets = append_pulse_hl(&convert_hl_data, hw_intf);
			byte_pos = rets[IR_BYTE_POS_INDEX];
			bit_pos = rets[IR_BIT_POS_INDEX];
		}

		left_time += p - (u64)ir_wave_num * ir_wave_len_x_gain;
		if (i % IR_HIGHT_HW_DATA_INDEX != 0) {
			add_hw_low_num = (u32) (left_time / hw_wave_len_x_gain);
			if (add_hw_low_num > 0) {
				convert_data.hw_data = ir_to_hw_config->hw_data;
				convert_data.hw_data_num = ir_to_hw_config->hw_data_num;
				convert_data.byte_pos = byte_pos;
				convert_data.bit_pos = bit_pos;
				convert_data.bit_num = add_hw_low_num;
				convert_data.high = false;
				convert_data.pos_record = pos_record;
				rets = append_pulse(&convert_data, hw_intf);
				byte_pos = rets[IR_BYTE_POS_INDEX];
				bit_pos = rets[IR_BIT_POS_INDEX];
				left_time -= (u64)add_hw_low_num * hw_wave_len_x_gain;
			}
		}
	}

	return 0;
}
EXPORT_SYMBOL(oplus_ir_to_hw_data);

static void ir_core_release(struct kref *refs)
{
	kfree(container_of(refs, struct ir_core, refs));
}

static int ir_file_open(struct inode *inode, struct file *file)
{
	struct ir_core *ir = container_of(file->private_data, struct ir_core, misc_dev);

	kref_get(&ir->refs);
	file->private_data = ir;
	return 0;
}

static int ir_file_close(struct inode *inode, struct file *file)
{
	struct ir_core *ir = file->private_data;

	kref_put(&ir->refs, ir_core_release);
	return 0;
}

static int ir_send_pattern(struct ir_core *ir, struct pattern_params *params)
{
	bool power;
	int ret, off;

	mutex_lock(&ir_lock);
	if (ir != g_ir || !transport.ops) {
		ret = -ENODEV;
		goto out;
	}

	power = transport.inf == IR_HW_SPI || transport.inf == IR_HW_PWM;
	if (power) {
		ret = enable_ir_vdd(ir);
		if (ret)
			goto out;
	}

	ret = transport.ops->send(transport.priv, params, transport.inf);
	if (power) {
		off = disable_ir_vdd(ir);
		if (off && ret >= 0)
			ret = off;
	}
out:
	mutex_unlock(&ir_lock);
	return ret < 0 ? ret : 0;
}

static long ir_unlocked_ioctl(struct file *filp, unsigned int cmd, unsigned long arg)
{
	struct ir_core *ir = filp->private_data;
	struct pattern_params __user *user = (void __user *)arg;
	struct pattern_params header, *params;
	enum ir_interface inf;
	int ret;

	switch (cmd) {
	case IR_GET_INF:
		mutex_lock(&ir_lock);
		inf = ir == g_ir ? transport.inf : IR_HW_UNKOWN;
		mutex_unlock(&ir_lock);
		return copy_to_user((void __user *)arg, &inf, sizeof(inf)) ? -EFAULT : 0;
	case IR_SEND_PATTERN:
		if (copy_from_user(&header, user, sizeof(header)))
			return -EFAULT;
		if (header.carrier_freq > MAX_FREQUENCY || header.carrier_freq < MIN_FREQUENCY)
			return -EFAULT;
		if (!header.size)
			return -EINVAL;
		if (header.size > IR_PARAM_MAX_SIZE)
			return -ENOMEM;

		params = vzalloc(struct_size(params, pattern, header.size));
		if (!params)
			return -ENOMEM;

		params->carrier_freq = header.carrier_freq;
		params->size = header.size;
		if (copy_from_user(params->pattern, user->pattern,
				   header.size * sizeof(*params->pattern)))
			ret = -EFAULT;
		else
			ret = ir_send_pattern(ir, params);

		vfree(params);
		return ret;
	default:
		return 0;
	}
}

static const struct file_operations misc_fops = {
	.owner = THIS_MODULE,
	.open = ir_file_open,
	.release = ir_file_close,
	.unlocked_ioctl = ir_unlocked_ioctl,
};

int ir_register_device(struct device_ops *ops, enum ir_interface inf, void *priv, char *name)
{
	int ret = 0;

	if (!ops || !ops->send)
		return -EINVAL;

	mutex_lock(&ir_lock);
	if (!g_ir) {
		ret = -EPROBE_DEFER;
	} else if (transport.ops) {
		ret = -EBUSY;
	} else {
		transport.inf = inf;
		transport.ops = ops;
		transport.name = name;
		transport.priv = priv;
	}
	mutex_unlock(&ir_lock);
	return ret;
}
EXPORT_SYMBOL(ir_register_device);

int ir_unregister_device(enum ir_interface inf)
{
	int ret = 0;

	mutex_lock(&ir_lock);
	if (!transport.ops || inf != transport.inf) {
		ret = -ENODEV;
	} else {
		pr_info("%s ir unregistered, inf %d\n", transport.name, inf);
		transport.inf = IR_HW_UNKOWN;
		transport.ops = NULL;
		transport.name = NULL;
		transport.priv = NULL;
	}
	mutex_unlock(&ir_lock);
	return ret;
}
EXPORT_SYMBOL(ir_unregister_device);

static int ir_core_probe(struct platform_device *pdev)
{
	struct ir_core *ir;
	int ret;

	ir = kzalloc(sizeof(*ir), GFP_KERNEL);
	if (!ir)
		return -ENOMEM;

	kref_init(&ir->refs);
	ret = parse_hw_core_config(&pdev->dev, ir);
	if (ret)
		goto put;

	ir->misc_dev.fops = &misc_fops;
	ir->misc_dev.name = OPLUS_CONSUMER_IR_DEVICE_NAME;
	ir->misc_dev.minor = MISC_DYNAMIC_MINOR;
	mutex_lock(&ir_lock);
	ret = misc_register(&ir->misc_dev);
	if (!ret) {
		platform_set_drvdata(pdev, ir);
		g_ir = ir;
	}
	mutex_unlock(&ir_lock);
	if (!ret)
		return 0;
put:
	kref_put(&ir->refs, ir_core_release);
	return ret;
}

#if (LINUX_VERSION_CODE >= KERNEL_VERSION(6, 12, 0))
static void ir_core_remove(struct platform_device *pdev)
#else  /* KERNEL_VERSION(6, 1, 0) */
static int ir_core_remove(struct platform_device *pdev)
#endif /* KERNEL_VERSION(6, 1, 0) */
{
	struct ir_core *ir = platform_get_drvdata(pdev);

	misc_deregister(&ir->misc_dev);
	mutex_lock(&ir_lock);
	g_ir = NULL;
	if (ir->vdd_enabled && disable_ir_vdd(ir))
		dev_err(&pdev->dev, "failed to disable IR supply\n");
	mutex_unlock(&ir_lock);
	kref_put(&ir->refs, ir_core_release);

#if (LINUX_VERSION_CODE < KERNEL_VERSION(6, 12, 0))
	return 0;
#endif /* KERNEL_VERSION(6, 1, 0) */
}

static struct of_device_id ir_core_of_match_table[] = {
	{
		.compatible = "oplus,kookong_ir_core",/*"kookong,ir-core"*/
	},
	{},
};

static struct platform_driver ir_core_driver_platform = {
	.driver = {
		.name = CORE_MODULE_NAME,
		.owner = THIS_MODULE,
		.of_match_table = ir_core_of_match_table,
	},
	.probe = ir_core_probe,
	.remove = ir_core_remove,
};

module_platform_driver(ir_core_driver_platform);

MODULE_AUTHOR("oplus, Inc.");
MODULE_DESCRIPTION("Oplus Ir Core Module");
MODULE_LICENSE("GPL");
