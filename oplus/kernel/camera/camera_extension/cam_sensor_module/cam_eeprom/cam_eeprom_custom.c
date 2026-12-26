#include <linux/module.h>
#include <linux/slab.h>
#include <linux/uaccess.h>
#include <linux/crc32.h>
#include "cam_sensor_io_custom.h"
#include "cam_debug.h"
#include <linux/of.h>
#include <linux/of_gpio.h>
#include "cam_eeprom_custom.h"

#define         USER_MAT                0
#define         INF_MAT0                1
#define         INF_MAT1                2
#define         INF_MAT2                4
#define         CMD_IO_ADR_ACCESS       0xC000              // IO Write Access
#define         CMD_IO_DAT_ACCESS       0xD000              // IO Read Access
#define         CMD_IO_WR_ACCESS        0x5000              // IO Write Access
#define         CMD_IO_WRDAT_ACCESS     0x5001              // IO Read Access
#define         SEMCO_EEPROM_TOTAL_SIZE 1792
#define         WRITE_SEM1217_EEPROM_MAX_LENGTH  64
#define         WRITE_SEM1217_EEPROM_BASE_ADDRESS  0xC000
#define         EEPROM_FUNCTION_OV64B40_SEM1217S  1
#define         EEPROM_FUNCTION_IMX766_FM24C256E  2

uint64_t        total_size=0;
bool chip_version_old = FALSE;
static DEFINE_MUTEX(actuator_ois_eeprom_shared_mutex);

extern struct v4l2_subdev_core_ops cam_eeprom_subdev_core_ops;

static struct v4l2_subdev_core_ops g_eeprom_core_ops;

struct cam_sensor_i2c_reg_array fm24pc256e_write_cc_enable_setting[] = {
    {.reg_addr = 0xFF,   .reg_data = 0x35, .delay = 0x00, .data_mask = 0x00}, \
};

struct cam_sensor_i2c_reg_array fm24pc256e_wp_disable_setting[] = {
    {.reg_addr = 0x06CA, .reg_data = 0x2D, .delay = 0x00, .data_mask = 0x00}, \
};

struct cam_sensor_i2c_reg_array fm24pc256e_wp_enable_setting[] = {
    {.reg_addr = 0x06CA, .reg_data = 0x2F, .delay = 0x00, .data_mask = 0x00}, \
};


//********************************************************************************
// Function Name 	: IOWrite32A
//********************************************************************************
int EEPROM_RamWrite32A(struct cam_eeprom_ctrl_t *e_ctrl,uint32_t addr, uint32_t data) {
	int32_t rc = 0;
	int retry = 3;
	int i;

	struct cam_sensor_i2c_reg_array i2c_write_setting = {
		.reg_addr = addr,
		.reg_data = data,
		.delay = 0x00,
		.data_mask = 0x00,
	};
	struct cam_sensor_i2c_reg_setting i2c_write = {
		.reg_setting = &i2c_write_setting,
		.size = 1,
		.addr_type = CAMERA_SENSOR_I2C_TYPE_WORD,
		.data_type = CAMERA_SENSOR_I2C_TYPE_DWORD,
		.delay = 0x00,
	};

	if (e_ctrl == NULL) {
		CAM_EXT_ERR(CAM_EXT_EEPROM,"Invalid Args");
		return -EINVAL;
	}

	for(i = 0; i < retry; i++) {
		if(e_ctrl->change_cci && chip_version_old == FALSE) {
			rc = cam_ext_io_dev_write(e_ctrl->io_master_info_ois.cci_client, &i2c_write);
			if (rc < 0) {
				CAM_EXT_ERR(CAM_EXT_EEPROM,"write 0x%04x failed, retry:%d", addr, i+1);
			} else {
				return rc;
			}
		} else {
			rc = cam_ext_io_dev_write(e_ctrl->io_master_info.cci_client, &i2c_write);
			if (rc < 0) {
				CAM_EXT_ERR(CAM_EXT_EEPROM,"write 0x%04x failed, retry:%d", addr, i+1);
			} else {
				return rc;
			}
		}
	}
	return rc;
}

int EEPROM_RamRead32A(struct cam_eeprom_ctrl_t *e_ctrl,uint32_t addr, uint32_t* data) {
	int32_t rc = 0;
	int retry = 3;
	int i;

	if (e_ctrl == NULL) {
		CAM_EXT_ERR(CAM_EXT_EEPROM,"Invalid Args");
		return -EINVAL;
	}

	for(i = 0; i < retry; i++) {
		if(e_ctrl->change_cci && chip_version_old == FALSE) {
			rc = cam_ext_io_dev_read(e_ctrl->io_master_info_ois.cci_client,
						(uint32_t)addr,
						(uint32_t *)data,
						CAMERA_SENSOR_I2C_TYPE_WORD, CAMERA_SENSOR_I2C_TYPE_DWORD, false);

			if (rc < 0) {
				CAM_EXT_ERR(CAM_EXT_EEPROM,"read 0x%04x failed, retry:%d", addr, i+1);
			} else {
				return rc;
			}
		} else {
			rc = cam_ext_io_dev_read(e_ctrl->io_master_info.cci_client,
						(uint32_t)addr,
						(uint32_t *)data,
						CAMERA_SENSOR_I2C_TYPE_WORD, CAMERA_SENSOR_I2C_TYPE_DWORD, false);

			if (rc < 0) {
				CAM_EXT_ERR(CAM_EXT_EEPROM,"read 0x%04x failed, retry:%d", addr, i+1);
			} else {
				return rc;
			}
		}
	}
	return rc;
}

void EEPROM_IORead32A(struct cam_eeprom_ctrl_t *e_ctrl, uint32_t IOadrs, uint32_t *IOdata ) {
	EEPROM_RamWrite32A(e_ctrl, CMD_IO_ADR_ACCESS, IOadrs ) ;
	EEPROM_RamRead32A (e_ctrl, CMD_IO_DAT_ACCESS, IOdata ) ;
}

//********************************************************************************
// Function Name 	: IOWrite32A
//********************************************************************************
void EEPROM_IOWrite32A(struct cam_eeprom_ctrl_t *e_ctrl, uint32_t IOadrs, uint32_t IOdata) {
	EEPROM_RamWrite32A(e_ctrl, CMD_IO_ADR_ACCESS, IOadrs ) ;
	EEPROM_RamWrite32A(e_ctrl, CMD_IO_DAT_ACCESS, IOdata ) ;
}

uint8_t	EEPROM_FlashMultiRead(struct cam_eeprom_ctrl_t *e_ctrl,
	uint8_t SelMat, uint32_t UlAddress, uint32_t *PulData, uint8_t UcLength) {
	uint8_t	i	 ;

	if (SelMat != USER_MAT && SelMat != INF_MAT0 && SelMat != INF_MAT1 && SelMat != INF_MAT2) {
		return 10;
	}

	if( UlAddress > 0x000003FFF ) {
		return 9;
	}

	EEPROM_IOWrite32A(e_ctrl, 0xE07008 , 0x00000000 | (uint32_t)(UcLength-1) );
	EEPROM_IOWrite32A(e_ctrl, 0xE0700C , ((uint32_t)SelMat << 16) | ( UlAddress & 0x00003FFF ) );

	EEPROM_IOWrite32A(e_ctrl, 0xE0701C , 0x00000000);
	EEPROM_IOWrite32A(e_ctrl, 0xE07010 , 0x00000001 );
	for( i=0 ; i < UcLength ; i++ ) {
		EEPROM_IORead32A(e_ctrl, 0xE07000 , &PulData[i] ) ;
	}

	EEPROM_IOWrite32A(e_ctrl, 0xE0701C , 0x00000002);
	return( 0 ) ;
}

int oplus_cam_eeprom_read_memory(struct cam_eeprom_ctrl_t *e_ctrl,
	struct cam_eeprom_memory_map_t    *emap, int j, uint8_t *memptr) {
	int                                rc = 0;
	int                                i,m,size,read_size;
	uint32_t                           data[32]={0};

	if(j>0) {
		size=emap[j-1].mem.valid_size;
	} else {
		size=0;
	}

	for(i=0;i<((emap[j].mem.valid_size/4)/32+1);i++) {
		if((i==(emap[j].mem.valid_size/4)/32)&&(((emap[j].mem.valid_size/4)%32)!=0)) {
			read_size=((emap[j].mem.valid_size/4)%32);
		} else if((i==(emap[j].mem.valid_size/4)/32)&&(((emap[j].mem.valid_size/4)%32)==0)) {
			break;
		} else {
			read_size = 32;
		}

		rc = EEPROM_FlashMultiRead(e_ctrl,USER_MAT,emap[j].mem.addr+i*32,data,read_size);
		if(rc!=0) {
			CAM_EXT_ERR(CAM_EXT_EEPROM,"read failed rc=%d ",rc);
			return rc;
		} else {
			for(m=0;m<read_size;m++) {
				memptr[size+i*4*32+m*4]=(data[m]&0xff);
				memptr[size+i*4*32+m*4+1]=((data[m]>>8)&0xff);
				memptr[size+i*4*32+m*4+2]=((data[m]>>16)&0xff);
				memptr[size+i*4*32+m*4+3]=(data[m]>>24);
				total_size=total_size+4;
			}
		}
	}

	return rc;
}

#define WRITE_EEPROM_MAX_LENGTH 64

enum eeprom_transfer {
	EEPROM_COMMON,
	EEPROM_FM24,
	EEPROM_SEM1217,
};

static int eeprom_write_pages(struct cam_sensor_cci_client *client,
			      const struct cam_write_eeprom_t *request,
			      enum eeprom_transfer mode)
{
	struct cam_sensor_i2c_reg_array regs[WRITE_EEPROM_MAX_LENGTH] = {};
	struct cam_sensor_i2c_reg_setting tx = {
		.reg_setting = regs,
		.addr_type = CAMERA_SENSOR_I2C_TYPE_WORD,
		.data_type = CAMERA_SENSOR_I2C_TYPE_BYTE,
		.delay = mode == EEPROM_COMMON ? WRITE_DATA_DELAY : 10,
	};
	u32 size = request->calibDataSize;
	u32 base = request->baseAddr;
	u32 offset = 0;
	int rc;

	if (mode == EEPROM_SEM1217) {
		base += WRITE_SEM1217_EEPROM_BASE_ADDRESS;
		size = round_up(size, WRITE_SEM1217_EEPROM_MAX_LENGTH);
	}

	while (offset < size) {
		u32 addr = base + offset;
		u32 count = min_t(u32, size - offset, ARRAY_SIZE(regs));
		u32 j;

		if (mode == EEPROM_COMMON) {
			u32 page = request->writelen ?: WRITE_EEPROM_MAX_LENGTH;

			count = min(count, page - addr % page);
		}

		for (j = 0; j < count; j++) {
			regs[j].reg_addr = mode == EEPROM_COMMON ? addr + j : addr;
			regs[j].reg_data = offset + j < request->calibDataSize ?
				request->calibData[offset + j] : 0xff;
		}
		tx.size = count;
		rc = cam_ext_cci_i2c_write_continuous_table(client, &tx, 1);
		if (rc)
			return rc;
		offset += count;
		if (mode == EEPROM_COMMON)
			msleep(10);
	}

	return 0;
}

static int fm24_write_protect(struct cam_sensor_cci_client *client, bool enable,
			      bool *restore_needed)
{
	struct cam_sensor_i2c_reg_setting tx = {
		.reg_setting = fm24pc256e_write_cc_enable_setting,
		.size = 1,
		.addr_type = CAMERA_SENSOR_I2C_TYPE_BYTE,
		.data_type = CAMERA_SENSOR_I2C_TYPE_BYTE,
		.delay = enable ? 10 : 0,
	};
	int rc;

	client->sid = 0xB2 >> 1;
	rc = cam_ext_cci_i2c_write_continuous_table(client, &tx, 1);
	if (rc)
		return rc;

	msleep(50);
	if (!enable)
		*restore_needed = true;
	tx.reg_setting = enable ? fm24pc256e_wp_enable_setting :
				  fm24pc256e_wp_disable_setting;
	tx.addr_type = CAMERA_SENSOR_I2C_TYPE_WORD;
	return cam_ext_cci_i2c_write_continuous_table(client, &tx, 1);
}

int32_t EEPROM_Fm24c256eWrite(struct cam_eeprom_ctrl_t *e_ctrl,
			     struct cam_write_eeprom_t *request)
{
	struct cam_sensor_cci_client *client = e_ctrl->io_master_info.cci_client;
	u16 original_sid = client->sid;
	bool restore_needed = false;
	int rc, restore;

	rc = fm24_write_protect(client, false, &restore_needed);
	if (!rc) {
		msleep(15);
		client->sid = 0xA2 >> 1;
		rc = eeprom_write_pages(client, request, EEPROM_FM24);
	}
	restore = restore_needed ? fm24_write_protect(client, true, NULL) : 0;
	client->sid = original_sid;
	if (restore)
		CAM_EXT_ERR(CAM_EXT_EEPROM, "FM24 protection restore failed: %d", restore);
	return rc ?: restore;
}

static int eeprom_set_protection(struct cam_sensor_cci_client *client,
				 const struct cam_write_eeprom_t *request,
				 bool sem1217, bool enable, bool *restore_needed)
{
	struct cam_sensor_i2c_reg_array reg = {};
	struct cam_sensor_i2c_reg_setting tx = {
		.reg_setting = &reg,
		.size = 1,
		.addr_type = CAMERA_SENSOR_I2C_TYPE_WORD,
		.data_type = CAMERA_SENSOR_I2C_TYPE_BYTE,
		.delay = sem1217 ? 0 : WRITE_DATA_DELAY,
	};
	u32 value;
	int rc;

	if (sem1217) {
		reg.reg_addr = 0x4E04;
		reg.reg_data = enable ? 0 : 0x23016745;
		tx.data_type = CAMERA_SENSOR_I2C_TYPE_DWORD;
	} else {
		reg.reg_addr = request->WRPaddr;
		reg.reg_data = enable ? request->OpenWRP : request->CloseWRP;
	}

	rc = cam_ext_io_dev_read(client, reg.reg_addr, &value, tx.addr_type,
				  tx.data_type, false);
	if (rc)
		return rc;
	if (!enable)
		*restore_needed = true;
	if (value == reg.reg_data)
		return 0;
	rc = cam_ext_io_dev_write(client, &tx);
	if (!rc && !enable)
		msleep(30);
	return rc;
}

static int eeprom_program(struct cam_sensor_cci_client *client,
			  const struct cam_write_eeprom_t *request,
			  enum eeprom_transfer mode)
{
	bool sem1217 = mode == EEPROM_SEM1217;
	bool restore_needed = false;
	int rc, restore;

	if (request->isWRP != 1)
		return eeprom_write_pages(client, request, mode);

	rc = eeprom_set_protection(client, request, sem1217, false, &restore_needed);
	if (!restore_needed)
		return rc;
	if (!rc)
		rc = eeprom_write_pages(client, request, mode);
	restore = eeprom_set_protection(client, request, sem1217, true, NULL);
	if (restore)
		CAM_EXT_ERR(CAM_EXT_EEPROM, "EEPROM protection restore failed: %d", restore);
	return rc ?: restore;
}

static int32_t EEPROM_Sem1217sWrite(struct cam_eeprom_ctrl_t *e_ctrl,
				    struct cam_write_eeprom_t *request)
{
	struct cam_sensor_cci_client *client = e_ctrl->io_master_info.cci_client;
	struct cam_sensor_i2c_reg_array reg = {};
	struct cam_sensor_i2c_reg_setting tx = {
		.reg_setting = &reg,
		.size = 1,
		.addr_type = CAMERA_SENSOR_I2C_TYPE_WORD,
		.data_type = CAMERA_SENSOR_I2C_TYPE_BYTE,
	};
	u32 length = round_up(request->calibDataSize, WRITE_SEM1217_EEPROM_MAX_LENGTH);
	int rc;

	if (request->baseAddr > U16_MAX - WRITE_SEM1217_EEPROM_BASE_ADDRESS - (length - 1))
		return -EINVAL;

	if (request->isWRP == 1) {
		rc = cam_ext_io_dev_write(client, &tx);
		if (rc)
			return rc;
		reg.reg_addr = 0x0200;
		rc = cam_ext_io_dev_write(client, &tx);
		if (rc)
			return rc;
	}
	return eeprom_program(client, request, EEPROM_SEM1217);
}

int32_t EEPROM_CommonWrite(struct cam_eeprom_ctrl_t *e_ctrl,
			   struct cam_write_eeprom_t *request)
{
	if (request->isWRP == 1 && request->WRPaddr > U16_MAX)
		return -EINVAL;

	return eeprom_program(e_ctrl->io_master_info.cci_client, request, EEPROM_COMMON);
}

static int32_t cam_eeprom_write_data(struct cam_eeprom_ctrl_t *e_ctrl,
				     struct cam_control *cmd)
{
	struct cam_write_eeprom_t *request;
	int rc;

	request = memdup_user(u64_to_user_ptr(cmd->handle), sizeof(*request));
	if (IS_ERR(request))
		return PTR_ERR(request);

	request->eepromName[sizeof(request->eepromName) - 1] = '\0';
	if (!request->calibDataSize ||
	    request->calibDataSize > sizeof(request->calibData) ||
	    request->baseAddr > U16_MAX - (request->calibDataSize - 1)) {
		rc = -EINVAL;
		goto out;
	}

	switch (e_ctrl->eeprom_function) {
	case EEPROM_FUNCTION_IMX766_FM24C256E:
		rc = EEPROM_Fm24c256eWrite(e_ctrl, request);
		break;
	case EEPROM_FUNCTION_OV64B40_SEM1217S:
		rc = EEPROM_Sem1217sWrite(e_ctrl, request);
		break;
	default:
		rc = EEPROM_CommonWrite(e_ctrl, request);
		break;
	}
out:
	kfree(request);
	return rc;
}

static int32_t cam_eeprom_check_data(struct cam_eeprom_ctrl_t *e_ctrl,
				     struct cam_control *cmd)
{
	struct check_eeprom_data_t request;
	void __user *arg = u64_to_user_ptr(cmd->handle);
	u32 value, i;
	int rc;

	if (copy_from_user(&request, arg, sizeof(request)))
		return -EFAULT;
	if (!request.checkDataSize || request.checkDataSize > CALIB_DATA_LENGTH ||
	    request.startAddr > U16_MAX - (request.checkDataSize - 1) * WRITE_DATA_MAX_LENGTH)
		return -EINVAL;

	request.eepromData_checksum = 0;
	for (i = 0; i < request.checkDataSize; i++) {
		rc = cam_ext_io_dev_read(e_ctrl->io_master_info.cci_client,
					 request.startAddr + i * WRITE_DATA_MAX_LENGTH,
					 &value, CAMERA_SENSOR_I2C_TYPE_WORD,
					 CAMERA_SENSOR_I2C_TYPE_BYTE, false);
		if (rc)
			return rc;
		request.eepromData_checksum += value;
	}

	return copy_to_user(arg, &request, sizeof(request)) ? -EFAULT : 0;
}

void cam_eeprom_parse_dt_oem(struct cam_eeprom_ctrl_t *e_ctrl) {
	int id = 0;
	int ret = 0;
	struct cam_hw_soc_info         *soc_info = &e_ctrl->soc_info;
	struct device_node             *of_node = NULL;

	if (!soc_info->dev) {
		CAM_EXT_ERR(CAM_EXT_OIS, "Dev is NULL");
		return;
	}

	of_node = soc_info->dev->of_node;

	ret = of_property_read_u32(of_node, "actuator_ois_eeprom_merge", &id);
	if (ret) {
		e_ctrl->actuator_ois_eeprom_merge_flag = 0;
		CAM_EXT_DBG(CAM_EXT_OIS, "get actuator_ois_eeprom_merge_flag failed rc:%d, default %d", ret, e_ctrl->actuator_ois_eeprom_merge_flag);
	} else {
		e_ctrl->actuator_ois_eeprom_merge_flag = (uint8_t)id;
		CAM_EXT_INFO(CAM_EXT_OIS, "read actuator_ois_eeprom_merge_flag success, value:%d", e_ctrl->actuator_ois_eeprom_merge_flag);

		e_ctrl->actuator_ois_eeprom_merge_mutex = &actuator_ois_eeprom_shared_mutex;
	}

	ret = of_property_read_u32(of_node, "eeprom_function", &id);
	if (ret) {
		e_ctrl->eeprom_function = 0;
		CAM_EXT_DBG(CAM_EXT_EEPROM, "get eeprom_function failed rc:%d, default %d", ret, e_ctrl->eeprom_function);
	} else {
		e_ctrl->eeprom_function = (uint8_t)id;
		CAM_EXT_INFO(CAM_EXT_EEPROM, "read eeprom_function success, value:%d", e_ctrl->eeprom_function);
	}
}

static long cam_eeprom_ioctl(struct v4l2_subdev *sd, unsigned int cmd, void *arg)
{
	struct cam_eeprom_ctrl_t *e_ctrl = v4l2_get_subdevdata(sd);
	struct cam_control *control = arg;
	int rc;

	if (cmd != VIDIOC_CAM_CONTROL)
		return g_eeprom_core_ops.ioctl(sd, cmd, arg);
	if (!e_ctrl || !control || control->handle_type != CAM_HANDLE_USER_POINTER)
		return -EINVAL;

	switch (control->op_code) {
	case CAM_WRITE_CALIBRATION_DATA:
	case CAM_WRITE_AE_SYNC_DATA:
	case CAM_CHECK_CALIBRATION_DATA: {
		guard(mutex)(&e_ctrl->eeprom_mutex);
		if (e_ctrl->io_master_info.master_type != CCI_MASTER ||
		    !e_ctrl->io_master_info.cci_client)
			return -ENODEV;

		if (e_ctrl->actuator_ois_eeprom_merge_flag)
			mutex_lock(e_ctrl->actuator_ois_eeprom_merge_mutex);
		if (control->op_code == CAM_CHECK_CALIBRATION_DATA)
			rc = cam_eeprom_check_data(e_ctrl, control);
		else
			rc = cam_eeprom_write_data(e_ctrl, control);
		if (e_ctrl->actuator_ois_eeprom_merge_flag)
			mutex_unlock(e_ctrl->actuator_ois_eeprom_merge_mutex);
		return rc;
	}
	case CAM_QUERY_CAP: {
		guard(mutex)(&e_ctrl->eeprom_mutex);
		cam_eeprom_init(e_ctrl);
		break;
	}
	}

	return g_eeprom_core_ops.ioctl(sd, cmd, arg);
}

void cam_eeprom_register(void) {
	CAM_EXT_INFO(CAM_EXT_EEPROM, "cam_actuator_register E");

	g_eeprom_core_ops.ioctl = cam_eeprom_subdev_core_ops.ioctl;
	cam_eeprom_subdev_core_ops.ioctl = cam_eeprom_ioctl;

}

void cam_eeprom_init(struct cam_eeprom_ctrl_t *e_ctrl)
{
	CAM_EXT_INFO(CAM_EXT_EEPROM, "cam_actuator_init E");

	if (!e_ctrl) {
		CAM_EXT_INFO(CAM_EXT_EEPROM, "a_ctrl ptr is NULL");
		return;
	}

	cam_eeprom_parse_dt_oem(e_ctrl);


	CAM_EXT_INFO(CAM_EXT_EEPROM, "cam_actuator_init X");

}

