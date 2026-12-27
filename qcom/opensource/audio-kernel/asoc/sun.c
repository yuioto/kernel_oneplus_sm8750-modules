// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2016-2021, The Linux Foundation. All rights reserved.
 * Copyright (c) Qualcomm Technologies, Inc. and/or its subsidiaries.
 */

#include <linux/clk.h>
#include <linux/delay.h>
#include <linux/gpio.h>
#include <linux/of_gpio.h>
#include <linux/platform_device.h>
#include <linux/slab.h>
#include <linux/io.h>
#include <linux/module.h>
#include <linux/input.h>
#include <soc/qcom/socinfo.h>
#include <linux/of_device.h>
#include <linux/soc/qcom/fsa4480-i2c.h>
#if IS_ENABLED(CONFIG_QCOM_WCD_USBSS_I2C)
#include <linux/soc/qcom/wcd939x-i2c.h>
#endif
#include <linux/pm_qos.h>
#include <sound/control.h>
#include <sound/core.h>
#include <sound/soc.h>
#include <sound/soc-dapm.h>
#include <sound/pcm.h>
#include <sound/pcm_params.h>
#include <sound/info.h>
#include <soc/snd_event.h>
#include <dsp/audio_prm.h>
#include <soc/swr-common.h>
#include <soc/soundwire.h>
#include "device_event.h"
#include "asoc/msm-cdc-pinctrl.h"
#include "asoc/wcd-mbhc-v2.h"
#include "codecs/wcd939x/wcd939x-mbhc.h"
#include "codecs/wcd9378/wcd9378-mbhc.h"
#include "codecs/wsa884x/wsa884x.h"
#include "codecs/wsa883x/wsa883x.h"
#include "codecs/wcd939x/wcd939x.h"
#include "codecs/wcd9378/wcd9378.h"
#include "codecs/lpass-cdc/lpass-cdc.h"
#include <bindings/audio-codec-port-types.h>
#include "codecs/lpass-cdc/lpass-cdc-wsa-macro.h"
#include "sun-port-config.h"
#include "msm-audio-defs.h"
#include "msm_common.h"
#include "msm_dailink.h"

#ifdef CONFIG_SND_SOC_OPLUS_PA_MANAGER
#include "../oplus/qcom/oplus_speaker_manager/oplus_speaker_manager.h"
#endif /*CONFIG_SND_SOC_OPLUS_PA_MANAGER*/

#ifdef OPLUS_ARCH_EXTENDS
// add for dmic power supply
#include <linux/of_gpio.h>
#include <linux/regulator/consumer.h>
#include <linux/pinctrl/consumer.h>
#endif /* OPLUS_ARCH_EXTENDS */

#ifdef CONFIG_SND_SOC_SIPA
#include "sipa_aux_dev_if.h"
#endif /* CONFIG_SND_SOC_SIPA */

#if IS_ENABLED(CONFIG_OPLUS_FEATURE_MM_FEEDBACK)
#include "feedback/oplus_audio_kernel_fb.h"
#ifdef dev_err
#undef dev_err
#define dev_err dev_err_fb_fatal_delay
#endif
#ifdef dev_err_ratelimited
#undef dev_err_ratelimited
#define dev_err_ratelimited dev_err_ratelimited_fb_delay
#endif
#endif /* CONFIG_OPLUS_FEATURE_MM_FEEDBACK */

#define DRV_NAME "sun-asoc-snd"
#define __CHIPSET__ "SUN "
#define MSM_DAILINK_NAME(name) (__CHIPSET__#name)

#define WCD9XXX_MBHC_DEF_RLOADS     5
#define WCD9XXX_MBHC_DEF_BUTTONS    8
#define CODEC_EXT_CLK_RATE          9600000
#define DEV_NAME_STR_LEN            32
#ifndef OPLUS_ARCH_EXTENDS
/* Modify for headset detect */
#define WCD_MBHC_HS_V_MAX           1600
#else /* OPLUS_ARCH_EXTENDS */
#define WCD_MBHC_HS_V_MAX           1700
#endif /* OPLUS_ARCH_EXTENDS */

#define WCN_CDC_SLIM_RX_CH_MAX 2
#define WCN_CDC_SLIM_TX_CH_MAX 2
#define WCN_CDC_SLIM_TX_CH_MAX_LITO 3

/* Number of WSAs */
#define MONO_SPEAKER    1
#define STEREO_SPEAKER  2
#define QUAD_SPEAKER    4

struct sun_dmic {
	struct mutex lock;
	struct device_node *gpio[4];
	unsigned int users[4];
#ifdef OPLUS_ARCH_EXTENDS
	struct regulator *supply;
	struct pinctrl *pinctrl;
	struct pinctrl_state *on[2];
	struct pinctrl_state *off[2];
	unsigned int bias[2];
	bool powered;
#endif
};

enum {
	WCD937X_DEV_INDEX,
	WCD939X_DEV_INDEX,
	WCD9378_DEV_INDEX,
};

struct msm_asoc_mach_data {
	struct snd_info_entry *codec_root;
	struct msm_common_pdata *common_pdata;
	int usbc_en2_gpio; /* used by gpio driver API */
	struct sun_dmic dmic;
	struct pinctrl *usbc_en2_gpio_p; /* used by pinctrl API */
	bool is_afe_config_done;
	struct device_node *fsa_handle;
	struct device_node *wcd_usbss_handle;
	u32 wsa_max_devs;
	int wcd_disabled;
	int (*get_dev_num)(struct snd_soc_component *);
	int backend_used;
	struct prm_earpa_hw_intf_config upd_config;
	bool dedicated_wsa2; /* used to define how wsa2 slave devices are used */
	int wcd_used;
#ifdef OPLUS_ARCH_EXTENDS
#ifdef CONFIG_SND_SOC_OPLUS_PA_MANAGER
	int pa_manager;
	int rcv_as_l_spk;
#endif /* CONFIG_SND_SOC_OPLUS_PA_MANAGER */
#endif /* OPLUS_ARCH_EXTENDS */
};

#if IS_ENABLED(CONFIG_AUDIO_EXTEND_DRV)
/*Add for oplus extend aduio*/
extern void extend_codec_i2s_be_dailinks(struct device *dev, struct snd_soc_dai_link *dailink, size_t size);
#endif /* CONFIG_AUDIO_EXTEND_DRV */

#ifdef OPLUS_ARCH_EXTENDS
extern void oplus_set_sound_card_init_done(void);
#endif /* CONFIG_AUDIO_EXTEND_DRV */

static void *def_wcd_mbhc_cal(void);

static int msm_rx_tx_codec_init(struct snd_soc_pcm_runtime*);
static int msm_int_wsa_init(struct snd_soc_pcm_runtime*);
static int msm_int_wsa884x_init(struct snd_soc_pcm_runtime*);
static int msm_int_wsa883x_init(struct snd_soc_pcm_runtime*);
static int msm_int_wsa2_init(struct snd_soc_pcm_runtime *);
static int msm_int_wsa884x_2_init(struct snd_soc_pcm_runtime *);
static int msm_int_wsa883x_2_init(struct snd_soc_pcm_runtime *);

/*
 * Need to report LINEIN
 * if R/L channel impedance is larger than 5K ohm
 */
static struct wcd_mbhc_config wcd_mbhc_cfg = {
	.read_fw_bin = false,
	.calibration = NULL,
	.detect_extn_cable = true,
	.mono_stero_detection = false,
	.swap_gnd_mic = NULL,
	.hs_ext_micbias = true,
	.key_code[0] = KEY_MEDIA,
	.key_code[1] = KEY_VOICECOMMAND,
	.key_code[2] = KEY_VOLUMEUP,
	.key_code[3] = KEY_VOLUMEDOWN,
	.key_code[4] = 0,
	.key_code[5] = 0,
	.key_code[6] = 0,
	.key_code[7] = 0,
	.linein_th = 5000,
	.moisture_en = false,
	.mbhc_micbias = MIC_BIAS_2,
	.anc_micbias = MIC_BIAS_2,
	.enable_anc_mic_detect = false,
	.moisture_duty_cycle_en = true,
};

static bool msm_usbc_swap_gnd_mic(struct snd_soc_component *component, bool active)
{
	int ret = 0;
	struct snd_soc_card *card = component->card;
	struct msm_asoc_mach_data *pdata =
				snd_soc_card_get_drvdata(card);

	if (!pdata->wcd_usbss_handle && !pdata->fsa_handle)
		return false;

	if (pdata->fsa_handle) {
		ret = fsa4480_switch_event(pdata->fsa_handle, FSA_MIC_GND_SWAP);
	} else {
#if IS_ENABLED(CONFIG_QCOM_WCD_USBSS_I2C)
		if (wcd_mbhc_cfg.usbss_hsj_connect_enable)
			ret = wcd_usbss_switch_update(WCD_USBSS_GND_MIC_SWAP_HSJ,
							WCD_USBSS_CABLE_CONNECT);
		else if (wcd_mbhc_cfg.enable_usbc_analog)
			ret = wcd_usbss_switch_update(WCD_USBSS_GND_MIC_SWAP_AATC,
							WCD_USBSS_CABLE_CONNECT);
	}
#endif
	if (ret == 0)
		return true;
	else
		return false;
}

static void msm_parse_upd_configuration(struct platform_device *pdev,
					struct msm_asoc_mach_data *pdata)
{
	int ret = 0;
	u32 dt_values[2];

	if (!pdev || !pdata)
		return;

	ret = of_property_read_string(pdev->dev.of_node,
		"qcom,upd_backends_used", &pdata->upd_config.backend_used);
	if (ret) {
		pr_debug("%s:could not find %s entry in dt\n",
			__func__, "qcom,upd_backends_used");
		return;
	}

	ret = of_property_read_u32_array(pdev->dev.of_node,
			"qcom,upd_lpass_reg_addr", dt_values, MAX_EARPA_REG);
	if (ret) {
		pr_debug("%s: could not find %s entry in dt\n",
				__func__, "qcom,upd_lpass_reg_addr");
		return;
	} else {
		pdata->upd_config.ear_pa_hw_reg_cfg.lpass_cdc_rx0_rx_path_ctl_phy_addr =
									dt_values[0];
		pdata->upd_config.ear_pa_hw_reg_cfg.lpass_wr_fifo_reg_phy_addr =
								dt_values[1];
	}

	ret = of_property_read_u32(pdev->dev.of_node,
			"qcom,upd_ear_pa_reg_addr", &pdata->upd_config.ear_pa_pkd_reg_addr);
	if (ret) {
		pr_debug("%s: could not find %s entry in dt\n",
			__func__, "qcom,upd_ear_pa_reg_addr");
	}
}

static void msm_set_upd_config(struct snd_soc_pcm_runtime *rtd)
{
	int val1 = 0, val2 = 0, ret = 0;
	u8  dev_num = 0;
	struct snd_soc_component *component = NULL;
	struct msm_asoc_mach_data *pdata = NULL;
	char wcd_name[20];

	if (!rtd) {
		pr_err_ratelimited("%s: rtd is NULL\n", __func__);
		return;
	}

	pdata = snd_soc_card_get_drvdata(rtd->card);
	if (!pdata) {
		pr_err_ratelimited("%s: pdata is NULL\n", __func__);
		return;
	}

	if (!pdata->upd_config.ear_pa_hw_reg_cfg.lpass_cdc_rx0_rx_path_ctl_phy_addr ||
		!pdata->upd_config.ear_pa_hw_reg_cfg.lpass_wr_fifo_reg_phy_addr ||
                !pdata->upd_config.ear_pa_pkd_reg_addr) {
		pr_err_ratelimited("%s: upd static configuration is not set\n", __func__);
		return;
	}

	if (!strcmp(pdata->upd_config.backend_used, "wsa")) {
		if (pdata->wsa_max_devs > 0) {
			component = snd_soc_rtdcom_lookup(rtd, "wsa-codec.1");
			if (!component) {
				pr_err("%s: %s component is NULL\n", __func__,
					"wsa-codec.1");
				return;
			}
		} else {
			pr_err("%s wsa_max_devs are NULL\n", __func__);
			return;
		}
	} else {
		if (pdata->wcd_used == WCD9378_DEV_INDEX)
			strscpy(wcd_name, WCD9378_DRV_NAME, sizeof(WCD9378_DRV_NAME));
		else
			strscpy(wcd_name, WCD939X_DRV_NAME, sizeof(WCD939X_DRV_NAME));
		component = snd_soc_rtdcom_lookup(rtd, wcd_name);
		if (!component) {
			pr_err("%s component is NULL\n", __func__);
			return;
		}
	}

	if (!strcmp(pdata->upd_config.backend_used, "wsa")) {
		if (strstr(rtd->card->name, "wsa883x"))
			pdata->get_dev_num = wsa883x_codec_get_dev_num;
		else
			pdata->get_dev_num = wsa884x_codec_get_dev_num;
	} else {
		if (pdata->wcd_used == WCD9378_DEV_INDEX) {
			pdata->get_dev_num = wcd9378_codec_get_dev_num;
		} else {
			pdata->get_dev_num = wcd939x_codec_get_dev_num;
		}
	}

	if (!pdata->get_dev_num) {
		pr_err("%s: get_dev_num is NULL\n", __func__);
		return;
	}

	dev_num = pdata->get_dev_num(component);
	if (dev_num < 0 || dev_num > 6) {
		pr_err_ratelimited("%s: invalid slave dev num : %d\n", __func__,
							dev_num);
		return;
	}

	pdata->upd_config.ear_pa_pkd_cfg.ear_pa_enable_pkd_reg_addr =
				pdata->upd_config.ear_pa_pkd_reg_addr & 0xFFFF;
	pdata->upd_config.ear_pa_pkd_cfg.ear_pa_disable_pkd_reg_addr =
				pdata->upd_config.ear_pa_pkd_reg_addr & 0xFFFF;

	val1 = val2 = 0;

	/* bits 16:19 carry command id */
	val1 |= 1 << 16;

	/* bits 20:23 carry swr device number */
	val1 |= dev_num << 20;

	/*
	 * bits 24:31 carry 8 bit data to disable or enable ear pa
	 * for wcd 7bit is global enable bit - 1 -enable. 0 - disable
	 * for wsa 0bit is global enable bit - 1 -enable, 0 - disable
	*/
	val2 = val1;

	if (!strcmp(pdata->upd_config.backend_used, "wsa"))
		val1 |= 1 << 24;
	else
		val1 |= 1 << 31;

	pdata->upd_config.ear_pa_pkd_cfg.ear_pa_enable_pkd_reg_addr |= val1;
	pdata->upd_config.ear_pa_pkd_cfg.ear_pa_disable_pkd_reg_addr |= val2;

	ret = audio_prm_set_cdc_earpa_duty_cycling_req(&pdata->upd_config, 1);
	if (ret < 0) {
		pr_err_ratelimited("%s: upd cdc duty cycling registration failed\n", __func__);
		return;
	}

	pr_debug("%s: upd cdc duty cycling registration done successfully!\n", __func__);
}

static struct snd_soc_ops msm_common_be_ops = {
	.hw_params = msm_common_snd_hw_params,
	.startup = msm_common_snd_startup,
	.shutdown = msm_common_snd_shutdown,
};

static int sun_dmic_gpio(struct sun_dmic *mic, unsigned int index, int event)
{
	unsigned int group = index / 2;
	int ret;

	if (group >= ARRAY_SIZE(mic->gpio) || !mic->gpio[group])
		return -EINVAL;
	guard(mutex)(&mic->lock);
	switch (event) {
	case SND_SOC_DAPM_PRE_PMU:
		if (mic->users[group] == UINT_MAX)
			return -EOVERFLOW;
		if (!mic->users[group]) {
			ret = msm_cdc_pinctrl_select_active_state(mic->gpio[group]);
			if (ret)
				return ret;
		}
		mic->users[group]++;
		return 0;
	case SND_SOC_DAPM_POST_PMD:
		if (!mic->users[group])
			return -EINVAL;
		if (mic->users[group] == 1) {
			ret = msm_cdc_pinctrl_select_sleep_state(mic->gpio[group]);
			if (ret)
				return ret;
		}
		mic->users[group]--;
		return 0;
	default:
		return -EINVAL;
	}
}

static int msm_dmic_event(struct snd_soc_dapm_widget *w,
			  struct snd_kcontrol *kcontrol, int event)
{
	struct snd_soc_component *component = snd_soc_dapm_to_component(w->dapm);
	struct msm_asoc_mach_data *pdata;
	const char *line = strpbrk(w->name, "0123456789");
	unsigned int index;

	if (!component || !component->card || !line || kstrtouint(line, 10, &index))
		return -EINVAL;
	pdata = snd_soc_card_get_drvdata(component->card);
	return pdata ? sun_dmic_gpio(&pdata->dmic, index, event) : -EINVAL;
}

#ifdef OPLUS_ARCH_EXTENDS
static int sun_dmic_power_down(struct sun_dmic *mic)
{
	int ret;

	if (!mic->powered || mic->bias[0] || mic->bias[1])
		return 0;
	ret = regulator_disable(mic->supply);
	if (!ret)
		mic->powered = false;
	return ret;
}

static int sun_dmic_bias(struct sun_dmic *mic, unsigned int index, int event)
{
	int ret;

	if (index >= ARRAY_SIZE(mic->bias))
		return -EINVAL;
	if (!mic->supply)
		return 0;
	guard(mutex)(&mic->lock);
	switch (event) {
	case SND_SOC_DAPM_PRE_PMU:
		if (mic->bias[index] == UINT_MAX)
			return -EOVERFLOW;
		if (!mic->powered) {
			ret = regulator_enable(mic->supply);
			if (ret)
				return ret;
			mic->powered = true;
		}
		if (!mic->bias[index]) {
			ret = pinctrl_select_state(mic->pinctrl, mic->on[index]);
			if (ret) {
				sun_dmic_power_down(mic);
				return ret;
			}
		}
		mic->bias[index]++;
		return 0;
	case SND_SOC_DAPM_POST_PMD:
		if (!mic->bias[index])
			return sun_dmic_power_down(mic);
		if (mic->bias[index] == 1) {
			ret = pinctrl_select_state(mic->pinctrl, mic->off[index]);
			if (ret)
				return ret;
		}
		mic->bias[index]--;
		return sun_dmic_power_down(mic);
	default:
		return -EINVAL;
	}
}

static int dmic_micbias_ctrl(struct snd_soc_dapm_widget *w,
			     struct snd_kcontrol *kcontrol, int event)
{
	struct snd_soc_component *component = snd_soc_dapm_to_component(w->dapm);
	struct msm_asoc_mach_data *pdata;

	if (!component || !component->card)
		return -EINVAL;
	pdata = snd_soc_card_get_drvdata(component->card);
	if (!pdata)
		return -EINVAL;
	if (!strcmp(w->name, "DMIC BIAS0"))
		return sun_dmic_bias(&pdata->dmic, 0, event);
	if (!strcmp(w->name, "DMIC BIAS1"))
		return sun_dmic_bias(&pdata->dmic, 1, event);
	return -EINVAL;
}
#endif

static const struct snd_soc_dapm_widget msm_int_dapm_widgets[] = {
	SND_SOC_DAPM_MIC("Analog Mic1", NULL),
	SND_SOC_DAPM_MIC("Analog Mic2", NULL),
	SND_SOC_DAPM_MIC("Analog Mic3", NULL),
	SND_SOC_DAPM_MIC("Analog Mic4", NULL),
	SND_SOC_DAPM_MIC("Analog Mic5", NULL),
	SND_SOC_DAPM_MIC("Digital Mic0", msm_dmic_event),
	SND_SOC_DAPM_MIC("Digital Mic1", msm_dmic_event),
	SND_SOC_DAPM_MIC("Digital Mic2", msm_dmic_event),
	SND_SOC_DAPM_MIC("Digital Mic3", msm_dmic_event),
	SND_SOC_DAPM_MIC("Digital Mic4", msm_dmic_event),
	SND_SOC_DAPM_MIC("Digital Mic5", msm_dmic_event),
	SND_SOC_DAPM_MIC("Digital Mic6", msm_dmic_event),
	SND_SOC_DAPM_MIC("Digital Mic7", msm_dmic_event),
#ifdef OPLUS_ARCH_EXTENDS
// add for dmic power supply
	SND_SOC_DAPM_SUPPLY("DMIC BIAS0", SND_SOC_NOPM, 0, 0,
			dmic_micbias_ctrl,
			SND_SOC_DAPM_PRE_PMU | SND_SOC_DAPM_POST_PMD),

	SND_SOC_DAPM_SUPPLY("DMIC BIAS1", SND_SOC_NOPM, 0, 0,
			dmic_micbias_ctrl,
			SND_SOC_DAPM_PRE_PMU | SND_SOC_DAPM_POST_PMD),
#endif /* OPLUS_ARCH_EXTENDS */
};

#ifndef CONFIG_AUDIO_BTFM_PROXY
static int msm_wcn_init(struct snd_soc_pcm_runtime *rtd)
{
	unsigned int rx_ch[WCN_CDC_SLIM_RX_CH_MAX] = {157, 158};
	unsigned int tx_ch[WCN_CDC_SLIM_TX_CH_MAX]  = {159, 160};
	struct snd_soc_dai *codec_dai = asoc_rtd_to_codec(rtd, 0);
    int ret = 0;

	ret = snd_soc_dai_set_channel_map(codec_dai, ARRAY_SIZE(tx_ch),
					   tx_ch, ARRAY_SIZE(rx_ch), rx_ch);
	if (ret)
		return ret;

	msm_common_dai_link_init(rtd);
    return ret;
}
#endif

static struct snd_info_entry *msm_snd_info_create_subdir(struct module *mod,
				const char *name,
				struct snd_info_entry *parent)
{
	struct snd_info_entry *entry;

	entry = snd_info_create_module_entry(mod, name, parent);
	if (!entry)
		return NULL;
	entry->mode = S_IFDIR | 0555;
	if (snd_info_register(entry) < 0) {
		snd_info_free_entry(entry);
		return NULL;
	}
	return entry;
}

static void *def_wcd_mbhc_cal(void)
{
	void *wcd_mbhc_cal;
	struct wcd_mbhc_btn_detect_cfg *btn_cfg;
	u16 *btn_high;

	wcd_mbhc_cal = kzalloc(WCD_MBHC_CAL_SIZE(WCD_MBHC_DEF_BUTTONS,
				WCD9XXX_MBHC_DEF_RLOADS), GFP_KERNEL);
	if (!wcd_mbhc_cal)
		return NULL;

	WCD_MBHC_CAL_PLUG_TYPE_PTR(wcd_mbhc_cal)->v_hs_max = WCD_MBHC_HS_V_MAX;
	WCD_MBHC_CAL_BTN_DET_PTR(wcd_mbhc_cal)->num_btn = WCD_MBHC_DEF_BUTTONS;
	btn_cfg = WCD_MBHC_CAL_BTN_DET_PTR(wcd_mbhc_cal);
	btn_high = ((void *)&btn_cfg->_v_btn_low) +
		(sizeof(btn_cfg->_v_btn_low[0]) * btn_cfg->num_btn);

#ifndef OPLUS_ARCH_EXTENDS
/* Modify for headset button threshold */
	btn_high[0] = 75;
	btn_high[1] = 150;
	btn_high[2] = 237;
	btn_high[3] = 500;
	btn_high[4] = 500;
	btn_high[5] = 500;
	btn_high[6] = 500;
	btn_high[7] = 500;
#else /* OPLUS_ARCH_EXTENDS */
	btn_high[0] = 130;		/* Hook ,0 ~ 160 Ohm*/
	btn_high[1] = 131;
	btn_high[2] = 253;		/* Volume + ,160 ~ 360 Ohm*/
	btn_high[3] = 425;		/* Volume - ,360 ~ 680 Ohm*/
	btn_high[4] = 426;
	btn_high[5] = 426;
	btn_high[6] = 426;
	btn_high[7] = 426;
#endif /* OPLUS_ARCH_EXTENDS */

	return wcd_mbhc_cal;
}

/* Digital audio interface glue - connects codec <---> CPU */
static struct snd_soc_dai_link msm_common_be_dai_links[] = {
	/* Proxy Tx BACK END DAI Link */
	{
		.name = LPASS_BE_RT_PROXY_PCM_TX,
		.stream_name = LPASS_BE_RT_PROXY_PCM_TX,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(proxy_tx),
	},
	{
		.name = LPASS_BE_RT_PROXY_PCM_TX_2,
		.stream_name = LPASS_BE_RT_PROXY_PCM_TX_2,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(proxy_tx2),
	},
	/* Proxy Rx BACK END DAI Link */
	{
		.name = LPASS_BE_RT_PROXY_PCM_RX,
		.stream_name = LPASS_BE_RT_PROXY_PCM_RX,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(proxy_rx),
	},
	{
		.name = LPASS_BE_USB_AUDIO_RX,
		.stream_name = LPASS_BE_USB_AUDIO_RX,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(usb_audio_rx),
	},
	{
		.name = LPASS_BE_RT_PROXY_PCM_RX_2,
		.stream_name = LPASS_BE_RT_PROXY_PCM_RX_2,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(proxy_rx2),
	},
	{
		.name = LPASS_BE_USB_AUDIO_TX,
		.stream_name = LPASS_BE_USB_AUDIO_TX,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(usb_audio_tx),
	},
	{
		.name = LPASS_BE_PCM_DUMMY_TX_0,
		.stream_name = LPASS_BE_PCM_DUMMY_TX_0,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(pcm_dummy_tx0),
	},
	/* Dummy Dev Rx BACK END DAI Link */
	{
		.name = LPASS_BE_PCM_DUMMY_RX_0,
		.stream_name = LPASS_BE_PCM_DUMMY_RX_0,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(pcm_dummy_rx0),
	},
	/* Dummy Dev Tx BACK END DAI Link */
	{
		.name = LPASS_BE_PCM_DUMMY_TX_1,
		.stream_name = LPASS_BE_PCM_DUMMY_TX_1,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(pcm_dummy_tx1),
	},
};

static struct snd_soc_dai_link msm_swr_haptics_be_dai_links[] = {
	{
		.name = LPASS_BE_RX_CDC_DMA_RX_6,
		.stream_name = LPASS_BE_RX_CDC_DMA_RX_6,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(rx_dma_rx6),
	},
	{
		.name = LPASS_BE_WSA_CDC_DMA_RX_4,
		.stream_name = LPASS_BE_WSA_CDC_DMA_RX_4,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(wsa_dma_rx4),
	},
};

#ifndef CONFIG_AUDIO_BTFM_PROXY
static struct snd_soc_dai_link msm_wcn_be_dai_links[] = {
	{
		.name = LPASS_BE_SLIMBUS_7_RX,
		.stream_name = LPASS_BE_SLIMBUS_7_RX,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.init = &msm_wcn_init,
		.ops = &msm_common_be_ops,
		/* dai link has playback support */
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(slimbus_7_rx),
	},
	{
		.name = LPASS_BE_SLIMBUS_7_TX,
		.stream_name = LPASS_BE_SLIMBUS_7_TX,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(slimbus_7_tx),
	},
};
#else
static struct snd_soc_dai_link msm_wcn_be_dai_links[] = {
	{
		.name = LPASS_BE_BTFM_PROXY_RX_0,
		.stream_name = LPASS_BE_BTFM_PROXY_RX_0,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		/* dai link has playback support */
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(btfm_0_rx),
	},
	{
		.name = LPASS_BE_BTFM_PROXY_TX_0,
		.stream_name = LPASS_BE_BTFM_PROXY_TX_0,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(btfm_0_tx),
	},
};
static struct snd_soc_dai_link msm_wcn_be_dai_links_ext[] = {
	{
		.name = LPASS_BE_BTFM_PROXY_RX_1,
		.stream_name = LPASS_BE_BTFM_PROXY_RX_1,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		/* dai link has playback support */
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(btfm_1_rx),
	},
	{
		.name = LPASS_BE_BTFM_PROXY_TX_1,
		.stream_name = LPASS_BE_BTFM_PROXY_TX_1,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(btfm_1_tx),
	},
};
#endif
static struct snd_soc_dai_link ext_disp_be_dai_link[] = {
	/* DISP PORT BACK END DAI Link for DP0 */
	{
		.name = LPASS_BE_DISPLAY_PORT_RX_0,
		.stream_name = LPASS_BE_DISPLAY_PORT_RX_0,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(display_port),
	},
	/* DISP PORT BACK END DAI Link for DP1*/
	{
		.name = LPASS_BE_DISPLAY_PORT_RX_1,
		.stream_name = LPASS_BE_DISPLAY_PORT_RX_1,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(display_port1),
	},
};

static struct snd_soc_dai_link ext_hdmi_be_dai_link[] = {
	/* DISP PORT BACK END DAI Link for DP0 */
	{
		.name = LPASS_BE_HDMI_RX_0,
		.stream_name = LPASS_BE_HDMI_RX_0,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(hdmi_rx),
	},
};

static struct snd_soc_dai_link msm_wsa_cdc_dma_be_dai_links[] = {
	/* WSA CDC DMA Backend DAI Links */
	{
		.name = LPASS_BE_WSA_CDC_DMA_RX_0,
		.stream_name = LPASS_BE_WSA_CDC_DMA_RX_0,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(wsa_dma_rx0),
		.init = &msm_int_wsa_init,
	},
	{
		.name = LPASS_BE_WSA_CDC_DMA_RX_1,
		.stream_name = LPASS_BE_WSA_CDC_DMA_RX_1,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(wsa_dma_rx1),
	},
	{
		.name = LPASS_BE_WSA_CDC_DMA_TX_1,
		.stream_name = LPASS_BE_WSA_CDC_DMA_TX_1,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(wsa_dma_tx1),
	},
	{
		.name = LPASS_BE_WSA_CDC_DMA_TX_0,
		.stream_name = LPASS_BE_WSA_CDC_DMA_TX_0,
		.capture_only = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		/* .no_host_mode = SND_SOC_DAI_LINK_NO_HOST, */
		SND_SOC_DAILINK_REG(vi_feedback),
	},
	{
		.name = LPASS_BE_WSA_CDC_DMA_TX_2,
		.stream_name = LPASS_BE_WSA_CDC_DMA_TX_2,
		.capture_only = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		/* .no_host_mode = SND_SOC_DAI_LINK_NO_HOST, */
		SND_SOC_DAILINK_REG(cps_feedback),
	},
	{
		.name = LPASS_BE_WSA_CDC_DMA_RX_0_VIRT,
		.stream_name = LPASS_BE_WSA_CDC_DMA_RX_0_VIRT,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(wsa_dma_rx0),
		.init = &msm_int_wsa_init,
	},
};

static struct snd_soc_dai_link msm_wsa2_cdc_dma_be_dai_links[] = {
	/* WSA2 CDC DMA Backend DAI Links */
	{
		.name = LPASS_BE_WSA2_CDC_DMA_RX_0,
		.stream_name = LPASS_BE_WSA2_CDC_DMA_RX_0,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(wsa2_dma_rx0),
		.init = &msm_int_wsa2_init,
	},
	{
		.name = LPASS_BE_WSA2_CDC_DMA_RX_1,
		.stream_name = LPASS_BE_WSA2_CDC_DMA_RX_1,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(wsa2_dma_rx1),
	},
	{
		.name = LPASS_BE_WSA2_CDC_DMA_TX_1,
		.stream_name = LPASS_BE_WSA2_CDC_DMA_TX_1,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(wsa2_dma_tx1),
	},
	{
		.name = LPASS_BE_WSA2_CDC_DMA_TX_0,
		.stream_name = LPASS_BE_WSA2_CDC_DMA_TX_0,
		.capture_only = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		/* .no_host_mode = SND_SOC_DAI_LINK_NO_HOST, */
		SND_SOC_DAILINK_REG(wsa2_vi_feedback),
	},
	{
		.name = LPASS_BE_WSA2_CDC_DMA_TX_2,
		.stream_name = LPASS_BE_WSA2_CDC_DMA_TX_2,
		.capture_only = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		/* .no_host_mode = SND_SOC_DAI_LINK_NO_HOST, */
		SND_SOC_DAILINK_REG(wsa2_cps_feedback),
	},
};

static struct snd_soc_dai_link msm_wsa_wsa2_cdc_dma_be_dai_links[] = {
	/* WSA CDC DMA Backend DAI Links */
	{
		.name = LPASS_BE_WSA_CDC_DMA_RX_0,
		.stream_name = LPASS_BE_WSA_CDC_DMA_RX_0,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(wsa_wsa2_dma_rx0),
		.init = &msm_int_wsa_init,
	},
	{
		.name = LPASS_BE_WSA_CDC_DMA_RX_1,
		.stream_name = LPASS_BE_WSA_CDC_DMA_RX_1,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(wsa_wsa2_dma_rx1),
	},
	{
		.name = LPASS_BE_WSA_CDC_DMA_TX_1,
		.stream_name = LPASS_BE_WSA_CDC_DMA_TX_1,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(wsa_wsa2_dma_tx1),
	},
	{
		.name = LPASS_BE_WSA_CDC_DMA_TX_0,
		.stream_name = LPASS_BE_WSA_CDC_DMA_TX_0,
		.capture_only = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		/* .no_host_mode = SND_SOC_DAI_LINK_NO_HOST, */
		SND_SOC_DAILINK_REG(wsa_wsa2_vi_feedback),
	},
	{
		.name = LPASS_BE_WSA_CDC_DMA_TX_2,
		.stream_name = LPASS_BE_WSA_CDC_DMA_TX_2,
		.capture_only = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		/* .no_host_mode = SND_SOC_DAI_LINK_NO_HOST, */
		SND_SOC_DAILINK_REG(wsa_wsa2_cps_feedback),
	},
};

static struct snd_soc_dai_link msm_rx_cdc_dma_be_dai_links[] = {
	/* RX CDC DMA Backend DAI Links */
	{
		.name = LPASS_BE_RX_CDC_DMA_RX_0,
		.stream_name = LPASS_BE_RX_CDC_DMA_RX_0,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(rx_dma_rx0),
		.init = &msm_rx_tx_codec_init,
	},
	{
		.name = LPASS_BE_RX_CDC_DMA_RX_1,
		.stream_name = LPASS_BE_RX_CDC_DMA_RX_1,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(rx_dma_rx1),
	},
	{
		.name = LPASS_BE_RX_CDC_DMA_RX_2,
		.stream_name = LPASS_BE_RX_CDC_DMA_RX_2,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(rx_dma_rx2),
	},
	{
		.name = LPASS_BE_RX_CDC_DMA_RX_3,
		.stream_name = LPASS_BE_RX_CDC_DMA_RX_3,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(rx_dma_rx3),
	},
	{
		.name = LPASS_BE_RX_CDC_DMA_RX_5,
		.stream_name = LPASS_BE_RX_CDC_DMA_RX_5,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(rx_dma_rx5),
	},
};

static struct snd_soc_dai_link msm_tx_cdc_dma_be_dai_links[] = {
	/* TX CDC DMA Backend DAI Links */
	{
		.name = LPASS_BE_TX_CDC_DMA_TX_4,
		.stream_name = LPASS_BE_TX_CDC_DMA_TX_4,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(tx_dma_tx4),
	},
};

static struct snd_soc_dai_link msm_cdc_tx_va_dma_be_dai_links[] = {
	{
		.name = LPASS_BE_TX_CDC_DMA_TX_3,
		.stream_name = LPASS_BE_TX_CDC_DMA_TX_3,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(tx_dma_tx3),
	},
	{
		.name = LPASS_BE_VA_CDC_DMA_TX_0,
		.stream_name = LPASS_BE_VA_CDC_DMA_TX_0,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(va_dma_tx0),
	},
};

static struct snd_soc_dai_link msm_cdc_qmp_dma_be_dai_links[] = {
	{
		.name = LPASS_BE_TX_CDC_DMA_TX_3,
		.stream_name = LPASS_BE_TX_CDC_DMA_TX_3,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(tx_dma_qmp_normal),
	},
	{
		.name = LPASS_BE_VA_CDC_DMA_TX_0,
		.stream_name = LPASS_BE_VA_CDC_DMA_TX_0,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(va_dma_qmp_normal),
	},
	{
		.name = LPASS_BE_VA_CDC_DMA_TX_1,
		.stream_name = LPASS_BE_VA_CDC_DMA_TX_1,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(va_dma_qmp_lp),
	},
	{
		.name = LPASS_BE_TX_CDC_DMA_TX_4,
		.stream_name = LPASS_BE_TX_CDC_DMA_TX_4,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(tx_dma_qmp_tx4),
	},
};

static struct snd_soc_dai_link msm_va_cdc_dma_be_dai_links[] = {
	{
		.name = LPASS_BE_VA_CDC_DMA_TX_1,
		.stream_name = LPASS_BE_VA_CDC_DMA_TX_1,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(va_dma_tx1),
	},
	{
		.name = LPASS_BE_VA_CDC_DMA_TX_2,
		.stream_name = LPASS_BE_VA_CDC_DMA_TX_2,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ignore_suspend = 1,
		.ops = &msm_common_be_ops,
		SND_SOC_DAILINK_REG(va_dma_tx2),
	},
};

/*
 * I2S interface pinctrl mapping
 * ------------------------------------
 * Primary	- pri_mi2s
 * Secondary	- lpi_i2s3
 * Tertiary	- tert_mi2s
 * Quaternary	- quat_mi2s (lpi_i2s0)
 * Quinary	- lpi_i2s1
 * Senary	- lpi_i2s2
 * ------------------------------------
 */
static struct snd_soc_dai_link msm_mi2s_dai_links[] = {
	{
		.name = LPASS_BE_PRI_MI2S_RX,
		.stream_name = LPASS_BE_PRI_MI2S_RX,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		.ignore_pmdown_time = 1,
		SND_SOC_DAILINK_REG(pri_mi2s_rx),
	},
	{
		.name = LPASS_BE_PRI_MI2S_TX,
		.stream_name = LPASS_BE_PRI_MI2S_TX,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(pri_mi2s_tx),
	},
	{
		.name = LPASS_BE_SEC_MI2S_RX,
		.stream_name = LPASS_BE_SEC_MI2S_RX,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		.ignore_pmdown_time = 1,
		SND_SOC_DAILINK_REG(sec_mi2s_rx),
	},
	{
		.name = LPASS_BE_SEC_MI2S_TX,
		.stream_name = LPASS_BE_SEC_MI2S_TX,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(sec_mi2s_tx),
	},
	{
		.name = LPASS_BE_TERT_MI2S_RX,
		.stream_name = LPASS_BE_TERT_MI2S_RX,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		.ignore_pmdown_time = 1,
		SND_SOC_DAILINK_REG(tert_mi2s_rx),
	},
	{
		.name = LPASS_BE_TERT_MI2S_TX,
		.stream_name = LPASS_BE_TERT_MI2S_TX,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(tert_mi2s_tx),
	},
	{
		.name = LPASS_BE_QUAT_MI2S_RX,
		.stream_name = LPASS_BE_QUAT_MI2S_RX,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		.ignore_pmdown_time = 1,
		SND_SOC_DAILINK_REG(quat_mi2s_rx),
	},
	{
		.name = LPASS_BE_QUAT_MI2S_TX,
		.stream_name = LPASS_BE_QUAT_MI2S_TX,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(quat_mi2s_tx),
	},
	{
		.name = LPASS_BE_QUIN_MI2S_RX,
		.stream_name = LPASS_BE_QUIN_MI2S_RX,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		.ignore_pmdown_time = 1,
		SND_SOC_DAILINK_REG(quin_mi2s_rx),
	},
	{
		.name = LPASS_BE_QUIN_MI2S_TX,
		.stream_name = LPASS_BE_QUIN_MI2S_TX,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(quin_mi2s_tx),
	},
	{
		.name = LPASS_BE_SEN_MI2S_RX,
		.stream_name = LPASS_BE_SEN_MI2S_RX,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		.ignore_pmdown_time = 1,
		SND_SOC_DAILINK_REG(sen_mi2s_rx),
	},
	{
		.name = LPASS_BE_SEN_MI2S_TX,
		.stream_name = LPASS_BE_SEN_MI2S_TX,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(sen_mi2s_tx),
	},
	{
		.name = LPASS_BE_SEP_MI2S_RX,
		.stream_name = LPASS_BE_SEP_MI2S_RX,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		.ignore_pmdown_time = 1,
		SND_SOC_DAILINK_REG(sep_mi2s_rx),
	},
	{
		.name = LPASS_BE_SEP_MI2S_TX,
		.stream_name = LPASS_BE_SEP_MI2S_TX,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(sep_mi2s_tx),
	},
};

static struct snd_soc_dai_link msm_tdm_dai_links[] = {
	{
		.name = LPASS_BE_PRI_TDM_RX_0,
		.stream_name = LPASS_BE_PRI_TDM_RX_0,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		.ignore_pmdown_time = 1,
		SND_SOC_DAILINK_REG(pri_tdm_rx_0),
	},
	{
		.name = LPASS_BE_PRI_TDM_TX_0,
		.stream_name = LPASS_BE_PRI_TDM_TX_0,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(pri_tdm_tx_0),
	},
	{
		.name = LPASS_BE_SEC_TDM_RX_0,
		.stream_name = LPASS_BE_SEC_TDM_RX_0,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		.ignore_pmdown_time = 1,
		SND_SOC_DAILINK_REG(sec_tdm_rx_0),
	},
	{
		.name = LPASS_BE_SEC_TDM_TX_0,
		.stream_name = LPASS_BE_SEC_TDM_TX_0,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(sec_tdm_tx_0),
	},
	{
		.name = LPASS_BE_TERT_TDM_RX_0,
		.stream_name = LPASS_BE_TERT_TDM_RX_0,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		.ignore_pmdown_time = 1,
		SND_SOC_DAILINK_REG(tert_tdm_rx_0),
	},
	{
		.name = LPASS_BE_TERT_TDM_TX_0,
		.stream_name = LPASS_BE_TERT_TDM_TX_0,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(tert_tdm_tx_0),
	},
	{
		.name = LPASS_BE_QUAT_TDM_RX_0,
		.stream_name = LPASS_BE_QUAT_TDM_RX_0,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		.ignore_pmdown_time = 1,
		SND_SOC_DAILINK_REG(quat_tdm_rx_0),
	},
	{
		.name = LPASS_BE_QUAT_TDM_TX_0,
		.stream_name = LPASS_BE_QUAT_TDM_TX_0,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(quat_tdm_tx_0),
	},
	{
		.name = LPASS_BE_QUIN_TDM_RX_0,
		.stream_name = LPASS_BE_QUIN_TDM_RX_0,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		.ignore_pmdown_time = 1,
		SND_SOC_DAILINK_REG(quin_tdm_rx_0),
	},
	{
		.name = LPASS_BE_QUIN_TDM_TX_0,
		.stream_name = LPASS_BE_QUIN_TDM_TX_0,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(quin_tdm_tx_0),
	},
	{
		.name = LPASS_BE_SEN_TDM_RX_0,
		.stream_name = LPASS_BE_SEN_TDM_RX_0,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		.ignore_pmdown_time = 1,
		SND_SOC_DAILINK_REG(sen_tdm_rx_0),
	},
	{
		.name = LPASS_BE_SEN_TDM_TX_0,
		.stream_name = LPASS_BE_SEN_TDM_TX_0,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(sen_tdm_tx_0),
	},
	{
		.name = LPASS_BE_SEP_TDM_RX_0,
		.stream_name = LPASS_BE_SEP_TDM_RX_0,
		.playback_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		.ignore_pmdown_time = 1,
		SND_SOC_DAILINK_REG(sep_tdm_rx_0),
	},
	{
		.name = LPASS_BE_SEP_TDM_TX_0,
		.stream_name = LPASS_BE_SEP_TDM_TX_0,
		.capture_only = 1,
		.trigger = {SND_SOC_DPCM_TRIGGER_POST,
			SND_SOC_DPCM_TRIGGER_POST},
		.ops = &msm_common_be_ops,
		.ignore_suspend = 1,
		SND_SOC_DAILINK_REG(sep_tdm_tx_0),
	},
};

static void sun_put_codec_node(void *data)
{
	of_node_put(data);
}

static int msm_populate_dai_link_component_of_node(struct snd_soc_card *card)
{
	struct device *dev = card->dev;
	int i;

	for (i = 0; i < card->num_links; i++) {
		struct snd_soc_dai_link *link = &card->dai_link[i];
		struct snd_soc_dai_link_component *codecs;
		unsigned int j, used = 0;
		bool have_nodes = false;

		if (!link->init)
			link->init = msm_common_dai_link_init;
		if (!link->num_codecs)
			continue;

		/* DAI templates and extension components may be shared between links. */
		codecs = devm_kcalloc(dev, link->num_codecs, sizeof(*codecs), GFP_KERNEL);
		if (!codecs)
			return -ENOMEM;
		for (j = 0; j < link->num_codecs; j++) {
			struct snd_soc_dai_link_component codec = link->codecs[j];
			int index, ret;

			if (!codec.of_node && codec.name) {
				index = of_property_match_string(dev->of_node, "asoc-codec-names",
								 codec.name);
				if (index >= 0) {
					codec.of_node = of_parse_phandle(dev->of_node, "asoc-codec",
									 index);
					if (!codec.of_node)
						return -ENODEV;
					ret = devm_add_action_or_reset(dev, sun_put_codec_node,
								       codec.of_node);
					if (ret)
						return ret;
					codec.name = NULL;
				}
			}
			/* A name-only extension is the fallback for a link without DT codecs. */
			if (codec.of_node) {
				if (!of_device_is_available(codec.of_node))
					continue;
				if (!have_nodes) {
					have_nodes = true;
					used = 0;
				}
			} else if (have_nodes) {
				continue;
			}
			codecs[used++] = codec;
		}
		if (!used)
			return dev_err_probe(dev, -ENODEV, "No enabled codec for %s\n", link->name);
		link->codecs = codecs;
		link->num_codecs = used;
	}
	return 0;
}

static int msm_audrx_stub_init(struct snd_soc_pcm_runtime *rtd)
{
	return 0;
}

static int msm_snd_stub_hw_params(struct snd_pcm_substream *substream,
			     struct snd_pcm_hw_params *params)
{
	return 0;
}

static struct snd_soc_ops msm_stub_be_ops = {
	.hw_params = msm_snd_stub_hw_params,
};

static struct snd_soc_dai_link msm_stub_be_dai_links[] = {
	/* Backend DAI Links */
	{
		.name = LPASS_BE_PRI_AUXPCM_RX,
		.stream_name = LPASS_BE_PRI_AUXPCM_RX,
		.playback_only = 1,
		.init = &msm_audrx_stub_init,
		.ignore_pmdown_time = 1,
		.ignore_suspend = 1,
		.ops = &msm_stub_be_ops,
		SND_SOC_DAILINK_REG(auxpcm_rx),
	},
	{
		.name = LPASS_BE_PRI_AUXPCM_TX,
		.stream_name = LPASS_BE_PRI_AUXPCM_TX,
		.capture_only = 1,
		.ignore_suspend = 1,
		.ops = &msm_stub_be_ops,
		SND_SOC_DAILINK_REG(auxpcm_tx),
	},
};

static const struct of_device_id sun_asoc_machine_of_match[]  = {
	{ .compatible = "qcom,sun-asoc-snd",
	  .data = "codec"},
	{ .compatible = "qcom,sun-asoc-snd-stub",
	  .data = "stub_codec"},
	{},
};

static int msm_snd_card_late_probe(struct snd_soc_card *card)
{
	struct snd_soc_component *component = NULL;
	struct snd_soc_pcm_runtime *rtd;
	struct msm_asoc_mach_data *pdata;
	int ret = 0;
	void *mbhc_calibration;
	char wcd_name[20];

	pdata = snd_soc_card_get_drvdata(card);
	if (!pdata)
		return -EINVAL;

	if (pdata->wcd_disabled)
		return 0;

	rtd = snd_soc_get_pcm_runtime(card, &card->dai_link[0]);
	if (!rtd) {
		dev_err(card->dev,
			"%s: snd_soc_get_pcm_runtime for %s failed!\n",
			__func__, card->dai_link[0].name);
		return -EINVAL;
	}

	if (pdata->wcd_used == WCD9378_DEV_INDEX)
		strscpy(wcd_name, WCD9378_DRV_NAME, sizeof(WCD9378_DRV_NAME));
	else
		strscpy(wcd_name, WCD939X_DRV_NAME, sizeof(WCD939X_DRV_NAME));
	component = snd_soc_rtdcom_lookup(rtd, wcd_name);
	if (!component) {
		pr_err("%s component is NULL\n", __func__);
		return -EINVAL;
	}

	mbhc_calibration = def_wcd_mbhc_cal();
	if (!mbhc_calibration)
		return -ENOMEM;
	wcd_mbhc_cfg.calibration = mbhc_calibration;

#if IS_ENABLED(CONFIG_QCOM_WCD_USBSS_I2C)
	if (of_find_property(card->dev->of_node,
				"qcom,usbss-hsj-connect-enabled", NULL))
		wcd_mbhc_cfg.usbss_hsj_connect_enable = true;
#endif

	switch (pdata->wcd_used) {
	case WCD9378_DEV_INDEX:
		ret = wcd9378_mbhc_hs_detect(component, &wcd_mbhc_cfg);
		break;
	case WCD939X_DEV_INDEX:
		ret = wcd939x_mbhc_hs_detect(component, &wcd_mbhc_cfg);
		break;
	default:
		return -EINVAL;
	}
	if (ret) {
		dev_err(component->dev, "%s: mbhc hs detect failed, err:%d\n",
			__func__, ret);
		goto err_hs_detect;
	}
	return 0;

err_hs_detect:
	kfree(mbhc_calibration);
	return ret;
}

static bool sun_feature(struct device_node *np, const char *key)
{
	u32 value;

	return !of_property_read_u32(np, key, &value) && value;
}

struct sun_link_group {
	const struct snd_soc_dai_link *links;
	size_t count;
};

#define SUN_LINKS(array, enabled) { array, (enabled) ? ARRAY_SIZE(array) : 0 }

static int sun_populate_links(struct device *dev, struct snd_soc_card *card, int speakers)
{
	struct device_node *np = dev->of_node;
	bool quad = speakers == QUAD_SPEAKER;
	bool dedicated = of_property_present(np, "qcom,dedicated-wsa2");
	bool haptics = !of_property_present(np, "swr-haptics-unsupported");
	bool extra_wsa2 = (haptics && dedicated) || (IS_ENABLED(OPLUS_ARCH_EXTENDS) &&
			   of_property_present(np, "oplus-swr-haptics-supported"));
	bool qmp = sun_feature(np, "qcom,qmp-mic");
	bool display = sun_feature(np, "qcom,ext-disp-audio-rx");
	bool hdmi = sun_feature(np, "qcom,ext-hdmi-audio-rx");
	bool has_display = (display || hdmi) && !socinfo_get_part_info(PART_DISPLAY);
	bool wsa = speakers == MONO_SPEAKER || speakers == STEREO_SPEAKER || (quad && dedicated);
	size_t i, total = 0;

	const struct sun_link_group groups[] = {
		SUN_LINKS(msm_rx_cdc_dma_be_dai_links, true),
		SUN_LINKS(msm_wsa_cdc_dma_be_dai_links, wsa),
		SUN_LINKS(msm_wsa2_cdc_dma_be_dai_links, quad),
		SUN_LINKS(msm_wsa_wsa2_cdc_dma_be_dai_links, quad && !dedicated),
		SUN_LINKS(msm_common_be_dai_links, true),
		SUN_LINKS(msm_mi2s_dai_links, sun_feature(np, "qcom,mi2s-audio-intf")),
		SUN_LINKS(msm_tdm_dai_links, sun_feature(np, "qcom,tdm-audio-intf")),
		SUN_LINKS(ext_disp_be_dai_link, has_display && display),
		SUN_LINKS(ext_hdmi_be_dai_link, has_display && hdmi),
		SUN_LINKS(msm_wcn_be_dai_links, sun_feature(np, "qcom,wcn-bt")),
		SUN_LINKS(msm_wcn_be_dai_links_ext, sun_feature(np, "qcom,wcn-bt-ext")),
		SUN_LINKS(msm_cdc_qmp_dma_be_dai_links, qmp),
		SUN_LINKS(msm_cdc_tx_va_dma_be_dai_links, !qmp),
		SUN_LINKS(msm_tx_cdc_dma_be_dai_links, !qmp),
		SUN_LINKS(msm_va_cdc_dma_be_dai_links, !qmp),
		SUN_LINKS(msm_swr_haptics_be_dai_links, haptics),
		SUN_LINKS(msm_wsa2_cdc_dma_be_dai_links, !quad && extra_wsa2),
	};

	for (i = 0; i < ARRAY_SIZE(groups); i++)
		total += groups[i].count;
	card->dai_link = devm_kcalloc(dev, total, sizeof(*card->dai_link), GFP_KERNEL);
	if (!card->dai_link)
		return -ENOMEM;
	card->late_probe = msm_snd_card_late_probe;
	for (i = 0; i < ARRAY_SIZE(groups); i++) {
		struct snd_soc_dai_link *dst = card->dai_link + card->num_links;

		if (!groups[i].count)
			continue;
		memcpy(dst, groups[i].links, groups[i].count * sizeof(*dst));
#if IS_ENABLED(CONFIG_AUDIO_EXTEND_DRV)
		if (groups[i].links == msm_mi2s_dai_links || groups[i].links == msm_tdm_dai_links)
			extend_codec_i2s_be_dailinks(dev, dst, groups[i].count);
#endif
		card->num_links += groups[i].count;
	}
	return 0;
}

#undef SUN_LINKS

static int msm_int_wsa883x_init(struct snd_soc_pcm_runtime *rtd)
{
	u8 spkleft_ports[WSA883X_MAX_SWR_PORTS] = {0, 1, 2, 3};
	u8 spkright_ports[WSA883X_MAX_SWR_PORTS] = {0, 1, 2, 3};
	u8 spkleft_port_types[WSA883X_MAX_SWR_PORTS] = {SPKR_L, SPKR_L_COMP,
		SPKR_L_BOOST, SPKR_L_VI};
	u8 spkright_port_types[WSA883X_MAX_SWR_PORTS] = {SPKR_R, SPKR_R_COMP,
		SPKR_R_BOOST, SPKR_R_VI};
	unsigned int ch_rate[WSA883X_MAX_SWR_PORTS] = {SWR_CLK_RATE_2P4MHZ, SWR_CLK_RATE_0P6MHZ,
		SWR_CLK_RATE_0P3MHZ, SWR_CLK_RATE_1P2MHZ};
	unsigned int ch_mask[WSA883X_MAX_SWR_PORTS] = {0x1, 0xF, 0x3, 0x3};
	struct snd_soc_component *component = NULL;
	struct msm_asoc_mach_data *pdata =
		snd_soc_card_get_drvdata(rtd->card);

	if (pdata->wsa_max_devs > 0) {
		component = snd_soc_rtdcom_lookup(rtd, "wsa-codec.1");
		if (!component) {
			pr_err("%s: wsa-codec.1 component is NULL\n", __func__);
			component = snd_soc_rtdcom_lookup(rtd, "wsa-codec.2");
			if (!component) {
				pr_err("%s: wsa-codec.2 component is NULL\n", __func__);
				return -EINVAL;
			}
			wsa883x_set_channel_map(component, &spkright_ports[0],
					WSA883X_MAX_SWR_PORTS, &ch_mask[0],
					&ch_rate[0], &spkright_port_types[0]);

			wsa883x_codec_info_create_codec_entry(pdata->codec_root,
					component);
		} else {

			wsa883x_set_channel_map(component, &spkleft_ports[0],
					WSA883X_MAX_SWR_PORTS, &ch_mask[0],
					&ch_rate[0], &spkleft_port_types[0]);

			wsa883x_codec_info_create_codec_entry(pdata->codec_root,
					component);
		}
	}

	/* If current platform has more than one WSA */
	if (pdata->wsa_max_devs > 1) {
		component = snd_soc_rtdcom_lookup(rtd, "wsa-codec.2");
		if (!component) {
			pr_err("%s: wsa-codec.2 component is NULL\n", __func__);
			return -EINVAL;
		}

		wsa883x_set_channel_map(component, &spkright_ports[0],
				WSA883X_MAX_SWR_PORTS, &ch_mask[0],
				&ch_rate[0], &spkright_port_types[0]);

		wsa883x_codec_info_create_codec_entry(pdata->codec_root,
				component);
	}

	if (!pdata->dedicated_wsa2) {
		if (pdata->wsa_max_devs > 2) {
			component = snd_soc_rtdcom_lookup(rtd, "wsa-codec.3");
			if (!component) {
				pr_err("%s: wsa-codec.3 component is NULL\n", __func__);
				return -EINVAL;
			}

			wsa883x_set_channel_map(component, &spkleft_ports[0],
					WSA883X_MAX_SWR_PORTS, &ch_mask[0],
					&ch_rate[0], &spkleft_port_types[0]);

			wsa883x_codec_info_create_codec_entry(pdata->codec_root,
					component);
		}

		if (pdata->wsa_max_devs > 3) {
			component = snd_soc_rtdcom_lookup(rtd, "wsa-codec.4");
			if (!component) {
				pr_err("%s: wsa-codec.4 component is NULL\n", __func__);
				return -EINVAL;
			}

			wsa883x_set_channel_map(component, &spkright_ports[0],
					WSA883X_MAX_SWR_PORTS, &ch_mask[0],
					&ch_rate[0], &spkright_port_types[0]);

			wsa883x_codec_info_create_codec_entry(pdata->codec_root,
					component);
		}
	}
	msm_common_dai_link_init(rtd);

	return 0;
}

static int msm_int_wsa884x_init(struct snd_soc_pcm_runtime *rtd)
{
	u8 spkleft_ports[WSA884X_MAX_SWR_PORTS] = {0, 1, 2, 3, 4, 5};
	u8 spkright_ports[WSA884X_MAX_SWR_PORTS] = {0, 1, 2, 3, 4, 5};
	u8 spkleft_port_types[WSA884X_MAX_SWR_PORTS] = {SPKR_L, SPKR_L_COMP,
						SPKR_L_BOOST, PBR, SPKR_L_VI, CPS};
	u8 spkright_port_types[WSA884X_MAX_SWR_PORTS] = {SPKR_R, SPKR_R_COMP,
						SPKR_R_BOOST, PBR, SPKR_R_VI, CPS};
	unsigned int ch_rate[WSA884X_MAX_SWR_PORTS] = {SWR_CLK_RATE_2P4MHZ, SWR_CLK_RATE_0P6MHZ,
							SWR_CLK_RATE_0P3MHZ, SWR_CLK_RATE_48KHZ,
							SWR_CLK_RATE_1P2MHZ, SWR_CLK_RATE_24KHZ};
	unsigned int ch_mask[WSA884X_MAX_SWR_PORTS] = {0x1, 0xF, 0x3, 0x1, 0x3, 0x3};


	struct snd_soc_component *component = NULL;
	struct msm_asoc_mach_data *pdata =
				snd_soc_card_get_drvdata(rtd->card);

	if (pdata->wsa_max_devs > 0) {
		component = snd_soc_rtdcom_lookup(rtd, "wsa-codec.1");
		if (!component) {
			pr_err("%s: wsa-codec.1 component is NULL\n", __func__);
			component = snd_soc_rtdcom_lookup(rtd, "wsa-codec.2");
			if (!component) {
				pr_err("%s: wsa-codec.2 component is NULL\n", __func__);
				return -EINVAL;
			}
			wsa884x_set_channel_map(component, &spkright_ports[0],
					WSA884X_MAX_SWR_PORTS, &ch_mask[0],
					&ch_rate[0], &spkright_port_types[0]);

			wsa884x_codec_info_create_codec_entry(pdata->codec_root,
					component);
		} else {
			wsa884x_set_channel_map(component, &spkleft_ports[0],
				WSA884X_MAX_SWR_PORTS, &ch_mask[0],
				&ch_rate[0], &spkleft_port_types[0]);

			wsa884x_codec_info_create_codec_entry(pdata->codec_root,
					component);
		}
	}

	/* If current platform has more than one WSA */
	if (pdata->wsa_max_devs > 1) {
		component = snd_soc_rtdcom_lookup(rtd, "wsa-codec.2");
		if (!component) {
			pr_err("%s: wsa-codec.2 component is NULL\n", __func__);
			return -EINVAL;
		}

		wsa884x_set_channel_map(component, &spkright_ports[0],
			WSA884X_MAX_SWR_PORTS, &ch_mask[0],
			&ch_rate[0], &spkright_port_types[0]);

		wsa884x_codec_info_create_codec_entry(pdata->codec_root,
			component);
	}

	if (!pdata->dedicated_wsa2) {
		if (pdata->wsa_max_devs > 2) {
			component = snd_soc_rtdcom_lookup(rtd, "wsa-codec.3");
			if (!component) {
				pr_err("%s: wsa-codec.3 component is NULL\n", __func__);
				return -EINVAL;
			}

			wsa884x_set_channel_map(component, &spkleft_ports[0],
				WSA884X_MAX_SWR_PORTS, &ch_mask[0],
				&ch_rate[0], &spkleft_port_types[0]);

			wsa884x_codec_info_create_codec_entry(pdata->codec_root,
				component);
		}

		if (pdata->wsa_max_devs > 3) {
			component = snd_soc_rtdcom_lookup(rtd, "wsa-codec.4");
			if (!component) {
				pr_err("%s: wsa-codec.4 component is NULL\n", __func__);
				return -EINVAL;
			}

			wsa884x_set_channel_map(component, &spkright_ports[0],
				WSA884X_MAX_SWR_PORTS, &ch_mask[0],
				&ch_rate[0], &spkright_port_types[0]);

			wsa884x_codec_info_create_codec_entry(pdata->codec_root,
				component);
		}
	}

	msm_common_dai_link_init(rtd);

	return 0;
}

#ifdef OPLUS_ARCH_EXTENDS
//add for sp tuning tools get pcmid and miid
static uint32_t oplus_sp_miid;
static int oplus_sp_miid_info(struct snd_kcontrol *kcontrol,
			struct snd_ctl_elem_info *uinfo)
{
	uinfo->type = SNDRV_CTL_ELEM_TYPE_INTEGER;
	uinfo->count = 1;
	uinfo->value.integer.min = 0;
	uinfo->value.integer.max = 0xffffffff; /* 16 bit value */
	return 0;
}

static int oplus_sp_miid_get(struct snd_kcontrol *kcontrol,
		struct snd_ctl_elem_value *ucontrol)
{
	ucontrol->value.integer.value[0] = oplus_sp_miid;
	return 0;
}

static int oplus_sp_miid_put(struct snd_kcontrol *kcontrol,
				struct snd_ctl_elem_value *ucontrol)
{
	oplus_sp_miid = (uint32_t)ucontrol->value.integer.value[0];
	return 1;
}

static uint32_t oplus_sp_pcm_id;
static int oplus_sp_pcm_id_info(struct snd_kcontrol *kcontrol,
			struct snd_ctl_elem_info *uinfo)
{
	uinfo->type = SNDRV_CTL_ELEM_TYPE_INTEGER;
	uinfo->count = 1;
	uinfo->value.integer.min = 0;
	uinfo->value.integer.max = 0xffffffff; /* 16 bit value */
	return 0;
}

static int oplus_sp_pcm_id_get(struct snd_kcontrol *kcontrol,
		struct snd_ctl_elem_value *ucontrol)
{
	ucontrol->value.integer.value[0] = oplus_sp_pcm_id;
	return 0;
}

static int oplus_sp_pcm_id_put(struct snd_kcontrol *kcontrol,
				struct snd_ctl_elem_value *ucontrol)
{
	oplus_sp_pcm_id = (uint32_t)ucontrol->value.integer.value[0];
	return 1;
}

static const struct snd_kcontrol_new oplus_sp_controls[] = {
	//SP PCMID
	{
		.name = "SP PCMID",
		.iface = SNDRV_CTL_ELEM_IFACE_MIXER,
		.info = oplus_sp_pcm_id_info,
		.get = oplus_sp_pcm_id_get,
		.put = oplus_sp_pcm_id_put,
	},
	//SP MIID
	{
		.name = "SP MIID",
		.iface = SNDRV_CTL_ELEM_IFACE_MIXER,
		.info = oplus_sp_miid_info,
		.get = oplus_sp_miid_get,
		.put = oplus_sp_miid_put,
	},
};
#endif /* OPLUS_ARCH_EXTENDS */

static int msm_int_wsa_init(struct snd_soc_pcm_runtime *rtd)
{
	if (strstr(rtd->card->name, "wsa883x"))
		return msm_int_wsa883x_init(rtd);

	return msm_int_wsa884x_init(rtd);
}

static int msm_int_wsa883x_2_init(struct snd_soc_pcm_runtime *rtd)
{
	u8 spkleft_ports[WSA883X_MAX_SWR_PORTS] = {0, 1, 2, 3};
	u8 spkright_ports[WSA883X_MAX_SWR_PORTS] = {0, 1, 2, 3};
	u8 spkleft_port_types[WSA883X_MAX_SWR_PORTS] = {SPKR_L, SPKR_L_COMP,
							SPKR_L_BOOST, SPKR_L_VI};
	u8 spkright_port_types[WSA883X_MAX_SWR_PORTS] = {SPKR_R, SPKR_R_COMP,
							SPKR_R_BOOST, SPKR_R_VI};
	unsigned int ch_rate[WSA883X_MAX_SWR_PORTS] = {SWR_CLK_RATE_2P4MHZ, SWR_CLK_RATE_0P6MHZ,
						SWR_CLK_RATE_0P3MHZ, SWR_CLK_RATE_1P2MHZ};
	unsigned int ch_mask[WSA883X_MAX_SWR_PORTS] = {0x1, 0xF, 0x3, 0x3};
	struct snd_soc_component *component = NULL;
	struct msm_asoc_mach_data *pdata =
			snd_soc_card_get_drvdata(rtd->card);

	if (pdata->dedicated_wsa2) {
		if (pdata->wsa_max_devs > 2) {
			component = snd_soc_rtdcom_lookup(rtd, "wsa-codec.3");
			if (!component) {
				pr_err("%s: wsa-codec.3 component is NULL\n", __func__);
				return -EINVAL;
			}

			wsa883x_set_channel_map(component, &spkleft_ports[0],
					WSA883X_MAX_SWR_PORTS, &ch_mask[0],
					&ch_rate[0], &spkleft_port_types[0]);

			wsa883x_codec_info_create_codec_entry(pdata->codec_root,
					component);
		}

		if (pdata->wsa_max_devs > 3) {
			component = snd_soc_rtdcom_lookup(rtd, "wsa-codec.4");
			if (!component) {
				pr_err("%s: wsa-codec.4 component is NULL\n", __func__);
				return -EINVAL;
			}

			wsa883x_set_channel_map(component, &spkright_ports[0],
					WSA883X_MAX_SWR_PORTS, &ch_mask[0],
					&ch_rate[0], &spkright_port_types[0]);

			wsa883x_codec_info_create_codec_entry(pdata->codec_root,
					component);
		}

		msm_common_dai_link_init(rtd);
	}

	return 0;
}

static int msm_int_wsa884x_2_init(struct snd_soc_pcm_runtime *rtd)
{
	u8 spkleft_ports[WSA884X_MAX_SWR_PORTS] = {0, 1, 2, 3, 4, 5};
	u8 spkright_ports[WSA884X_MAX_SWR_PORTS] = {0, 1, 2, 3, 4, 5};
	u8 spkleft_port_types[WSA884X_MAX_SWR_PORTS] = {SPKR_L, SPKR_L_COMP,
						SPKR_L_BOOST, PBR, SPKR_L_VI, CPS};
	u8 spkright_port_types[WSA884X_MAX_SWR_PORTS] = {SPKR_R, SPKR_R_COMP,
						SPKR_R_BOOST, PBR, SPKR_R_VI, CPS};
	unsigned int ch_rate[WSA884X_MAX_SWR_PORTS] = {SWR_CLK_RATE_2P4MHZ, SWR_CLK_RATE_0P6MHZ,
							SWR_CLK_RATE_0P3MHZ, SWR_CLK_RATE_48KHZ,
							SWR_CLK_RATE_1P2MHZ, SWR_CLK_RATE_24KHZ};
	unsigned int ch_mask[WSA884X_MAX_SWR_PORTS] = {0x1, 0xF, 0x3, 0x1, 0x3, 0x3};


	struct snd_soc_component *component = NULL;
	struct msm_asoc_mach_data *pdata =
				snd_soc_card_get_drvdata(rtd->card);

	if (pdata->dedicated_wsa2) {
		if (pdata->wsa_max_devs > 2) {
			component = snd_soc_rtdcom_lookup(rtd, "wsa-codec.3");
			if (!component) {
				pr_err("%s: wsa-codec.3 component is NULL\n", __func__);
				return -EINVAL;
			}

			wsa884x_set_channel_map(component, &spkleft_ports[0],
				WSA884X_MAX_SWR_PORTS, &ch_mask[0],
				&ch_rate[0], &spkleft_port_types[0]);

			wsa884x_codec_info_create_codec_entry(pdata->codec_root,
				component);
		}

		if (pdata->wsa_max_devs > 3) {
			component = snd_soc_rtdcom_lookup(rtd, "wsa-codec.4");
			if (!component) {
				pr_err("%s: wsa-codec.4 component is NULL\n", __func__);
				return -EINVAL;
			}

			wsa884x_set_channel_map(component, &spkright_ports[0],
				WSA884X_MAX_SWR_PORTS, &ch_mask[0],
				&ch_rate[0], &spkright_port_types[0]);

			wsa884x_codec_info_create_codec_entry(pdata->codec_root,
				component);
		}

		msm_common_dai_link_init(rtd);
	}

	return 0;
}

static int msm_int_wsa2_init(struct snd_soc_pcm_runtime *rtd)
{
	if (strstr(rtd->card->name, "wsa883x"))
		return msm_int_wsa883x_2_init(rtd);

	return msm_int_wsa884x_2_init(rtd);
}

#ifdef CONFIG_SND_SOC_OPLUS_PA_MANAGER
static const struct snd_soc_dapm_route qcom_rx_audio_map[] = {
	{"AUX_OUT", NULL, "RX INT2 MIX2"},
};
/* 2024/11/28, modify for wcd9378 use damp avoid noise issues */
static const struct snd_soc_dapm_route qcom_wcd9378_rx_audio_map[] = {
	{"AUX PGA", NULL, "AUX_MIXER"},
};
#endif /* CONFIG_SND_SOC_OPLUS_PA_MANAGER */

static int msm_rx_tx_codec_init(struct snd_soc_pcm_runtime *rtd)
{
	int codec_variant = -1;
	struct snd_soc_component *component = NULL;
	struct snd_soc_component *lpass_cdc_component = NULL;
	struct snd_soc_dapm_context *dapm = NULL;
	struct snd_info_entry *entry = NULL;
	struct snd_card *card = NULL;
	struct msm_asoc_mach_data *pdata =
				snd_soc_card_get_drvdata(rtd->card);
	int ret = 0;

	lpass_cdc_component = snd_soc_rtdcom_lookup(rtd, "lpass-cdc");
	if (!lpass_cdc_component) {
		pr_err("%s: could not find component for lpass-cdc\n",
			__func__);
		return ret;
	}

	dapm = snd_soc_component_to_dapm(lpass_cdc_component);

	snd_soc_dapm_new_controls(dapm, msm_int_dapm_widgets,
				ARRAY_SIZE(msm_int_dapm_widgets));

	snd_soc_dapm_ignore_suspend(dapm, "Digital Mic0");
	snd_soc_dapm_ignore_suspend(dapm, "Digital Mic1");
	snd_soc_dapm_ignore_suspend(dapm, "Digital Mic2");
	snd_soc_dapm_ignore_suspend(dapm, "Digital Mic3");
	snd_soc_dapm_ignore_suspend(dapm, "Digital Mic4");
	snd_soc_dapm_ignore_suspend(dapm, "Digital Mic5");
	snd_soc_dapm_ignore_suspend(dapm, "Digital Mic6");
	snd_soc_dapm_ignore_suspend(dapm, "Digital Mic7");

	snd_soc_dapm_ignore_suspend(dapm, "Analog Mic1");
	snd_soc_dapm_ignore_suspend(dapm, "Analog Mic2");
	snd_soc_dapm_ignore_suspend(dapm, "Analog Mic3");
	snd_soc_dapm_ignore_suspend(dapm, "Analog Mic4");
	snd_soc_dapm_ignore_suspend(dapm, "Analog Mic5");

	lpass_cdc_set_port_map(lpass_cdc_component, ARRAY_SIZE(sm_port_map), sm_port_map);

	card = rtd->card->snd_card;
	if (!pdata->codec_root) {
		entry = msm_snd_info_create_subdir(card->module, "codecs",
						 card->proc_root);
		if (!entry) {
			pr_debug("%s: Cannot create codecs module entry\n",
				 __func__);
			return ret;
		}
		pdata->codec_root = entry;
	}
	lpass_cdc_info_create_codec_entry(pdata->codec_root, lpass_cdc_component);
	lpass_cdc_register_wake_irq(lpass_cdc_component, false);

	#ifdef OPLUS_ARCH_EXTENDS
	//add for sp tuning tools get pcmid and miid
	snd_soc_add_component_controls(lpass_cdc_component, oplus_sp_controls, ARRAY_SIZE(oplus_sp_controls));
	#endif /* OPLUS_ARCH_EXTENDS */

	if (pdata->wcd_disabled)
		goto done;

	component = snd_soc_rtdcom_lookup(rtd, WCD939X_DRV_NAME);
	if (!component) {
		pr_err("%s could not find component for %s\n",
			__func__, WCD939X_DRV_NAME);
		component = snd_soc_rtdcom_lookup(rtd, WCD9378_DRV_NAME);
		if (!component) {
			pr_err("%s component is NULL\n", __func__);
			return -EINVAL;
		}
		pdata->wcd_used = WCD9378_DEV_INDEX;
	} else {
		pdata->wcd_used = WCD939X_DEV_INDEX;
	}
	dapm = snd_soc_component_to_dapm(component);
	card = component->card->snd_card;

	snd_soc_dapm_ignore_suspend(dapm, "EAR");
	if (pdata->wcd_used != WCD939X_DEV_INDEX)
		snd_soc_dapm_ignore_suspend(dapm, "AUX");
	snd_soc_dapm_ignore_suspend(dapm, "HPHL");
	snd_soc_dapm_ignore_suspend(dapm, "HPHR");
	snd_soc_dapm_ignore_suspend(dapm, "AMIC1");
	snd_soc_dapm_ignore_suspend(dapm, "AMIC2");
	snd_soc_dapm_ignore_suspend(dapm, "AMIC3");
	snd_soc_dapm_ignore_suspend(dapm, "AMIC4");
	snd_soc_dapm_sync(dapm);

#ifdef CONFIG_SND_SOC_OPLUS_PA_MANAGER
	// 2023/08/16  added for audio bring up
	if (pdata->pa_manager == 1) {
		ret = oplus_add_pa_manager_snd_controls(component);
		if (ret < 0) {
			pr_err("%s: add oplus pa manager snd controls failed: %d\n",
				__func__, ret);
			return ret;
		}

		/* 2024/11/28, modify for wcd9378 use damp avoid noise issues */
		if (pdata->wcd_used == WCD9378_DEV_INDEX) {
			snd_soc_dapm_add_routes(dapm, qcom_rx_audio_map, ARRAY_SIZE(qcom_rx_audio_map));
			ret = oplus_add_analog_pa_manager_wcd9378_dapm(dapm);
			if (ret < 0) {
				pr_err("%s: add oplus pa manager wcd9378 dapm failed: %d\n",
					__func__, ret);
				return ret;
			}
			if (pdata->rcv_as_l_spk == 1) {
				set_pa_index_order(pdata->rcv_as_l_spk);
			}
		} else {
			ret = oplus_add_analog_pa_manager_dapm(dapm);
			if (ret < 0) {
				pr_err("%s: add oplus pa manager dapm failed: %d\n",
					__func__, ret);
				return ret;
			}
			if (pdata->rcv_as_l_spk == 1) {
				set_pa_index_order(pdata->rcv_as_l_spk);
			}
		}
	} else {
		/* 2024/11/28, modify for wcd9378 use damp avoid noise issues */
		if (pdata->wcd_used == WCD9378_DEV_INDEX) {
			ret = snd_soc_dapm_add_routes(dapm, qcom_wcd9378_rx_audio_map,
				ARRAY_SIZE(qcom_wcd9378_rx_audio_map));
			if (ret < 0) {
				pr_err("%s: failed to add wcd9378 routes\n", __func__);
				return ret;
			}
		}

		ret = snd_soc_dapm_add_routes(dapm, qcom_rx_audio_map,
			ARRAY_SIZE(qcom_rx_audio_map));
		if (ret < 0) {
			pr_err("%s: failed to add routes\n", __func__);
			return ret;
		}
	}
#endif /* CONFIG_SND_SOC_OPLUS_PA_MANAGER */

	pdata = snd_soc_card_get_drvdata(component->card);
	if (!pdata->codec_root) {
		entry = msm_snd_info_create_subdir(card->module, "codecs",
						 card->proc_root);
		if (!entry) {
			dev_dbg(component->dev, "%s: Cannot create codecs module entry\n",
				 __func__);
			 return 0;
		}
		pdata->codec_root = entry;
	}
	if (pdata->wcd_used == WCD9378_DEV_INDEX) {
		wcd9378_info_create_codec_entry(pdata->codec_root, component);
	} else {
		wcd939x_info_create_codec_entry(pdata->codec_root, component);
		codec_variant = wcd939x_get_codec_variant(component);
		dev_dbg(component->dev, "%s: variant %d\n", __func__, codec_variant);
	}
	if (codec_variant == WCD9395)
		ret = lpass_cdc_rx_set_fir_capability(lpass_cdc_component, true);
	else
		ret = lpass_cdc_rx_set_fir_capability(lpass_cdc_component, false);

	if (ret < 0) {
		dev_err_ratelimited(component->dev, "%s: set fir capability failed: %d\n",
			__func__, ret);
		return ret;
	}
done:
	msm_common_dai_link_init(rtd);

	return ret;
}

static int sun_ssr_enable(struct device *dev, void *data)
{
	struct platform_device *pdev = to_platform_device(dev);
	struct snd_soc_card *card = platform_get_drvdata(pdev);
	struct snd_soc_pcm_runtime *rtd = NULL, *rtd_wcd = NULL, *rtd_wsa = NULL;
	struct msm_asoc_mach_data *pdata = NULL;
	int ret = 0;

	if (!card) {
		dev_err_ratelimited(dev, "%s: card is NULL\n", __func__);
		ret = -EINVAL;
		goto err;
	}

	if (!strcmp(card->name, "sun-stub-snd-card")) {
		/* TODO */
		dev_dbg(dev, "%s: TODO \n", __func__);
	}

	snd_card_notify_user(SND_CARD_STATUS_ONLINE);
	dev_dbg(dev, "%s: setting snd_card to ONLINE\n", __func__);

	pdata = snd_soc_card_get_drvdata(card);
	if (!pdata) {
		dev_dbg(dev, "%s: pdata is NULL \n", __func__);
		goto err;
	}
	rtd_wcd = snd_soc_get_pcm_runtime(card, &card->dai_link[0]);
	if (!rtd_wcd) {
		dev_dbg(dev,
			"%s: snd_soc_get_pcm_runtime for %s failed!\n",
			__func__, card->dai_link[0].name);
	}

	if (pdata->wsa_max_devs > 0) {
		rtd_wsa = snd_soc_get_pcm_runtime(card,
			&card->dai_link[ARRAY_SIZE(msm_rx_cdc_dma_be_dai_links) - 1]);
		if (!rtd_wsa) {
			dev_dbg(dev,
			"%s: snd_soc_get_pcm_runtime for %s failed!\n",
			__func__, card->dai_link[ARRAY_SIZE(msm_rx_cdc_dma_be_dai_links) - 1].name);
		}
	}
	/* set UPD configuration */
	if(!pdata->upd_config.backend_used) {
		dev_dbg(dev,
		"%s: upd- backend_used is NULL\n", __func__);
		goto err;
	}
	if (!strcmp(pdata->upd_config.backend_used, "wsa")) {
		if (!rtd_wsa)
			goto err;
		else
			rtd = rtd_wsa;
	} else if(!strcmp(pdata->upd_config.backend_used, "wcd")) {
		if (!rtd_wcd &&!pdata->wcd_disabled)
			goto err;
		else
			rtd = rtd_wcd;
	} else {
		dev_err_ratelimited(card->dev, "%s: Invalid backend to set UPD config\n",
			__func__);
		goto err;
	}

	msm_set_upd_config(rtd);

err:
	return ret;
}

static void sun_ssr_disable(struct device *dev, void *data)
{
	struct platform_device *pdev = to_platform_device(dev);
	struct snd_soc_card *card = platform_get_drvdata(pdev);

	if (!card) {
		dev_err_ratelimited(dev, "%s: card is NULL\n", __func__);
		return;
	}

	dev_dbg(dev, "%s: setting snd_card to OFFLINE\n", __func__);
	snd_card_notify_user(SND_CARD_STATUS_OFFLINE);

	if (!strcmp(card->name, "sun-stub-snd-card")) {
		/* TODO */
		dev_dbg(dev, "%s: TODO \n", __func__);
	}
}

static const struct snd_event_ops sun_ssr_ops = {
	.enable = sun_ssr_enable,
	.disable = sun_ssr_disable,
};

static int msm_audio_ssr_compare(struct device *dev, void *data)
{
	return dev->of_node && dev->of_node->phandle == *(u32 *)data;
}

static int msm_audio_ssr_register(struct device *dev)
{
	const char *key = "qcom,msm_audio_ssr_devs";
	struct snd_event_clients *clients = NULL;
	u32 *ids;
	int count, i, ret;

	if (!of_property_present(dev->of_node, key))
		return 0;
	count = of_property_count_u32_elems(dev->of_node, key);
	if (count <= 0)
		return -EINVAL;
	ids = devm_kcalloc(dev, count, sizeof(*ids), GFP_KERNEL);
	if (!ids)
		return -ENOMEM;
	ret = of_property_read_u32_array(dev->of_node, key, ids, count);
	if (ret)
		return ret;
	for (i = 0; i < count; i++) {
		struct device_node *node = of_find_node_by_phandle(ids[i]);
		int j;

		if (!node)
			return -EINVAL;
		of_node_put(node);
		for (j = 0; j < i; j++)
			if (ids[i] == ids[j])
				return -EINVAL;
	}

	for (i = 0; i < count; i++)
		snd_event_mstr_add_client(&clients, msm_audio_ssr_compare, &ids[i]);
	ret = snd_event_master_register(dev, &sun_ssr_ops, clients, NULL);
	if (ret)
		return ret;
	ret = snd_event_notify(dev, SND_EVENT_UP);
	if (ret)
		snd_event_master_deregister(dev);
	return ret;
}

struct msm_common_pdata *msm_common_get_pdata(struct snd_soc_card *card)
{
	struct msm_asoc_mach_data *pdata = snd_soc_card_get_drvdata(card);

	if (!pdata)
		return NULL;

	return pdata->common_pdata;
}

void msm_common_set_pdata(struct snd_soc_card *card,
			  struct msm_common_pdata *common_pdata)
{
	struct msm_asoc_mach_data *pdata = snd_soc_card_get_drvdata(card);

	if (!pdata)
		return;

	pdata->common_pdata = common_pdata;
}

static void sun_dmic_release(void *data)
{
	struct sun_dmic *mic = data;
	unsigned int i;

	for (i = 0; i < ARRAY_SIZE(mic->gpio); i++) {
		if (mic->users[i])
			msm_cdc_pinctrl_select_sleep_state(mic->gpio[i]);
		of_node_put(mic->gpio[i]);
	}
#ifdef OPLUS_ARCH_EXTENDS
	for (i = 0; i < ARRAY_SIZE(mic->bias); i++) {
		if (mic->bias[i])
			pinctrl_select_state(mic->pinctrl, mic->off[i]);
		mic->bias[i] = 0;
	}
	if (sun_dmic_power_down(mic))
		pr_err("Failed to release microphone bias supply\n");
#endif
	mutex_destroy(&mic->lock);
}

#ifdef OPLUS_ARCH_EXTENDS
static int sun_dmic_get_supply(struct device *dev, struct sun_dmic *mic)
{
	static const char * const on[] = {
		"dmic0_micbias_pull_high", "dmic1_micbias_pull_high",
	};
	static const char * const off[] = {
		"dmic0_micbias_pull_low", "dmic1_micbias_pull_low",
	};
	u32 uv[2];
	unsigned int i;
	int ret;

	if (!of_property_present(dev->of_node, "oplus,dmic-regulator-config"))
		return 0;

	mic->supply = devm_regulator_get(dev, "oplus,dmic-micb");
	if (IS_ERR(mic->supply))
		return PTR_ERR(mic->supply);
	mic->pinctrl = devm_pinctrl_get(dev);
	if (IS_ERR(mic->pinctrl))
		return PTR_ERR(mic->pinctrl);
	for (i = 0; i < ARRAY_SIZE(mic->bias); i++) {
		mic->on[i] = pinctrl_lookup_state(mic->pinctrl, on[i]);
		if (IS_ERR(mic->on[i]))
			return PTR_ERR(mic->on[i]);
		mic->off[i] = pinctrl_lookup_state(mic->pinctrl, off[i]);
		if (IS_ERR(mic->off[i]))
			return PTR_ERR(mic->off[i]);
	}
	if (!of_property_present(dev->of_node, "oplus,dmic-micb-voltage"))
		return 0;
	ret = of_property_read_u32_array(dev->of_node, "oplus,dmic-micb-voltage", uv, 2);
	if (ret)
		return ret;
	if (uv[0] > uv[1] || uv[1] > INT_MAX)
		return -EINVAL;
	return uv[1] ? regulator_set_voltage(mic->supply, uv[0], uv[1]) : 0;
}
#endif

static int sun_dmic_init(struct device *dev, struct sun_dmic *mic)
{
	static const char * const names[] = {
		"qcom,cdc-dmic01-gpios", "qcom,cdc-dmic23-gpios",
		"qcom,cdc-dmic45-gpios", "qcom,cdc-dmic67-gpios",
	};
	unsigned int i;

#ifdef OPLUS_ARCH_EXTENDS
	int ret = sun_dmic_get_supply(dev, mic);

	if (ret)
		return dev_err_probe(dev, ret, "Failed to prepare microphone supply\n");
#endif
	mutex_init(&mic->lock);
	for (i = 0; i < ARRAY_SIZE(mic->gpio); i++) {
		mic->gpio[i] = of_parse_phandle(dev->of_node, names[i], 0);
		if (mic->gpio[i])
			msm_cdc_pinctrl_set_wakeup_capable(mic->gpio[i], false);
	}
	return devm_add_action_or_reset(dev, sun_dmic_release, mic);
}

static int msm_asoc_machine_probe(struct platform_device *pdev)
{
	struct snd_soc_card *card = NULL;
	struct msm_asoc_mach_data *pdata = NULL;
	int ret = 0;
	const struct of_device_id *match;
#ifdef CONFIG_SND_SOC_SIPA
	u32 pvdd_limit_supported = 0;
#endif /* CONFIG_SND_SOC_SIPA */

	if (!pdev->dev.of_node) {
		dev_err(&pdev->dev, "%s: No platform supplied from device tree\n", __func__);
		return -EINVAL;
	}
	pdata = devm_kzalloc(&pdev->dev,
			sizeof(struct msm_asoc_mach_data), GFP_KERNEL);
	if (!pdata)
		return -ENOMEM;

#ifdef CONFIG_SND_SOC_OPLUS_PA_MANAGER
	// 2023/07/27, Add for pa manager bringup
	ret = of_property_read_u32(pdev->dev.of_node, "oplus,pa_manager",
				&pdata->pa_manager);
	if (!ret) {
		pr_info("%s pa_manager: %d.\n", __func__, pdata->pa_manager);
	} else {
		pr_err("%s not use oplus pa manager.\n", __func__);
		pdata->pa_manager = 0;
	}
	ret = of_property_read_u32(pdev->dev.of_node, "oplus,rcv_as_l_spk",
				&pdata->rcv_as_l_spk);
	if (!ret) {
		pr_info("%s rcv_as_l_spk: %d.\n", __func__, pdata->rcv_as_l_spk);
	} else {
		pr_err("%s rcv_as_l_spk.\n", __func__);
		pdata->rcv_as_l_spk = 0;
	}
#endif /* CONFIG_SND_SOC_OPLUS_PA_MANAGER */

	of_property_read_u32(pdev->dev.of_node,
						"qcom,wcd-disabled",
						&pdata->wcd_disabled);

	/* Get maximum WSA device count for this platform */
	ret = of_property_read_u32(pdev->dev.of_node,
		"qcom,wsa-max-devs", &pdata->wsa_max_devs);
	if (ret) {
		dev_info(&pdev->dev,
		"%s: wsa-max-devs property missing in DT %s, ret = %d\n",
		__func__, pdev->dev.of_node->full_name, ret);
		pdata->wsa_max_devs = 0;
	}

	/* Check if WSA2 Backends were used for dedicated usecase */
	pdata->dedicated_wsa2 = of_find_property(pdev->dev.of_node,
				"qcom,dedicated-wsa2", NULL);

	match = of_match_node(sun_asoc_machine_of_match, pdev->dev.of_node);
	if (!match)
		return -EINVAL;
	card = devm_kzalloc(&pdev->dev, sizeof(*card), GFP_KERNEL);
	if (!card)
		return -ENOMEM;

	if (!strcmp(match->data, "codec")) {
		ret = sun_populate_links(&pdev->dev, card, pdata->wsa_max_devs);
		if (ret)
			return ret;
	} else {
		card->name = "sun-stub-snd-card";
		card->dai_link = devm_kmemdup(&pdev->dev, msm_stub_be_dai_links,
					     sizeof(msm_stub_be_dai_links), GFP_KERNEL);
		if (!card->dai_link)
			return -ENOMEM;
		card->num_links = ARRAY_SIZE(msm_stub_be_dai_links);
	}

	card->dev = &pdev->dev;
	platform_set_drvdata(pdev, card);
	snd_soc_card_set_drvdata(card, pdata);

	ret = snd_soc_of_parse_card_name(card, "qcom,model");
	if (ret) {
		dev_err(&pdev->dev, "%s: parse card name failed, err:%d\n",
			__func__, ret);
		goto err;
	}

	if(!strcmp(match->data, "codec")) {
		ret = snd_soc_of_parse_audio_routing(card, "qcom,audio-routing");
		if (ret) {
			dev_err(&pdev->dev, "%s: parse audio routing failed, err:%d\n",
				__func__, ret);
			goto err;
		}
	}

	ret = msm_populate_dai_link_component_of_node(card);
	if (ret)
		goto err;

	msm_parse_upd_configuration(pdev, pdata);



	pdata->fsa_handle = of_parse_phandle(pdev->dev.of_node,
						"fsa4480-i2c-handle", 0);
	if (!pdata->fsa_handle)
		dev_dbg(&pdev->dev, "property %s not detected in node %s\n",
			"fsa4480-i2c-handle", pdev->dev.of_node->full_name);

	pdata->wcd_usbss_handle = of_parse_phandle(pdev->dev.of_node,
						"wcd939x-i2c-handle", 0);
	if (!pdata->wcd_usbss_handle)
		dev_dbg(&pdev->dev, "property %s not detected in node %s\n",
			"wcd939x-i2c-handle", pdev->dev.of_node->full_name);

	if ((pdata->wcd_usbss_handle) || (pdata->fsa_handle))
		wcd_mbhc_cfg.swap_gnd_mic = msm_usbc_swap_gnd_mic;

#ifdef CONFIG_SND_SOC_SIPA
	ret = of_property_read_u32(pdev->dev.of_node, "si,sia-pvdd-limit-supported", &pvdd_limit_supported);
	if (!ret) {
		pr_info("%s pvdd_limit_supported: %d.\n", __func__, pvdd_limit_supported);
		if(pvdd_limit_supported) {
			ret = soc_aux_init_only_sia81xx(pdev, card);
			if (ret) {
				pr_err("%s add sipa pvdd limit control fail.\n", __func__);
			}
		}
	} else {
		pr_err("%s not use sipa pvdd limit.\n", __func__);
	}
#endif /* CONFIG_SND_SOC_SIPA */

	ret = sun_dmic_init(&pdev->dev, &pdata->dmic);
	if (ret)
		goto err;
	ret = msm_common_snd_init(pdev, card);
	if (ret)
		goto err;

	ret = snd_soc_register_card(card);
	if (ret) {
		dev_err(&pdev->dev, "%s: snd_soc_register_card failed (%d)\n",
			__func__, ret);
		goto err;
	}
	dev_info(&pdev->dev, "%s: Sound card %s registered\n",
		 __func__, card->name);

	ret = msm_audio_ssr_register(&pdev->dev);
	if (ret) {
		snd_soc_unregister_card(card);
		goto err;
	}

#ifdef OPLUS_ARCH_EXTENDS
	oplus_set_sound_card_init_done();
#endif /* OPLUS_ARCH_EXTENDS */

	/* change card status to ONLINE */
	dev_dbg(&pdev->dev, "%s: setting snd_card to ONLINE\n", __func__);
	snd_card_set_card_status(SND_CARD_STATUS_ONLINE);

#if IS_ENABLED(CONFIG_OPLUS_FEATURE_MM_FEEDBACK)
	pr_info("%s: event_id=%u, version:%s\n", __func__, \
			OPLUS_AUDIO_EVENTID_AUDIO_KERNEL_ERR, AUDIO_KERNEL_FB_VERSION);
#endif /* CONFIG_OPLUS_FEATURE_MM_FEEDBACK */

#ifdef OPLUS_ARCH_EXTENDS
/* Add for log */
	dev_info(&pdev->dev, "%s: asoc machine probe done.\n", __func__);
#endif /* OPLUS_ARCH_EXTENDS */

	return 0;
err:
	of_node_put(pdata->wcd_usbss_handle);
	of_node_put(pdata->fsa_handle);
	msm_common_snd_deinit(pdata->common_pdata);
	if (card) {
		snd_soc_card_set_drvdata(card, NULL);
		platform_set_drvdata(pdev, NULL);
	}
	return ret;
}

static void msm_asoc_machine_remove(struct platform_device *pdev)
{
	struct snd_soc_card *card = platform_get_drvdata(pdev);
	struct msm_asoc_mach_data *pdata = NULL;
	struct msm_common_pdata *common_pdata = NULL;

	if (card)
		pdata = snd_soc_card_get_drvdata(card);

	if (pdata)
		common_pdata = pdata->common_pdata;

	snd_event_master_deregister(&pdev->dev);
	snd_soc_unregister_card(card);
	msm_common_snd_deinit(common_pdata);
	if (pdata) {
		of_node_put(pdata->wcd_usbss_handle);
		of_node_put(pdata->fsa_handle);
		pdata->common_pdata = NULL;
	}
	snd_soc_card_set_drvdata(card, NULL);
	platform_set_drvdata(pdev, NULL);
}

static struct platform_driver sun_asoc_machine_driver = {
	.driver = {
		.name = DRV_NAME,
		.owner = THIS_MODULE,
		.pm = &snd_soc_pm_ops,
		.of_match_table = sun_asoc_machine_of_match,
		.suppress_bind_attrs = true,
	},
	.probe = msm_asoc_machine_probe,
	.remove = msm_asoc_machine_remove,
};

static int __init msm_asoc_machine_init(void)
{
	int ret = snd_card_sysfs_init();

	if (ret)
		return ret;
	ret = platform_driver_register(&sun_asoc_machine_driver);
	if (ret)
		snd_card_sysfs_exit();
	return ret;
}
module_init(msm_asoc_machine_init);

static void __exit msm_asoc_machine_exit(void)
{
	platform_driver_unregister(&sun_asoc_machine_driver);
	snd_card_sysfs_exit();
}
module_exit(msm_asoc_machine_exit);

#ifndef CONFIG_AUDIO_BTFM_PROXY
MODULE_SOFTDEP("pre: bt_fm_slim");
#else
MODULE_SOFTDEP("pre: btfmcodec");
#endif
MODULE_DESCRIPTION("ALSA SoC msm");
MODULE_LICENSE("GPL v2");
MODULE_ALIAS("platform:" DRV_NAME);
MODULE_DEVICE_TABLE(of, sun_asoc_machine_of_match);
