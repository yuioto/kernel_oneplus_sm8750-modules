// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2019-2021, The Linux Foundation. All rights reserved.
 * Copyright (c) 2022-2024 Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/slab.h>
#include <linux/wait.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/sched.h>
#include <linux/delay.h>
#include <linux/jiffies.h>
#include <linux/of.h>
#include <linux/of_platform.h>
#include <ipc/gpr-lite.h>
#include <soc/snd_event.h>
#include <dsp/audio_prm.h>
#include <dsp/spf-core.h>
#include <dsp/audio_notifier.h>
#include "audio-gpr.h"

#if IS_ENABLED(CONFIG_OPLUS_FEATURE_MM_FEEDBACK)
#include "feedback/oplus_audio_kernel_fb.h"
#endif

#define TIMEOUT_MS 200
#define MAX_RETRY_COUNT 3
#define APM_READY_WAIT_DURATION 2
#define PRM_ERROR_FB_COUNT 3
#define PRM_ERROR_FB_LIMIT_MS 3000

static DEFINE_MUTEX(prm_lock);
static struct audio_gpr_xfer prm_xfer = AUDIO_GPR_XFER_INIT(prm_xfer);
static struct gpr_device *prm_dev;
static bool prm_bound;
static bool adsp_up;
static bool apm_ready;
static u32 sleep_api;
static int lpi_logging;

static int audio_prm_callback(struct gpr_device *adev, void *data)
{
	const struct gpr_hdr *hdr = data;
	const u32 *payload = GPR_PKT_GET_PAYLOAD(u32, data);
	u32 cmd;
	int status;

	if (GPR_PKT_GET_PAYLOAD_BYTE_SIZE(hdr->header) < 2 * sizeof(*payload))
		return -EINVAL;
	status = payload[1] ? -EINVAL : 0;

	switch (hdr->opcode) {
	case GPR_IBASIC_RSP_RESULT:
		cmd = payload[0];
		break;
	case PRM_CMD_RSP_REQUEST_HW_RSC:
		cmd = PRM_CMD_REQUEST_HW_RSC;
		break;
	case PRM_CMD_RSP_RELEASE_HW_RSC:
		cmd = PRM_CMD_RELEASE_HW_RSC;
		break;
	default:
		return 0;
	}
	audio_gpr_reply(&prm_xfer, hdr, cmd, payload[0], status);
	return 0;
}

static int prm_send(u32 param, bool enable, const void *request, size_t size)
{
	struct gpr_pkt *pkt __free(kfree) = NULL;
	apm_module_param_data_t *module;
	apm_cmd_header_t *header;
	int ret, retry;

	lockdep_assert_held(&prm_lock);
	if (!prm_dev)
		return -ENODEV;
	if (!adsp_up || gpr_get_q6_state() != GPR_SUBSYS_LOADED)
		return -ENETRESET;

	for (retry = 0; !apm_ready; retry++) {
		apm_ready = spf_core_is_apm_ready(0);
		if (apm_ready)
			break;
		if (gpr_get_q6_state() != GPR_SUBSYS_LOADED)
			return -ENETRESET;
		if (retry == MAX_RETRY_COUNT)
			return -EAGAIN;
		msleep(APM_READY_WAIT_DURATION);
	}

	pkt = kzalloc(GPR_HDR_SIZE + size, GFP_KERNEL);
	if (!pkt)
		return -ENOMEM;
	pkt->hdr.header = GPR_SET_FIELD(GPR_PKT_VERSION, GPR_PKT_VER) |
			  GPR_SET_FIELD(GPR_PKT_HEADER_SIZE, GPR_PKT_HEADER_WORD_SIZE_V) |
			  GPR_SET_FIELD(GPR_PKT_PACKET_SIZE, GPR_HDR_SIZE + size);
	pkt->hdr.src_port = GPR_SVC_ASM;
	pkt->hdr.dst_port = PRM_MODULE_INSTANCE_ID;
	pkt->hdr.dst_domain_id = GPR_IDS_DOMAIN_ID_ADSP_V;
	pkt->hdr.src_domain_id = GPR_IDS_DOMAIN_ID_APPS_V;
	pkt->hdr.opcode = enable ? PRM_CMD_REQUEST_HW_RSC : PRM_CMD_RELEASE_HW_RSC;

	memcpy(pkt->payload, request, size);
	header = (void *)pkt->payload;
	header->payload_size = size - sizeof(*header);
	module = (void *)(header + 1);
	module->module_instance_id = PRM_MODULE_INSTANCE_ID;
	module->param_id = param;
	module->param_size = header->payload_size - sizeof(*module);

	ret = audio_gpr_send(&prm_xfer, prm_dev, pkt, param, msecs_to_jiffies(TIMEOUT_MS));
	if (ret == -ETIMEDOUT || ret == -ENETRESET)
		apm_ready = false;
#if IS_ENABLED(CONFIG_OPLUS_FEATURE_MM_FEEDBACK)
	ratelimited_count_limit_fb(ret < 0 && gpr_get_q6_state() == GPR_SUBSYS_LOADED,
		PRM_ERROR_FB_COUNT, PRM_ERROR_FB_LIMIT_MS,
		"payload@@audio_prm:DSP request failed,ret=%d", ret);
#endif
	return ret;
}

void audio_prm_set_lpi_logging_status(int lpi_pcm_logging_enable)
{
	WRITE_ONCE(lpi_logging, lpi_pcm_logging_enable);
}
EXPORT_SYMBOL(audio_prm_set_lpi_logging_status);

int audio_prm_set_lpass_hw_core_req(struct clk_cfg *cfg, uint32_t hw_core_id, uint8_t enable)
{
	prm_cmd_request_hw_core_t core = { .hw_core_id = hw_core_id };

	guard(mutex)(&prm_lock);
	if (hw_core_id == HW_CORE_ID_LPASS && sleep_api) {
		struct prm_cpu_lpr_request_t lpr = { .lpr_state = LPR_CPU_SS_SLEEP_DISABLED };

		return prm_send(PARAM_ID_RSC_CPU_LPR, enable, &lpr, sizeof(lpr));
	}
	return prm_send(PARAM_ID_RSC_HW_CORE, enable, &core, sizeof(core));
}
EXPORT_SYMBOL(audio_prm_set_lpass_hw_core_req);

int audio_prm_set_lpass_clk_cfg(struct clk_cfg *clk, uint8_t enable)
{
	prm_cmd_request_rsc_t req = {};
	audio_hw_clk_cfg_t *cfg = &req.clock_ids_t[0];

	if (!clk)
		return -EINVAL;

	guard(mutex)(&prm_lock);
	if (!enable) {
		prm_cmd_release_rsc_t rel = {};

		rel.num_clk_id_t.num_clock_id = MAX_AUD_HW_CLK_NUM_REQ;
		rel.clock_ids_t[0].clock_id = clk->clk_id;
		return prm_send(PARAM_ID_RSC_AUDIO_HW_CLK, false, &rel, sizeof(rel));
	}

	req.num_clk_id_t.num_clock_id = MAX_AUD_HW_CLK_NUM_REQ;
	cfg->clock_id = clk->clk_id;
	cfg->clock_freq = clk->clk_freq_in_hz;
	cfg->clock_attri = clk->clk_attri;
	cfg->clock_root = clk->clk_root;
	if (READ_ONCE(lpi_logging) &&
	    (clk->clk_id == CLOCK_ID_TX_CORE_MCLK || clk->clk_id == CLOCK_ID_WSA_CORE_TX_MCLK ||
	     clk->clk_id == CLOCK_ID_WSA2_CORE_TX_MCLK || clk->clk_id == CLOCK_ID_RX_CORE_TX_MCLK))
		cfg->clock_root = CLOCK_ROOT_SRC_RCO;

	return prm_send(PARAM_ID_RSC_AUDIO_HW_CLK, true, &req, sizeof(req));
}
EXPORT_SYMBOL(audio_prm_set_lpass_clk_cfg);

int audio_prm_set_cdc_earpa_duty_cycling_req(struct prm_earpa_hw_intf_config *earpa_config,
					    uint32_t enable)
{
	prm_cmd_request_cdc_duty_cycling_t prm_rsc_request_reg_info = {};

	if (!earpa_config)
		return -EINVAL;
	prm_rsc_request_reg_info.hw_codec_reg_info_t.num_reg_info_t = MAX_EARPA_REG;
	/* Setting up DIGITAL Mute register value */
	prm_rsc_request_reg_info.hw_codec_reg_info_t.hw_codec_reg[0].hw_codec_reg_id =
							HW_CODEC_DIG_REG_ID_MUTE_CTRL;
	prm_rsc_request_reg_info.hw_codec_reg_info_t.hw_codec_reg[0].hw_codec_reg_addr_msw = 0;
	prm_rsc_request_reg_info.hw_codec_reg_info_t.hw_codec_reg[0].hw_codec_reg_addr_lsw =
			earpa_config->ear_pa_hw_reg_cfg.lpass_cdc_rx0_rx_path_ctl_phy_addr;

	prm_rsc_request_reg_info.hw_codec_reg_info_t.hw_codec_reg[0].num_ops =
							MAX_EARPA_CDC_DUTY_CYC_OPERATION;
	prm_rsc_request_reg_info.hw_codec_reg_info_t.hw_codec_reg[0].hw_codec_op[0].hw_codec_op_id =
								HW_CODEC_OP_DIG_MUTE_ENABLE;
	prm_rsc_request_reg_info.hw_codec_reg_info_t.hw_codec_reg[0].hw_codec_op[0].hw_codec_op_value =
								DIG_MUTE_ENABLE;
	prm_rsc_request_reg_info.hw_codec_reg_info_t.hw_codec_reg[0].hw_codec_op[1].hw_codec_op_id =
								HW_CODEC_OP_DIG_MUTE_DISABLE;
	prm_rsc_request_reg_info.hw_codec_reg_info_t.hw_codec_reg[0].hw_codec_op[1].hw_codec_op_value =
								DIG_MUTE_DISABLE;
	/* Setting up LPASS_PA_REG Values */
	prm_rsc_request_reg_info.hw_codec_reg_info_t.hw_codec_reg[1].hw_codec_reg_id =
						HW_CODEC_ANALOG_REG_ID_CMD_FIFO_WRITE;
	prm_rsc_request_reg_info.hw_codec_reg_info_t.hw_codec_reg[1].hw_codec_reg_addr_msw = 0;
	prm_rsc_request_reg_info.hw_codec_reg_info_t.hw_codec_reg[1].hw_codec_reg_addr_lsw =
					earpa_config->ear_pa_hw_reg_cfg.lpass_wr_fifo_reg_phy_addr;

	prm_rsc_request_reg_info.hw_codec_reg_info_t.hw_codec_reg[1].num_ops =
							MAX_EARPA_CDC_DUTY_CYC_OPERATION;
	prm_rsc_request_reg_info.hw_codec_reg_info_t.hw_codec_reg[1].hw_codec_op[0].hw_codec_op_id =
							HW_CODEC_OP_ANA_PGA_ENABLE;
	prm_rsc_request_reg_info.hw_codec_reg_info_t.hw_codec_reg[1].hw_codec_op[0].hw_codec_op_value =
					earpa_config->ear_pa_pkd_cfg.ear_pa_enable_pkd_reg_addr;
	prm_rsc_request_reg_info.hw_codec_reg_info_t.hw_codec_reg[1].hw_codec_op[1].hw_codec_op_id =
							HW_CODEC_OP_ANA_PGA_DISABLE;
	prm_rsc_request_reg_info.hw_codec_reg_info_t.hw_codec_reg[1].hw_codec_op[1].hw_codec_op_value =
					earpa_config->ear_pa_pkd_cfg.ear_pa_disable_pkd_reg_addr;

	guard(mutex)(&prm_lock);
	return prm_send(PARAM_ID_RSC_HW_CODEC_REG_INFO, enable, &prm_rsc_request_reg_info,
			sizeof(prm_rsc_request_reg_info));
}
EXPORT_SYMBOL(audio_prm_set_cdc_earpa_duty_cycling_req);

int audio_prm_set_vote_against_sleep(uint8_t enable)
{
	return audio_prm_set_lpass_hw_core_req(NULL, HW_CORE_ID_LPASS, enable);
}
EXPORT_SYMBOL(audio_prm_set_vote_against_sleep);

static int audio_prm_service_cb(struct notifier_block *this,
				unsigned long opcode, void *data)
{
	if (opcode == AUDIO_NOTIFIER_SERVICE_DOWN)
		audio_gpr_abort(&prm_xfer);
	else if (opcode != AUDIO_NOTIFIER_SERVICE_UP)
		return NOTIFY_OK;

	guard(mutex)(&prm_lock);
	adsp_up = opcode == AUDIO_NOTIFIER_SERVICE_UP;
	if (!adsp_up)
		apm_ready = false;
	return NOTIFY_OK;
}

static struct notifier_block service_nb = {
	.notifier_call = audio_prm_service_cb,
	/* Update availability before GPR starts the sound-event callbacks. */
	.priority = 1,
};

static int audio_prm_probe(struct gpr_device *adev)
{
	u32 supported = 0;
	int ret;

	if (!audio_notifier_probe_status())
		return -EPROBE_DEFER;

	of_property_read_u32(adev->dev.of_node, "qcom,sleep-api-supported", &supported);
	scoped_guard(mutex, &prm_lock) {
		if (prm_bound)
			return -EBUSY;
		prm_bound = true;
		apm_ready = false;
		/* PDR replays the current state synchronously. SSR may not. */
		adsp_up = true;
		sleep_api = supported;
	}

	ret = audio_notifier_register("audio_prm", AUDIO_NOTIFIER_ADSP_DOMAIN, &service_nb);
	guard(mutex)(&prm_lock);
	if (ret) {
		prm_bound = false;
		adsp_up = false;
		return ret;
	}
	prm_dev = adev;
	return 0;
}

static int audio_prm_remove(struct gpr_device *adev)
{
	audio_gpr_abort(&prm_xfer);
	scoped_guard(mutex, &prm_lock) {
		prm_dev = NULL;
		apm_ready = false;
	}
	audio_notifier_deregister("audio_prm");
	guard(mutex)(&prm_lock);
	adsp_up = false;
	prm_bound = false;
	return 0;
}

static const struct of_device_id audio_prm_device_id[]  = {
	{ .compatible = "qcom,audio_prm" },
	{},
};
MODULE_DEVICE_TABLE(of, audio_prm_device_id);

static struct gpr_driver qcom_audio_prm_driver = {
	.probe = audio_prm_probe,
	.remove = audio_prm_remove,
	.callback = audio_prm_callback,
	.driver = {
		.name = "qcom-audio_prm",
		.of_match_table = of_match_ptr(audio_prm_device_id),
	},
};

module_gpr_driver(qcom_audio_prm_driver);
MODULE_DESCRIPTION("audio prm");
MODULE_LICENSE("GPL v2");
