/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef _OPLUS_TRACKPOINT_REPORT_
#define _OPLUS_TRACKPOINT_REPORT_

/* No-op stubs for generic AOSP (ColorOS telemetry disabled) */
#define TRACKPOINT_TYPE_INFO		1
#define TRACKPOINT_TYPE_EXCEPTION	2
#define DRM_TRACKPOINT_EVENTID		12002
#define GPU_TRACKPOINT_EVENTID		12005
#define MESSAGE_MAX_SIZE		512
#define FUNC_LINE_MAX_SIZE		128

enum OPLUS_TRACKPOINT_REPORT_ID {
	OPLUS_DISP_Q_ERROR_CMD_TRANS_FAIL = 401,
	OPLUS_DISP_Q_ERROR_POWER_CHECK_FAIL = 406,
	OPLUS_DISP_Q_ERROR_DCDC_CHECK_FAIL = 407,
	OPLUS_DISP_Q_ERROR_ESD_CHECK_FAIL = 408,
	OPLUS_DISP_Q_ERROR_FENCE_TIMEOUT = 413,
	OPLUS_DISP_Q_ERROR_DMA_IRQ_TRIGGER_FAIL = 416,
	OPLUS_DISP_Q_ERROR_PTR_TIMEOUT = 418,
	OPLUS_DISP_Q_ERROR_UNDERRUN = 422,
	OPLUS_DISP_Q_ERROR_CTRL_HW = 424,
	OPLUS_DISP_Q_ERROR_PHY_HW = 425,
	OPLUS_DISP_Q_INFO_DYN_MIPI = 426,
	OPLUS_DISP_Q_INFO_DYN_MIPI_INVALID = 427,
	OPLUS_DISP_Q_INFO_DYN_OSC = 428,
	OPLUS_DISP_Q_INFO_DYN_OSC_INVALID = 429,
	OPLUS_DISP_Q_ERROR_PCD_CHECK_FAIL = 432,
	OPLUS_DISP_Q_ERROR_LVD_CHECK_FAIL = 433,
	OPLUS_DISP_Q_INFO_TEST = 499,
	OPLUS_DISP_TRACKPOINT_MAX,
};

struct trackpoint {
	int type;
	int event_id;
	int sub_event_id;
	char message[MESSAGE_MAX_SIZE];
	char func_line[FUNC_LINE_MAX_SIZE];
};

static inline int trackpoint_report(struct trackpoint *tp)
{
	return 0;
}

#define display_info_trackpoint_report(fmt, ...)	do {} while (0)
#define display_exception_trackpoint_report(fmt, ...)	do {} while (0)
#define gpu_info_trackpoint_report(fmt, ...)		do {} while (0)
#define gpu_exception_trackpoint_report(fmt, ...)	do {} while (0)

#endif /* _OPLUS_TRACKPOINT_REPORT_ */
