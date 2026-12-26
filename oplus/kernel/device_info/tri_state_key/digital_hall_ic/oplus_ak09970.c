#include <linux/delay.h>
#include <linux/errno.h>
#include <linux/i2c.h>
#include <linux/input.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/types.h>
#include <linux/slab.h>
#include <linux/workqueue.h>
#include <linux/miscdevice.h>
#include <asm/uaccess.h>
#include <linux/gpio.h>
#include <linux/gpio/consumer.h>
#include <linux/irq.h>
#include <linux/interrupt.h>
#include <linux/of_gpio.h>
#include <linux/regulator/consumer.h>
#include <linux/init.h>
#include <linux/pinctrl/consumer.h>
#include "oplus_ak09970.h"
#include "../oplus_tri_key.h"

#define DHALL_NUM 1
#define TRI_KEY_TAG                  "[tri_state_key] "
#define TRI_KEY_ERR(fmt, args...)\
	pr_err(TRI_KEY_TAG" %s : "fmt, __func__, ##args)
#define TRI_KEY_LOG(fmt, args...)\
	pr_err(TRI_KEY_TAG" %s : "fmt, __func__, ##args)


static struct oplus_dhall_chip *g_chip;

static inline int ak09970_get_irq_gpio_val(struct oplus_dhall_chip *chip)
{
	if (chip->irq_gpiod)
		return gpiod_get_value_cansleep(chip->irq_gpiod);
	return gpio_get_value(chip->irq_gpio);
}

static struct hall_srs ak09970_ranges[] = {
	{"36_04mT", AK09970_HIGH_SENSITIVITY, false},
	{"101_57mT", AK09970_WIDE_RANGE, false},
};

static DEFINE_MUTEX(ak09970_i2c_mutex);
static DEFINE_MUTEX(ak09970_getData_mutex);

#define MAX_I2C_RETRY_TIME 2
static int ak09970_i2c_read_block(struct oplus_dhall_chip *chip, u8 addr, u8 *data, u8 len)
{
	u8 reg_addr = addr;
	int err = 0, retry = 0;
	struct i2c_client *client = chip->client;
	struct i2c_msg msgs[2] = {{0}, {0}};
	u8 *rbuf = NULL;
#if defined(CONFIG_OPLUS_FEATURE_FEEDBACK) || defined(CONFIG_OPLUS_FEATURE_FEEDBACK_MODULE)
	char payload[1024] = {0x00};
#endif

	if (!client) {
		TRI_KEY_LOG("client null\n");
		return -EINVAL;
	} else if (len > AK09970_I2C_REG_MAX_SIZE) {
		TRI_KEY_LOG(" length %d exceeds %d\n", len, AK09970_I2C_REG_MAX_SIZE);
		return -EINVAL;
	}

	rbuf = kzalloc(len,  GFP_KERNEL | GFP_DMA);
	if (!rbuf) {
		TRI_KEY_LOG("rbuf null\n");
		return -ENOMEM;
	}

	mutex_lock(&ak09970_i2c_mutex);

	msgs[0].addr = client->addr;
	msgs[0].flags = 0;
	msgs[0].len = 1;
	msgs[0].buf = &reg_addr;

	msgs[1].addr = client->addr;
	msgs[1].flags = I2C_M_RD;
	msgs[1].len = len;
	msgs[1].buf = rbuf;

	for (retry = 0; retry < MAX_I2C_RETRY_TIME; retry++) {
		err = i2c_transfer(client->adapter, msgs, (sizeof(msgs) / sizeof(msgs[0])));
		/*TRI_KEY_LOG("----ak09970_i2c_read_block: (0x%02X %p %d)\n",addr, data, len);
		dump_stack();*/

		if (err != ARRAY_SIZE(msgs)) {
			TRI_KEY_LOG("i2c_transfer error: (%d %p %d) %d\n", addr, data, len, err);
			msleep(20);
		} else {
			err = 0;
			break;
		}
	}
	if (retry == MAX_I2C_RETRY_TIME) {
		TRI_KEY_LOG("%s: I2C read over retry limit\n", __func__);
#if defined(CONFIG_OPLUS_FEATURE_FEEDBACK) || defined(CONFIG_OPLUS_FEATURE_FEEDBACK_MODULE)
		scnprintf(payload, sizeof(payload),
				"NULL$$EventField@@DownHallRead$$FieldData@@Err%d$$detailData@@%d[%*ph]%d",
				err, addr, len, rbuf, len);
		oplus_kevent_fb(FB_TRI_STATE_KEY, TRIKEY_FB_BUS_TRANS_TYPE, payload);
#endif
		err = -EIO;
	}
	mutex_unlock(&ak09970_i2c_mutex);

	if (!err)
		memcpy(data, rbuf, len);
	if (rbuf) {
		kfree(rbuf);
		rbuf = NULL;
	}

	return err;
}

static int ak09970_i2c_write_block(struct oplus_dhall_chip *chip, u8 addr, u8 *data, u8 len)
{
	int err = 0, retry = 0;
	int i = 0;
	int idx = 0;
	int num = 0;
	char buf[AK09970_I2C_REG_MAX_SIZE] = {0};
	char *wbuf = NULL;
	char rdata[AK09970_I2C_REG_MAX_SIZE] = {0};

	struct i2c_client *client = chip->client;
#if defined(CONFIG_OPLUS_FEATURE_FEEDBACK) || defined(CONFIG_OPLUS_FEATURE_FEEDBACK_MODULE)
	char payload[1024] = {0x00};
#endif

	if (!client) {
		TRI_KEY_LOG("client null.\n");
		return -EINVAL;
	} else if (len >= AK09970_I2C_REG_MAX_SIZE) {
		TRI_KEY_LOG(" length %d exceeds %d\n", len, AK09970_I2C_REG_MAX_SIZE);
		return -EINVAL;
	}

	wbuf = kzalloc(AK09970_I2C_REG_MAX_SIZE, GFP_KERNEL | GFP_DMA);
	if (!wbuf) {
		TRI_KEY_LOG("wbuf alloc failed.\n");
		return -ENOMEM;
	}

	mutex_lock(&ak09970_i2c_mutex);

	wbuf[num++] = addr;
	for (idx = 0; idx < len; idx++) {
		wbuf[num++] = data[idx];
	}

	for (retry = 0; retry < MAX_I2C_RETRY_TIME; retry++) {
		/*TRI_KEY_LOG("----ak09970_i2c_write_block: (0x%02X %p %d)\n",addr, data, len);
		/dump_stack();*/
		err = i2c_master_send(client, wbuf, num);

		if (err != num) {
			if (err >= 0)
				err = -EIO;
			TRI_KEY_LOG("send command error!! %d\n", err);
			msleep(20);
		} else {
			break;
		}
	}
	if (retry == MAX_I2C_RETRY_TIME) {
		TRI_KEY_LOG("%s: I2C write over retry limit\n", __func__);
#if defined(CONFIG_OPLUS_FEATURE_FEEDBACK) || defined(CONFIG_OPLUS_FEATURE_FEEDBACK_MODULE)
		scnprintf(payload, sizeof(payload),
				"NULL$$EventField@@DownHallRead$$FieldData@@Err%d$$detailData@@%d[%*ph]%d",
				err, addr, len, data, len);
		oplus_kevent_fb(FB_TRI_STATE_KEY, TRIKEY_FB_BUS_TRANS_TYPE, payload);
#endif
	}

	mutex_unlock(&ak09970_i2c_mutex);
	if (wbuf) {
		kfree(wbuf);
		wbuf = NULL;
	}

	if (chip->fpga_trans_support) {
		ak09970_i2c_read_block(chip, addr, rdata, len);
		for(i = 0; i < len; i++) {
			if (rdata[i] != data[i]) {
				TRI_KEY_LOG("write regs:%*ph\n", len, rdata);
				TRI_KEY_LOG("read  regs:%*ph\n", len, data);
				break;
			}
		}
		if (i != len) {
			num = 0;
			memset(buf, 0, sizeof(buf));

			mutex_lock(&ak09970_i2c_mutex);
			buf[num++] = addr;
			for (idx = 0; idx < len; idx++) {
				buf[num++] = data[idx];
			}

			for (retry = 0; retry < MAX_I2C_RETRY_TIME; retry++) {
				err = i2c_master_send(client, buf, num);

				if (err != num) {
					if (err >= 0)
						err = -EIO;
					TRI_KEY_LOG("send command error!! %d\n", err);
					msleep(20);
				} else {
					break;
				}
			}
			mutex_unlock(&ak09970_i2c_mutex);
		}
	}
	return err;
}

static int mysqrt(long x)
{
	long temp = 0;
	int res = 0;
	int count = 0;
	if (x == 1 || x == 0)
		return x;
	temp = x / 2;
	while (1) {
		long a = temp;
		count++;
		temp = (temp + x / temp) / 2;
		if (count > MAX_SQRT_TIME) {
			res = temp;
			TRI_KEY_LOG("count = %d, over the max time\n", count);
			return res;
		}
		if (((a - temp) < 2) && ((a - temp) > -2)) {
			res = temp;
			return res;
		}
	}
}

static int ak09970_get_data(struct dhall_data_xyz *data)
{
	int ret = 0;
	int irqval = 0;
	u8 buf[7] = {0};
	short value_x = 0;
	short value_y = 0;
	short value_z = 0;
	long value_v = 0;
	u8 st = 0;
	TRI_KEY_LOG("%s:called", __func__);
	if (g_chip== NULL) {
		TRI_KEY_LOG("g_chip NULL \n");
		return -EINVAL;
	}

	msleep(35);
	mutex_lock(&ak09970_getData_mutex);
	/* (1) read data */
	ret = ak09970_i2c_read_block(g_chip, AK09970_REG_ST1_ZYX/*0x17*/, buf, sizeof(buf));
	if (ret < 0) {
		TRI_KEY_LOG(" fail %d \n", ret);
		goto OUT;
	}

	/* (2) collect data*/
	st = buf[0];
	if (buf[0] & 0x01) {
		value_x = (short)((u16)(buf[5] << 8) + buf[6]);
		value_y = (short)((u16)(buf[3] << 8) + buf[4]);
		value_z = (short)((u16)(buf[1] << 8) + buf[2]);
	} else {
		TRI_KEY_LOG("ak09970 hall:st1(0x%02X%02X) NO_DRDY.\n", buf[0], buf[1]);
		TRI_KEY_LOG("ak09970 hall->[x:%d][y:%d][z:%d]\n", data->hall_x, data->hall_y, data->hall_z);
		// data->hall_x = value_x;
		// data->hall_y = value_y;
		// data->hall_z = value_z;
		data->st = st;
		ret = -EAGAIN;
		goto OUT;
	}
	ret = ak09970_i2c_read_block(g_chip, AK09970_REG_ST1_V, buf, sizeof(buf));
	if (ret < 0) {
		TRI_KEY_LOG(" ak09970_i2c_read_block AK09970_REG_ST1_V fail %d \n", ret);
		goto OUT;
	}
	if (buf[0] & 0x01) {
		value_v = (long)(value_x * value_x) +(long)(value_y * value_y) + (long)(value_z * value_z);
		TRI_KEY_LOG("v data %ld is been changed\n", value_v);
	} else {
		value_v = (long)(((u32)buf[1] << 24) +(u32)(buf[2] << 16) + (u32)(buf[3] << 8) + (u32)buf[4]);
		TRI_KEY_LOG("new hall value  v is %ld\n", value_v);
	}
	data->hall_x = value_x;
	data->hall_y = value_y;
	data->hall_z = value_z;
	data->hall_v = mysqrt(value_v);
	irqval = ak09970_get_irq_gpio_val(g_chip);
	TRI_KEY_LOG("new hall value is x %d, y %d, z %d v %d \n",
			   value_x, value_y, value_z, data->hall_v);
	TRI_KEY_LOG("%s  read irq is %d\n" , __func__, irqval);

OUT:
	mutex_unlock(&ak09970_getData_mutex);
	return ret;
}

static void ak09970_dump_reg(struct seq_file *s)
{
	int i = 0, err = 0;
	int k = 0;
	u8 val[20] = {0};
	u8 *buffer = NULL;
	u8 _buf[20] = {0};
	u8 reg[][2] = {
		{ 0x10, 1},
		{ 0x11, 3},
		{ 0x12, 3},
		{ 0x13, 5},
		{ 0x14, 3},
		{ 0x15, 5},
		{ 0x16, 5},
		{ 0x17, 7},
		{ 0x18, 5},
		{ 0x19, 2},
		{ 0x1a, 2},
		{ 0x1b, 3},
		{ 0x1c, 2},
		{ 0x1d, 3},
		{ 0x1e, 3},
		{ 0x1f, 4},
		{ 0x20, 2},
		{ 0x21, 1},
		{ 0x22, 4},
		{ 0x23, 4},
		{ 0x24, 4},
		{ 0x25, 4}
	};
	TRI_KEY_LOG("%s  enter\n" , __func__);

	buffer = (u8 *)kzalloc(2048, GFP_KERNEL);
	if (!buffer) {
		seq_printf(s, "kzalloc error\n");
		return;
	}
	for (k = 0; k < sizeof(reg) / sizeof(reg[0]); k++) {
		TRI_KEY_LOG("%s:%d,%d,%d, enter\n" , __func__, k, reg[k][0], reg[k][1]);
		memset(_buf, 0, sizeof(_buf));
		memset(val, 0, sizeof(val));
		if (reg[k][1] <= sizeof(val)) {
			err = ak09970_i2c_read_block(g_chip, reg[k][0], val, reg[k][1]);
			if (err < 0) {
				TRI_KEY_LOG("read reg %d error\n", reg[k][0]);
				seq_printf(s, "read reg %d error\n", reg[k][0]);
				kfree(buffer);
				return;
			}
			for (i = 0; i < reg[k][1]; i++) {
				sprintf(_buf,  "reg 0x%x:0x%x\n", reg[k][0], val[i]);
				TRI_KEY_LOG("%s\n", _buf);
				strncat(buffer, _buf, strlen(_buf));
			}
		} else {
			seq_printf(s, "reg len error\n");
		}
	}
	TRI_KEY_LOG("%s\n", buffer);
	seq_printf(s, "%s", buffer);
	kfree(buffer);
	return;
}

static int ak09970_set_reg(int reg, int val)
{
	u8 data = (u8)val;

	if (g_chip == NULL) {
		TRI_KEY_LOG("g_chip NULL \n");
		return -EINVAL;
	}

	ak09970_i2c_write_block(g_chip, (u8)reg, &data, 1);

	return 0;
}

static bool ak09970_is_power_on(void)
{
	if (g_chip == NULL) {
		TRI_KEY_LOG("g_chip NULL \n");
		return false;
	}

	return g_chip->is_power_on;
}


static void ak09970_gpio_set_value(int gpio, int value)
{
	if (gpio_is_valid(gpio)) {
		gpio_set_value(gpio, value);
	}
}


/* vdd / vid power control */
static int ak09970_set_power(struct oplus_dhall_chip *chip, bool on)
{
	int ret = 0;

	if (IS_ERR_OR_NULL(chip->power_2v8)) {
		TRI_KEY_LOG("vdd_2v8 invalid\n");
		return -EINVAL;
	}

	if (IS_ERR_OR_NULL(chip->power_1v8)) {
		TRI_KEY_LOG("vdd1v8 invalid\n");
		return -EINVAL;
	}

	if (on) {
		if (regulator_count_voltages(chip->power_2v8) > 0) {
			ret = regulator_set_voltage(chip->power_2v8, 2856000, 3104000);
			if (ret) {
				TRI_KEY_LOG("Regulator set_vtg failed vdd ret=%d\n", ret);
				return ret;
			}

			ret = regulator_set_load(chip->power_2v8, CURRENT_LOAD_UA);
			if (ret) {
				TRI_KEY_LOG("Regulator set_vtg failed vdd ret=%d\n", ret);
				return ret;
			}
		}
		if (regulator_count_voltages(chip->power_1v8) > 0) {
			ret = regulator_set_voltage(chip->power_1v8, 1800000, 1800000);
			if (ret) {
				TRI_KEY_LOG("Regulator set_vtg failed vcc_i2c ret=%d\n", ret);
				return ret;
			}
		}
		/*enable the 2v8 power*/
		ret = regulator_enable(chip->power_2v8);
		if (ret) {
			TRI_KEY_LOG("Regulator vdd enable failed ret=%d\n", ret);
			return ret;
		}

		/*should enable the 1v8 power*/
		msleep(5);

		ret = regulator_enable(chip->power_1v8);
		if (ret) {
			TRI_KEY_LOG("Regulator vcc_i2c enable failed ret=%d\n", ret);
			regulator_disable(chip->power_2v8);
			return ret;
		}

		chip->is_power_on = true;

	} else {
		int ret_vdd;

		ret = regulator_disable(chip->power_1v8);
		if (ret)
			TRI_KEY_LOG("Regulator vcc_i2c disable failed ret=%d\n", ret);
		msleep(1);
		ret_vdd = regulator_disable(chip->power_2v8);
		if (ret_vdd)
			TRI_KEY_LOG("Regulator vdd disable failed ret=%d\n", ret_vdd);
		if (ret || ret_vdd)
			return ret ?: ret_vdd;
		chip->is_power_on = false;
	}

	return 0;
}

static void ak09970_inttobuff(u8* th, int low, int high)
{
	th[0] = (u8)(((u16)high) >> 8);
	th[1] = (u8)(((u16)high) & 0xFF);
	th[2] = (u8)(((u16)low) >> 8);
	th[3] = (u8)(((u16)low) & 0xFF);
	TRI_KEY_LOG("%s call ,th buf is 0x%02X%02X%02X%02X\n" , __func__, th[0], th[1], th[2], th[3]);
	return;
}


static bool ak09970_update_threshold(int position, short lowthd, short highthd, struct dhall_data_xyz *halldata, int flag)
{
	u8 th[4] = {0};
	u8 sth[4] = {0};
	u8 vth[4] = {0};
	int err = 0;
	u8 data[2] = {0};
	int irqval = 0;
	int second_low = 0;
	int second_high = 0;
	int vlow = 0;
	int vhigh = 0;
	if (g_chip == NULL) {
		TRI_KEY_LOG("g_chip NULL \n");
		return false;
	}

	if (position >= 6) {
		return false;
	}
	irqval = ak09970_get_irq_gpio_val(g_chip);
	TRI_KEY_LOG("%s  read irq1 is %d\n" , __func__, irqval);
	/*	err = ak09970_i2c_write_block(g_chip, AK09970_REG_SWX1, th, 4);
	if (err < 0) {
		TRI_KEY_LOG("%s: clear AK09970_REG_SWX1 fail %d \n", __func__, err);
		return err;
	}
	err = ak09970_i2c_write_block(g_chip, AK09970_REG_SWX1+1, sth, 4);
	if (err < 0) {
		TRI_KEY_LOG("%s: clear AK09970_REG_SWY1 fail %d \n", __func__, err);
		return err;
	}
	err = ak09970_i2c_write_block(g_chip, AK09970_REG_SWX1+3, vth, 4);
	if (err < 0) {
		TRI_KEY_LOG("%s: clear AK09970_REG_SWX1 fail %d \n", __func__, err);
		return err;
	}  */
	switch (position) {
	case UP_STATE:
		if (flag) {
			lowthd = halldata->hall_x + YBOP_TOL;
			highthd = lowthd + 1;
		} else {
			lowthd = halldata->hall_x - YBOP_TOL;
			highthd = lowthd + 1;
		}
		break;
	case DOWN_STATE:
		if (flag) {
			lowthd = halldata->hall_x - YBRP_TOL;
			highthd = lowthd + 1;
		} else {
			lowthd = halldata->hall_x + YBRP_TOL;
			highthd = lowthd + 1;
		}

		break;
	case MID_STATE:
		break;
	default:
		break;
	}
	ak09970_inttobuff(th, lowthd, highthd);
	TRI_KEY_LOG("lowthd = %d, highthd=%d.\n", lowthd, highthd);
	switch (position) {
	case UP_STATE:
		if (flag) {
			data[0] = 0x02;
		} else {
			data[0] = 0x03;
		}
		data[1] = 0x16;
		err = ak09970_i2c_write_block(g_chip, AK09970_REG_CNTL1, data, 2);
		if (err < 0) {
			TRI_KEY_LOG("UP_STATE interupt fail %d \n", err);
			return false;
		}
		err = ak09970_i2c_write_block(g_chip, AK09970_REG_SWX1, th, 4);
		if (err < 0) {
			TRI_KEY_LOG("%s: clear AK09970_REG_SWX1 fail %d \n", __func__, err);
			return false;
		}
		second_low = halldata->hall_y - 2701;
		second_high = halldata->hall_y - 2700;
		ak09970_inttobuff(sth, second_low, second_high);
		err = ak09970_i2c_write_block(g_chip, AK09970_REG_SWX1+1, sth, 4);
		if (err < 0) {
			TRI_KEY_LOG("%s: write AK09970_REG_SWX1 fail %d \n", __func__, err);
			return false;
		}
		vlow = halldata->hall_v + XBRP_TOL;
		vhigh = halldata->hall_v + XBOP_TOL;
		ak09970_inttobuff(vth, vlow, vhigh);
		TRI_KEY_LOG("UP_STATE xlow=%d,xhigh=%d, ylow=%d,yhigh=%d, vlow=%d, vhigh = %d\n", lowthd, highthd, second_low, second_high, vlow, vhigh);
		err = ak09970_i2c_write_block(g_chip, AK09970_REG_SWX1+3, vth, 4);
		if (err < 0) {
			TRI_KEY_LOG("%s: write AK09970_REG_SWX1 fail %d \n", __func__, err);
			return false;
		}
		err = ak09970_i2c_read_block(g_chip, AK09970_REG_CNTL1, data, 2);
		TRI_KEY_LOG("%s UP_STATE AK09970_REG_CNTL1 0x20 data is 0x%02X%02X \n", __func__, data[0], data[1]);
		break;
	case DOWN_STATE:
		if (flag) {
			data[0] = 0x03;
		} else {
			data[0] = 0x02;
		}
		data[1] = 0x16;
		err = ak09970_i2c_write_block(g_chip, AK09970_REG_CNTL1, data, 2);
		if (err < 0) {
			TRI_KEY_LOG("%s: write AK09970_REG_SWX1 fail %d \n", __func__, err);
			return false;
		}
		err = ak09970_i2c_write_block(g_chip, AK09970_REG_SWX1, th, 4);
		if (err < 0) {
			TRI_KEY_LOG("%s: write AK09970_REG_SWX1 fail %d \n", __func__, err);
			return false;
		}
		second_low = halldata->hall_y - YBOP_TOL;
		second_high = halldata->hall_y - YBRP_TOL;
		ak09970_inttobuff(sth, second_low, second_high);
		err = ak09970_i2c_write_block(g_chip, AK09970_REG_SWX1+1, sth, 4);
		if (err < 0) {
			TRI_KEY_LOG("%s: write AK09970_REG_SWX1 fail %d \n", __func__, err);
			return false;
		}
		vlow = halldata->hall_v + XBRP_TOL;
		vhigh = halldata->hall_v + XBOP_TOL;
		ak09970_inttobuff(vth, vlow, vhigh);
		err = ak09970_i2c_write_block(g_chip, AK09970_REG_SWX1+3, vth, 4);
		if (err < 0) {
			TRI_KEY_LOG("%s: write AK09970_REG_SWX1 fail %d \n", __func__, err);
			return false;
		}
		err = ak09970_i2c_read_block(g_chip, AK09970_REG_SWX1, th, 4);
		if (err < 0) {
			TRI_KEY_LOG("%s: write AK09970_REG_SWX1 fail %d \n", __func__, err);
			return false;
		}
		TRI_KEY_LOG("DOWN_STATE xlow=%d,xhigh=%d, ylow=%d,yhigh=%d, vlow=%d, vhigh = %d\n", lowthd, highthd, second_low, second_high, vlow, vhigh);
		err = ak09970_i2c_read_block(g_chip, AK09970_REG_CNTL1, data, 2);
		if (err < 0) {
			TRI_KEY_LOG("%s: read AK09970_REG_SWX1 fail %d \n", __func__, err);
			return false;
		}
		TRI_KEY_LOG("%s DOWN_STATE AK09970_REG_CNTL1 0x20 data is 0x%02X%02X \n", __func__, data[0], data[1]);
		err = ak09970_i2c_read_block(g_chip, AK09970_REG_SWX1+3, vth, 4);
		if (err < 0) {
			TRI_KEY_LOG("%s: read AK09970_REG_SWX1 fail %d \n", __func__, err);
			return false;
		}
		break;
	case MID_STATE:
		if((halldata->hall_x < 0)&& (halldata->hall_y < 0)) {
			data[0] = 0x00;
			second_low = halldata->hall_x + XBRP_TOL;
			second_high = halldata->hall_x + XBOP_TOL;
			lowthd = halldata->hall_y +YBRP_TOL;
			highthd = halldata->hall_y +YBOP_TOL;
		} else if ((halldata->hall_x < 0) && (halldata->hall_y >= 0)) {
			data[0] = 0x02;
			second_low = halldata->hall_x + XBRP_TOL;
			second_high = halldata->hall_x + XBOP_TOL;
			lowthd = halldata->hall_y - YBOP_TOL;
			highthd = halldata->hall_y - YBRP_TOL;
		} else if ((halldata->hall_x >= 0) && (halldata->hall_y < 0)) {
			data[0] = 0x01;
			second_low = halldata->hall_x - YBOP_TOL;
			second_high = halldata->hall_x - YBRP_TOL;
			lowthd = halldata->hall_y + YBRP_TOL;
			highthd = halldata->hall_y + YBOP_TOL;
		} else {
			data[0] = 0x03;
			second_low = halldata->hall_x - YBOP_TOL;
			second_high = halldata->hall_x - YBRP_TOL;
			lowthd = halldata->hall_y - YBOP_TOL;
			highthd = halldata->hall_y - YBRP_TOL;
		}
		data[1] = 0x16;
		err = ak09970_i2c_write_block(g_chip, AK09970_REG_CNTL1, data, 2);
		if (err < 0) {
			TRI_KEY_LOG("MID_STATE interupt fail %d \n", err);
			return false;
		}
		ak09970_inttobuff(th, lowthd, highthd);
		err = ak09970_i2c_read_block(g_chip, AK09970_REG_CNTL1, data, 2);
		if (err < 0) {
			TRI_KEY_LOG("%s: read AK09970_REG_SWX1 fail %d \n", __func__, err);
			return false;
		}
		err = ak09970_i2c_write_block(g_chip, AK09970_REG_SWX1 + 1, th, 4);
		if (err < 0) {
			TRI_KEY_LOG("%s: clear AK09970_REG_SWX1 fail %d \n", __func__, err);
			return false;
		}
		ak09970_inttobuff(sth, second_low, second_high);
		err = ak09970_i2c_write_block(g_chip, AK09970_REG_SWX1, sth, 4);
		if (err < 0) {
			TRI_KEY_LOG("%s: clear AK09970_REG_SWX1 fail %d \n", __func__, err);
			return false;
		}
		vlow = halldata->hall_v + XBRP_TOL;
		vhigh = halldata->hall_v + XBOP_TOL;
		ak09970_inttobuff(vth, vlow, vhigh);
		TRI_KEY_LOG("MID_STATE xlow=%d,xhigh=%d, ylow=%d,yhigh=%d, vlow=%d, vhigh = %d\n", lowthd, highthd, second_low, second_high, vlow, vhigh);
		err = ak09970_i2c_write_block(g_chip, AK09970_REG_SWX1+3, vth, 4);
		if (err < 0) {
			TRI_KEY_LOG("%s: clear AK09970_REG_SWX1 fail %d \n", __func__, err);
			return false;
		}
		break;
	default:
		break;
	}
	irqval = ak09970_get_irq_gpio_val(g_chip);
	TRI_KEY_LOG("%s  read irq3 is %d\n" , __func__, irqval);
	if (err < 0) {
		TRI_KEY_LOG("fail %d\n", err);
		return false;
	} else {
		return true;
	}
}

/* functions for interrupt handler */
static irqreturn_t ak09970_irq_handler(int irq, void *dev_id)
{
	struct extcon_dev_data *hall_dev = NULL;
	struct monitor_data *moni = NULL;

	TRI_KEY_LOG("call \n");

	if (!g_chip || dev_id != g_chip->client)
		return IRQ_NONE;
	hall_dev = i2c_get_clientdata(g_chip->client);
	if (!hall_dev)
		return IRQ_NONE;
	if (g_chip->ws)
		__pm_stay_awake(g_chip->ws);
	if (!READ_ONCE(hall_dev->bus_ready))
		wait_event_interruptible_timeout(g_chip->wait,
						 READ_ONCE(hall_dev->bus_ready),
						 msecs_to_jiffies(50));

	if (!READ_ONCE(hall_dev->bus_ready)) {
		TRI_KEY_LOG("The device not resume 50 ms!");
		mutex_lock(&hall_dev->mtx);
		moni = &hall_dev->monitor_data;
		moni->irq_need_dev_resume_all_count++;
		mutex_unlock(&hall_dev->mtx);
		goto exit;
	}

	threeaxis_hall_irq_handler(DHALL_0);

exit:
	if (g_chip->ws) {
		__pm_relax(g_chip->ws);
	}

	return IRQ_HANDLED;
}

static int ak09970_setup_eint(struct oplus_dhall_chip *chip)
{
	int ret = 0;

	if (chip->id >= DHALL_NUM) {
		TRI_KEY_LOG("hall id is invalid %d.\n", chip->id);
		return -EINVAL;
	}

	/* Use gpiod so Linux 7.3 gpiolib-shared proxies work when pin 97 is shared with DSI panels.
	 * https://android.googlesource.com/kernel/common/+/refs/heads/android18-7.3/drivers/gpio/gpiolib-shared.c
	 */
	chip->irq_gpiod = devm_gpiod_get(&chip->client->dev, "dhall,irq", GPIOD_IN);
	if (IS_ERR(chip->irq_gpiod)) {
		ret = PTR_ERR(chip->irq_gpiod);
		if (ret != -ENOENT || !gpio_is_valid(chip->irq_gpio))
			return ret;
		chip->irq_gpiod = NULL;
		ret = devm_gpio_request_one(&chip->client->dev, chip->irq_gpio,
					    GPIOF_IN, "ak09970-irq");
		if (ret)
			return ret;
	}

	msleep(50);
	chip->irq = chip->irq_gpiod ? gpiod_to_irq(chip->irq_gpiod) :
				      gpio_to_irq(chip->irq_gpio);
	if (chip->irq <= 0)
		return chip->irq ?: -EINVAL;

	TRI_KEY_LOG("GPIO %d irq:%d \n", chip->irq_gpio, chip->irq);

	return ret;
}

static void ak09970_release_irq(void *data)
{
	struct oplus_dhall_chip *chip = data;

	if (chip->irq_wake) {
		if (disable_irq_wake(chip->irq))
			TRI_KEY_ERR("failed to disable IRQ wake\n");
		else
			chip->irq_wake = false;
	}
	free_irq(chip->irq, chip->client);
	chip->irq_registered = false;
	chip->irq_enabled = false;
}

static void ak09970_enable_wake(struct oplus_dhall_chip *chip)
{
	if (!chip->irq_wake && chip->irq_registered) {
		if (!enable_irq_wake(chip->irq))
			chip->irq_wake = true;
		else
			TRI_KEY_ERR("failed to enable IRQ wake\n");
	}
}

static int ak09970_set_detection_mode(u8 mode)
{
	u8 data[2] = {0};
	int err = 0;
	u8 sdata[4] = {0};
	TRI_KEY_LOG("%s call.\n", __func__);
	if (g_chip== NULL) {
		TRI_KEY_LOG("g_chip NULL \n");
		return -EINVAL;
	}

	if (mode == DETECTION_MODE_INTERRUPT) { /*interrupt mode*/
			TRI_KEY_LOG("%s DETECTION_MODE_INTERRUPT.\n", __func__);
			err = ak09970_i2c_read_block(g_chip, AK09970_REG_SWX1, sdata, 4);
			if (err < 0) {
				TRI_KEY_LOG("config interupt fail %d \n", err);
				return err;
			}
			TRI_KEY_LOG("%s  AK09970_REG_SWX1 0x22 data is 0x%02X%02X%02X%02X \n", __func__, sdata[0], sdata[1], sdata[2], sdata[3]);
			if (!g_chip->irq_registered) {
				err = request_threaded_irq(g_chip->irq, NULL, ak09970_irq_handler,
						IRQF_TRIGGER_LOW | IRQF_ONESHOT, "ak09970_0",
						g_chip->client);
				if (err)
					return err;
				g_chip->irq_registered = true;
				g_chip->irq_enabled = true;
				err = devm_add_action_or_reset(&g_chip->client->dev,
							       ak09970_release_irq, g_chip);
				if (err)
					return err;
				ak09970_enable_wake(g_chip);
			}
	} else {
			TRI_KEY_LOG("%s not DETECTION_MODE_INTERRUPT.\n", __func__);
			err = ak09970_i2c_write_block(g_chip, AK09970_REG_CNTL1, data, 2);
			if (err < 0) {
				TRI_KEY_LOG("config interupt fail %d \n", err);
				return err;
			}
	}

	err = ak09970_i2c_read_block(g_chip, AK09970_REG_CNTL1, data, 2);
	TRI_KEY_LOG("%s AK09970_REG_CNTL1 0x20 data is 0x%02X%02X \n", __func__, data[0], data[1]);
	return 0;
}

static int ak09970_enable_irq(bool enable)
{
	struct extcon_dev_data *hall_dev;

	if (!g_chip || !g_chip->irq_registered)
		return -EINVAL;
	hall_dev = i2c_get_clientdata(g_chip->client);
	if (!hall_dev)
		return -EINVAL;

	mutex_lock(&hall_dev->mtx);
	if (enable != g_chip->irq_enabled) {
		if (enable)
			enable_irq(g_chip->irq);
		else
			disable_irq_nosync(g_chip->irq);
		WRITE_ONCE(g_chip->irq_enabled, enable);
	}
	mutex_unlock(&hall_dev->mtx);
	return 0;
}

static int ak09970_clear_irq(void)
{
	if (g_chip == NULL) {
		TRI_KEY_LOG("g_chip NULL \n");
		return -EINVAL;
	}

	/*ak09970_clear_interrupt(g_chip);*/

	return 0;
}

static int ak09970_get_irq_state(void)
{
	if (g_chip == NULL) {
		TRI_KEY_LOG("g_chip NULL \n");
		return -EINVAL;
	}

	return READ_ONCE(g_chip->irq_enabled);
}

static void ak09970_set_sensitivity(char *value)
{
	int i = 0;
	struct hall_srs *srs = NULL;

	TRI_KEY_LOG("%s\n", __func__);

	for (i = 0; i < sizeof(ak09970_ranges) / sizeof(struct hall_srs); i++) {
		srs = &ak09970_ranges[i];
		if (!strncmp(srs->name, value, strlen(srs->name))) {
			break;
		} else {
			srs = NULL;
		}
	}

	if (!srs) {
		TRI_KEY_LOG("%s not match\n", value);
		return;
	}
}

static int ak09970_reset_device(struct oplus_dhall_chip *chip)
{
	int err = 0;
	u8 data = 0;
	u8 rdata = 0;

	TRI_KEY_LOG("%s call \n", __func__);
	data = AK09970_VAL_SRST_RESET;
	err = ak09970_i2c_write_block(chip, AK09970_REG_SRST, &data, 1);
	if (err < 0) {
		TRI_KEY_LOG("sw-reset failed(%d)", err);
		return err;
	}
	msleep(5); /* wait 5ms*/
	rdata = 0x2a;/*low power consumption mode*/
	TRI_KEY_LOG("%s  sensor mode is %d\n" , __func__, rdata);
	err = ak09970_i2c_write_block(chip, AK09970_REG_CNTL2, &rdata, 1);
	if (err < 0) {
		TRI_KEY_LOG("AK09970_REG_CNTL2 failed(%d)", err);
		return err;
	}

	if (err < 0) {
		TRI_KEY_LOG("ak09970 failed to set hidden\n");
	}

	return err;
}

static int ak09970_parse_dts(struct oplus_dhall_chip *chip, struct extcon_dev_data *hall_dev)
{
	struct device_node *np = NULL;
	int rc = 0;
	/*uint32_t data_range;*/
	uint32_t value;

	np = chip->client->dev.of_node;
	chip->irq_gpio = of_get_named_gpio(np, "dhall,irq-gpio", 0);

	chip->reset_gpio = of_get_named_gpio(np, "dhall,reset-gpio", 0);
	TRI_KEY_LOG("reset gpio is %d.\n", chip->reset_gpio);
	if (chip->reset_gpio == -EPROBE_DEFER)
		return -EPROBE_DEFER;
	if (gpio_is_valid(chip->reset_gpio)) {
		rc = devm_gpio_request_one(&chip->client->dev, chip->reset_gpio,
					   GPIOF_OUT_INIT_LOW, "dhall,reset-gpio");
		if (rc)
			return rc;
	}

	chip->power_2v8 = devm_regulator_get(&chip->client->dev, "vdd_2v8");
	if (IS_ERR(chip->power_2v8))
		return PTR_ERR(chip->power_2v8);

	chip->power_1v8 = devm_regulator_get(&chip->client->dev, "vcc_1v8");
	if (IS_ERR(chip->power_1v8))
		return PTR_ERR(chip->power_1v8);

	chip->pctrl = devm_pinctrl_get(&chip->client->dev);
	if (IS_ERR(chip->pctrl))
		return PTR_ERR(chip->pctrl);
	chip->irq_state = pinctrl_lookup_state(chip->pctrl, "hall_interrupt_input");
	if (IS_ERR(chip->irq_state))
		return PTR_ERR(chip->irq_state);

	chip->enable_hidden = of_property_read_bool(np, "hall,bias_support");
	if (chip->enable_hidden) {
		rc = of_property_read_u32(np, "hall,bias-ratio", &value);
		if (rc) {
			chip->bias_ratio = 100;
		} else {
			chip->bias_ratio = value;
		}
	}

	chip->is_turn_upside_down = of_property_read_bool(np, "turn_upside_down");
	if (chip->is_turn_upside_down) {
		TRI_KEY_LOG(" %d: Supports up-down position reversal.\n", chip->is_turn_upside_down);
	} else {
		chip->is_turn_upside_down = false;
	}
	chip->fpga_trans_support = of_property_read_bool(np, "fpga_trans_support");
	if (chip->fpga_trans_support) {
		TRI_KEY_LOG("Supports fpga transmit.\n");
	} else {
		chip->fpga_trans_support = false;
	}

	hall_dev->secondry_panel_notify = of_property_read_bool(np, "secondry_panel_notify");
	TRI_KEY_LOG("%s:secondry_panel_notify:%d\n", __func__, hall_dev->secondry_panel_notify);
	return 0;
}

static int ak09970_communicate_test(void)
{
	u8 buf[4] = {0};
	int ret = -1;
	if (g_chip == NULL) {
		TRI_KEY_ERR("ak09970 == NULL");
		return ret;
	}
	ret = ak09970_i2c_read_block(g_chip, ak09970_REG_PERSINT, buf, sizeof(buf));
	if (ret < 0) {
		TRI_KEY_LOG(" fail %d \n", ret);
		return ret;
	}
	if ((buf[0] == ak09970_COMPANY_ID) && (buf[1] == ak09970_DEVICE_ID)) {
		ret = 0;
	} else {
		ret = -1;
		TRI_KEY_ERR("current device id(0x%02X), company id(0x%02X)", buf[0], buf[1]);
	}

	return ret;
}

static struct dhall_operations  ak09970_ops = {
	.enable_irq = ak09970_enable_irq,
	.clear_irq = ak09970_clear_irq,
	.get_irq_state = ak09970_get_irq_state,
	.set_detection_mode = ak09970_set_detection_mode,
	.update_threeaxis_threshold = ak09970_update_threshold,
	.dump_regs = ak09970_dump_reg,
	.set_reg = ak09970_set_reg,
	.is_power_on = ak09970_is_power_on,
	.set_sensitivity = ak09970_set_sensitivity,
	.get_threeaxis_data  = ak09970_get_data,
	.communicate_test = ak09970_communicate_test,
};

#if IS_ENABLED(CONFIG_DRM_OPLUS_PANEL_NOTIFY) || IS_ENABLED(CONFIG_QCOM_PANEL_EVENT_NOTIFIER)
static void ak09970_release_panels(void *data)
{
	struct extcon_dev_data *hall_dev = data;

	drm_panel_put(hall_dev->active_panel_sec);
	drm_panel_put(hall_dev->active_panel);
}

static int register_panel_notifier(struct extcon_dev_data *hall_dev, struct oplus_dhall_chip *chip, int panel_id)
{
	int retry = 0;

	for(retry = 0; retry < MAX_RETRY_PANEL; retry++) {
		switch (panel_id) {
		case PRIMARY_PANEL:
			hall_dev->active_panel = trikey_dev_get_panel(chip->client->dev.of_node, PRIMARY_PANEL);
			break;
		case SECONDARY_PANEL:
			hall_dev->active_panel_sec = trikey_dev_get_panel(chip->client->dev.of_node, SECONDARY_PANEL);
			break;
		default:
			hall_dev->active_panel = trikey_dev_get_panel(chip->client->dev.of_node, PRIMARY_PANEL);
			break;
		}

		if (panel_id == SECONDARY_PANEL ? hall_dev->active_panel_sec : hall_dev->active_panel) {
			TRI_KEY_ERR("Success to get panel for panelID[%d]\n", panel_id);
			break;
		}
		msleep(500);
	}

	if (retry == MAX_RETRY_PANEL) {
		TRI_KEY_ERR("ts check panel dt failed\n");
		return -EPROBE_DEFER; /* retry */
	}

	return 0;
}

#endif

static void ak09970_release_chip(void *data)
{
	struct oplus_dhall_chip *chip = data;

	if (chip->ws)
		wakeup_source_unregister(chip->ws);
	if (chip->is_power_on)
		ak09970_set_power(chip, false);
	i2c_set_clientdata(chip->client, NULL);
	WRITE_ONCE(g_chip, NULL);
}

#if LINUX_VERSION_CODE >= KERNEL_VERSION(6,6,0)
static int ak09970_i2c_probe(struct i2c_client *client)
#else
static int ak09970_i2c_probe(struct i2c_client *client, const struct i2c_device_id *id)
#endif
{
	struct oplus_dhall_chip *chip = NULL;
	struct extcon_dev_data	*hall_dev = NULL;
	int err = 0;

	TRI_KEY_LOG("call \n");

	chip = devm_kzalloc(&client->dev, sizeof(struct oplus_dhall_chip), GFP_KERNEL);
	if (!chip) {
		TRI_KEY_LOG("kernel memory alocation was failed \n");
		return -ENOMEM;
	}

	if (!i2c_check_functionality(client->adapter, I2C_FUNC_I2C)) {
		TRI_KEY_LOG("i2c unsupported\n");
		return -EOPNOTSUPP;
	}

	hall_dev = devm_kzalloc(&client->dev, sizeof(*hall_dev), GFP_KERNEL);
	if (!hall_dev) {
		TRI_KEY_ERR("kernel memory alocation was failed\n");
		return -ENOMEM;
	}

	chip->client = client;
	hall_dev->client = client;
	hall_dev->dev = &client->dev;
	mutex_init(&hall_dev->mtx);
	err = ak09970_parse_dts(chip, hall_dev);
	if (err)
		return err;

/* ts check panel dt */
#if IS_ENABLED(CONFIG_DRM_OPLUS_PANEL_NOTIFY) || IS_ENABLED(CONFIG_QCOM_PANEL_EVENT_NOTIFIER)
	err = register_panel_notifier(hall_dev, chip, PRIMARY_PANEL);
	if (err == (-EPROBE_DEFER)) {
		return err; /* retry */
	}

	if (hall_dev->secondry_panel_notify) {
		TRI_KEY_LOG("need register secondry panel notifier\n");
		register_panel_notifier(hall_dev, chip, SECONDARY_PANEL);
	}
	err = devm_add_action_or_reset(&client->dev, ak09970_release_panels, hall_dev);
	if (err)
		return err;
#endif
	if (cmpxchg(&g_chip, NULL, chip))
		return -EBUSY;
	i2c_set_clientdata(client, hall_dev);
	err = devm_add_action_or_reset(&client->dev, ak09970_release_chip, chip);
	if (err)
		return err;

	err = pinctrl_select_state(chip->pctrl, chip->irq_state);
	if (err)
		return err;
	err = ak09970_set_power(chip, true);
	if (err)
		return err;
	ak09970_gpio_set_value(chip->reset_gpio, 0);
	mdelay(1);
	ak09970_gpio_set_value(chip->reset_gpio, 1);
	mdelay(1);

	err = ak09970_reset_device(chip);
	if (err < 0) {
		TRI_KEY_LOG("ak09970_reset_device fail %d\n", err);
		return chip->fpga_trans_support ? -EPROBE_DEFER : err;
	}

	err = ak09970_setup_eint(chip);
	if (err)
		return err;

	init_waitqueue_head(&chip->wait);
	hall_dev->bus_ready = true;
#if (LINUX_VERSION_CODE < KERNEL_VERSION(4, 9, 0))
	chip->ws = wakeup_source_register(dev_name(&chip->client->dev));
#else
	chip->ws = wakeup_source_register(&chip->client->dev, dev_name(&chip->client->dev));
#endif

	if (!chip->ws)
		return -ENOMEM;
	err = oplus_register_hall("three_axis_hall", &ak09970_ops, hall_dev);
	if (err)
		return err;

	err = oplus_hall_register_notifier();
	if (err)
		oplus_hall_unregister_notifier();
	return err;
}

#if (LINUX_VERSION_CODE >= KERNEL_VERSION(6, 1, 0))
static void ak09970_i2c_remove(struct i2c_client *client)
#else
static int ak09970_i2c_remove(struct i2c_client *client)
#endif
{
	oplus_hall_unregister_notifier();
#if (LINUX_VERSION_CODE >= KERNEL_VERSION(6, 1, 0))
#else
	return 0;
#endif
}

static int ak09970_i2c_suspend(struct device *dev)
{
	struct extcon_dev_data *hall_dev = NULL;
	TRI_KEY_LOG("%s: is called\n", __func__);

	if (!g_chip)
		return 0;

	if (g_chip->irq == 0)
		return 0;

	hall_dev = i2c_get_clientdata(g_chip->client);
	if (hall_dev) {
		mutex_lock(&hall_dev->mtx);
		WRITE_ONCE(hall_dev->bus_ready, false);
		if (hall_dev->health_monitor_support)
			hall_dev->monitor_data.pm_suspend_count++;
		mutex_unlock(&hall_dev->mtx);
	}
	ak09970_enable_wake(g_chip);

	return 0;
}

static int ak09970_i2c_resume(struct device *dev)
{
	struct extcon_dev_data *hall_dev = NULL;
	TRI_KEY_LOG("%s: is called\n", __func__);

	if (!g_chip)
		return 0;

	if (g_chip->irq == 0)
		return 0;

	hall_dev = i2c_get_clientdata(g_chip->client);
	if (hall_dev) {
		mutex_lock(&hall_dev->mtx);
		WRITE_ONCE(hall_dev->bus_ready, true);
		if (hall_dev->health_monitor_support)
			hall_dev->monitor_data.pm_resume_count++;
		mutex_unlock(&hall_dev->mtx);
	}
	wake_up_interruptible(&g_chip->wait);

	return 0;
}

static const struct of_device_id ak09970_match[] = {
	{ .compatible = "oplus,dhall-ak09970"},
	{},
};

static const struct i2c_device_id ak09970_id[] = {
	{"dhall-ak09970", 0 },
	{},
};
MODULE_DEVICE_TABLE(i2c, ak09970_id);

static const struct dev_pm_ops ak09970_pm_ops = {
	.suspend = ak09970_i2c_suspend,
	.resume = ak09970_i2c_resume,
};

static struct i2c_driver ak09970_i2c_driver = {
	.driver = {
		.name	= "dhall-ak09970",
		.of_match_table =  ak09970_match,
		.pm = &ak09970_pm_ops,
	},
	.probe		= ak09970_i2c_probe,
	.remove		= ak09970_i2c_remove,
	.id_table	= ak09970_id,
};

static int __init ak09970_init(void)
{
	int ret = 0;

	TRI_KEY_LOG("call\n");
	ret = i2c_add_driver(&ak09970_i2c_driver);
	if (ret != 0) {
		TRI_KEY_LOG("ak09970_init failed, %d\n", ret);
	}
	return ret;
}

static void __exit ak09970_exit(void)
{
	TRI_KEY_LOG("call\n");
	i2c_del_driver(&ak09970_i2c_driver);
}

module_init(ak09970_init);
module_exit(ak09970_exit);

MODULE_DESCRIPTION("AK09970 hallswitch driver");
MODULE_LICENSE("GPL");
