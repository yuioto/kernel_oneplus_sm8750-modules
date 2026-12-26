// SPDX-License-Identifier: GPL-2.0
/*
 * Qualcomm Peripheral Image Loader for Q6V5
 *
 * Copyright (C) 2016-2018 Linaro Ltd.
 * Copyright (C) 2014 Sony Mobile Communications AB
 * Copyright (c) 2012-2013, The Linux Foundation. All rights reserved.
 * Copyright (c) 2024-2025, Qualcomm Innovation Center, Inc. All rights reserved.
 */
#include <linux/cleanup.h>
#include <linux/glob.h>
#include <linux/kernel.h>
#include <linux/platform_device.h>
#include <linux/interconnect.h>
#include <linux/interrupt.h>
#include <linux/module.h>
#include <linux/soc/qcom/qcom_aoss.h>
#include <linux/soc/qcom/smem.h>
#include <linux/soc/qcom/smem_state.h>
#include <linux/remoteproc.h>
#include <linux/delay.h>

#include "qcom_common.h"
#include "qcom_q6v5.h"
#include <trace/events/rproc_qcom.h>

#define Q6V5_LOAD_STATE_MSG_LEN	64
#define Q6V5_PANIC_DELAY_MS	200

#if IS_ENABLED(CONFIG_OPLUS_FEATURE_MM_FEEDBACK)
#include <soc/oplus/system/oplus_mm_kevent_fb.h>
#define REMOTEPROC_ADSP "remoteproc-adsp"
#endif /* CONFIG_OPLUS_FEATURE_MM_FEEDBACK */

#ifdef OPLUS_FEATURE_MODEM_MINIDUMP
#include <linux/string.h>
#define MAX_REASON_LEN 300
#define MAX_DEVICE_NAME 32
struct dev_crash_report_work {
	struct work_struct  work;
	struct device *crash_dev;
	char   device_name[MAX_DEVICE_NAME];
	char   crash_reason[MAX_REASON_LEN];
};

static struct workqueue_struct *crash_report_workqueue;
#endif

#ifdef OPLUS_FEATURE_MODEM_MINIDUMP
//Add for customized subsystem ramdump to skip generate dump cause by SAU
#define MAX_MODEM_SSR_REASON_LEN   256U
#define REMOTEPROC_MSS "remoteproc-mss"
extern bool SKIP_GENERATE_RAMDUMP;
extern void mdmreason_set(char * buf);
#endif

#ifdef OPLUS_FEATURE_MODEM_MINIDUMP
unsigned int getBKDRHash(char *str, unsigned int len)
{
	unsigned int seed = 131; /* 31 131 1313 13131 131313 etc.. */
	unsigned int hash = 0;
	unsigned int i    = 0;
	if (str == NULL) {
		return 0;
	}
	for(i = 0; i < len; str++, i++) {
		hash = (hash * seed) + (*str);
	}
	return hash;
}
EXPORT_SYMBOL(getBKDRHash);

static void __modem_send_uevent(struct device *dev, char *reason)
{
	int ret_val;
	char modem_event[] = "MODEM_EVENT=modem_failure";
	char modem_reason[MAX_REASON_LEN] = {0};
	char modem_hashreason[MAX_REASON_LEN] = {0};
	char *envp[4];
	unsigned int hashid = 0;

	envp[0] = (char *)&modem_event;
	if (reason && reason[0]) {
		snprintf(modem_reason, sizeof(modem_reason), "MODEM_REASON=%s", reason);
	} else {
	    snprintf(modem_reason, sizeof(modem_reason), "MODEM_REASON=unkown");
	}
	modem_reason[MAX_REASON_LEN - 1] = 0;
	envp[1] = (char *)&modem_reason;

	hashid = getBKDRHash(reason, strlen(reason));
	snprintf(modem_hashreason, sizeof(modem_hashreason), "MODEM_HASH_REASON=fid:%u;cause:%s", hashid, reason);
	modem_hashreason[MAX_REASON_LEN - 1] = 0;
	pr_info("__subsystem_send_uevent: modem_hashreason: %s\n", modem_hashreason);
	envp[2] = (char *)&modem_hashreason;

	envp[3] = 0;

	if (dev) {
		ret_val = kobject_uevent_env(&(dev->kobj), KOBJ_CHANGE, envp);
		if (!ret_val) {
			pr_info("modem crash:kobject_uevent_env success!\n");
		} else {
			pr_info("modem crash:kobject_uevent_env fail,error=%d!\n", ret_val);
		}
	}

	return;
}

#if IS_ENABLED(CONFIG_OPLUS_FEATURE_MM_FEEDBACK)
static void __adsp_send_uevent(struct device *dev, char *reason)
{
	int ret_val;
	char adsp_event[] = "ADSP_EVENT=adsp_crash";
	char adsp_reason[MAX_REASON_LEN] = {0};
	char *envp[3];

	envp[0] = (char *)&adsp_event;
	if (reason && reason[0]) {
		snprintf(adsp_reason, sizeof(adsp_reason), "ADSP_REASON=%s", reason);
	} else {
	    snprintf(adsp_reason, sizeof(adsp_reason), "ADSP_REASON=unkown");
	}
	adsp_reason[MAX_REASON_LEN - 1] = 0;
	envp[1] = (char *)&adsp_reason;
	envp[2] = 0;

	if (dev) {
		ret_val = kobject_uevent_env(&(dev->kobj), KOBJ_CHANGE, envp);
		if (!ret_val) {
			pr_info("adsp_crash:kobject_uevent_env success!\n");
		} else {
			pr_info("adsp_crash:kobject_uevent_env fail,error=%d!\n", ret_val);
		}
	}
}

#endif

static void subsystem_send_uevent(struct work_struct *wk)
{
	struct dev_crash_report_work *report = container_of(wk, struct dev_crash_report_work, work);

	if (strstr(report->device_name, REMOTEPROC_MSS))
		__modem_send_uevent(report->crash_dev, report->crash_reason);
#if IS_ENABLED(CONFIG_OPLUS_FEATURE_MM_FEEDBACK)
	else if (strstr(report->device_name, REMOTEPROC_ADSP))
		__adsp_send_uevent(report->crash_dev, report->crash_reason);
#endif
	put_device(report->crash_dev);
	kfree(report);
}

void subsystem_schedule_crash_uevent_work(struct device *dev, const char *device_name, char *reason)
{
	struct dev_crash_report_work *report;

	if (!dev || !device_name)
		return;
	report = kzalloc(sizeof(*report), GFP_ATOMIC);
	if (!report)
		return;

	INIT_WORK(&report->work, subsystem_send_uevent);
	report->crash_dev = get_device(dev);
	strscpy(report->device_name, device_name, sizeof(report->device_name));
	if (reason)
		strscpy(report->crash_reason, reason, sizeof(report->crash_reason));

	if (!queue_work(crash_report_workqueue, &report->work)) {
		put_device(report->crash_dev);
		kfree(report);
	}
}
EXPORT_SYMBOL(subsystem_schedule_crash_uevent_work);

static int __init q6v5_report_init(void)
{
	crash_report_workqueue = alloc_ordered_workqueue("crash_report_workqueue", 0);
	return crash_report_workqueue ? 0 : -ENOMEM;
}
module_init(q6v5_report_init);

static void __exit q6v5_report_exit(void)
{
	destroy_workqueue(crash_report_workqueue);
}
module_exit(q6v5_report_exit);
#endif


static int q6v5_load_state_toggle(struct qcom_q6v5 *q6v5, bool enable)
{
	int ret;

	if (!q6v5->qmp)
		return 0;

	ret = qmp_send(q6v5->qmp, "{class: image, res: load_state, name: %s, val: %s}",
		       q6v5->load_state, enable ? "on" : "off");
	if (ret)
		dev_err(q6v5->dev, "failed to toggle load state\n");

	return ret;
}

/**
 * qcom_q6v5_prepare() - reinitialize the qcom_q6v5 context before start
 * @q6v5:	reference to qcom_q6v5 context to be reinitialized
 *
 * Return: 0 on success, negative errno on failure
 */
int qcom_q6v5_prepare(struct qcom_q6v5 *q6v5)
{
	int ret;

	if (q6v5->always_ssr) {
		q6v5->rproc->recovery_disabled = true;
		q6v5->always_ssr = false;
	}

	ret = icc_set_bw(q6v5->path, UINT_MAX, UINT_MAX);
	if (ret < 0) {
		dev_err(q6v5->dev, "failed to set bandwidth request\n");
		return ret;
	}

	ret = q6v5_load_state_toggle(q6v5, true);
	if (ret) {
		icc_set_bw(q6v5->path, 0, 0);
		return ret;
	}

	reinit_completion(&q6v5->start_done);
	reinit_completion(&q6v5->stop_done);

	WRITE_ONCE(q6v5->handover_issued, false);
	smp_store_release(&q6v5->running, true);

	enable_irq(q6v5->handover_irq);

	return 0;
}
EXPORT_SYMBOL_GPL(qcom_q6v5_prepare);

/**
 * qcom_q6v5_unprepare() - unprepare the qcom_q6v5 context after stop
 * @q6v5:	reference to qcom_q6v5 context to be unprepared
 *
 * Return: 0 on success, 1 if handover hasn't yet been called
 */
int qcom_q6v5_unprepare(struct qcom_q6v5 *q6v5)
{
	WRITE_ONCE(q6v5->running, false);
	disable_irq(q6v5->handover_irq);
	q6v5_load_state_toggle(q6v5, false);

	/* Disable interconnect vote, in case handover never happened */
	icc_set_bw(q6v5->path, 0, 0);

	return !q6v5->handover_issued;
}
EXPORT_SYMBOL_GPL(qcom_q6v5_unprepare);

void qcom_q6v5_register_ssr_subdev(struct qcom_q6v5 *q6v5, struct rproc_subdev *ssr_subdev)
{
	smp_store_release(&q6v5->ssr_subdev, ssr_subdev);
}
EXPORT_SYMBOL_GPL(qcom_q6v5_register_ssr_subdev);

void qcom_q6v5_register_glink_subdev(struct qcom_q6v5 *q6v5, struct rproc_subdev *glink_subdev)
{
	q6v5->glink_subdev = glink_subdev;
}
EXPORT_SYMBOL_GPL(qcom_q6v5_register_glink_subdev);

static char *q6v5_read_message(unsigned int host, unsigned int item)
{
	size_t len;
	const char *msg;

	msg = qcom_smem_get(host, item, &len);
	if (IS_ERR_OR_NULL(msg) || !len || !READ_ONCE(*msg))
		return NULL;

	return kstrndup(msg, min_t(size_t, len, PAGE_SIZE - 1),
			GFP_KERNEL | __GFP_NORETRY | __GFP_NOWARN);
}

static void qcom_q6v5_crash_handler_work(struct work_struct *work)
{
	struct qcom_q6v5 *q6v5 = container_of(work, struct qcom_q6v5, crash_handler);
	struct rproc *rproc = q6v5->rproc;
	struct rproc_subdev *subdev;
	int votes;

	mutex_lock(&rproc->lock);
	votes = atomic_read(&rproc->power);
	if (votes == 0 || q6v5->crash_seq != q6v5->seq) {
		mutex_unlock(&rproc->lock);
		return;
	}

	rproc->state = RPROC_CRASHED;
	list_for_each_entry_reverse(subdev, &rproc->subdevs, node) {
		/*
		 * Debug requirement from glink to not clean up their
		 * data when SSR is not enabled for a remoteproc.
		 */
		if (subdev->stop && subdev != q6v5->glink_subdev)
			subdev->stop(subdev, true);
	}

	mutex_unlock(&rproc->lock);

	/*
	 * Temporary workaround until ramdump userspace application calls
	 * sync() and fclose() on attempting the dump.
	 */
	msleep(100);

#ifdef OPLUS_FEATURE_MODEM_MINIDUMP
	if (strstr(rproc->name, REMOTEPROC_MSS)) {
		char *msg __free(kfree) = q6v5_read_message(QCOM_SMEM_HOST_ANY, q6v5->crash_reason);

		panic("Panicking, remoteproc %s crashed reason: %s\n",
		      rproc->name, msg ?: "Unknown reason!");
	}
#endif
	panic("Panicking, remoteproc %s crashed\n", rproc->name);
}

static inline void qcom_q6v5_conditional_recovery(struct qcom_q6v5 *q6v5, const char *msg)
{
	struct q6v5_ssr_reasons *reasons = q6v5_get_reasons(q6v5);
	struct string_node *cur;

	if (!q6v5->rproc->recovery_disabled)
		return;

	mutex_lock(&reasons->lock);
	list_for_each_entry(cur, &reasons->head.list, list) {
		if (!strcmp(cur->str, msg) || glob_match(cur->str, msg)) {
			q6v5->rproc->recovery_disabled = false;
			q6v5->always_ssr = true;
			break;
		}
	}
	mutex_unlock(&reasons->lock);
}

static void q6v5_notify_ssr(struct qcom_q6v5 *q6v5)
{
	struct rproc_subdev *subdev = smp_load_acquire(&q6v5->ssr_subdev);

	if (subdev)
		qcom_notify_early_ssr_clients(subdev);
}

#ifdef OPLUS_FEATURE_MODEM_MINIDUMP
static void q6v5_report_reason(struct qcom_q6v5 *q6v5, const char *msg)
{
	const char *name = q6v5->rproc->name;
	char reason[MAX_MODEM_SSR_REASON_LEN] = {};

	if (msg)
		strscpy(reason, msg, sizeof(reason));

	if (strstr(name, REMOTEPROC_MSS)) {
		if (reason[0])
			mdmreason_set(reason);
		WRITE_ONCE(SKIP_GENERATE_RAMDUMP,
			   !!strstr(reason, "OPLUS_MODEM_NO_RAMDUMP_EXPECTED") ||
			   !!strstr(reason, "oplusmsg:go_to_error_fatal"));
		subsystem_schedule_crash_uevent_work(q6v5->dev, name, reason);
	}
#if IS_ENABLED(CONFIG_OPLUS_FEATURE_MM_FEEDBACK)
	if (strstr(name, REMOTEPROC_ADSP))
		subsystem_schedule_crash_uevent_work(q6v5->dev, name, reason);
#endif
}
#endif

static irqreturn_t q6v5_crash_interrupt(struct qcom_q6v5 *q6v5, enum rproc_crash_type type)
{
	bool watchdog = type == RPROC_WATCHDOG;
	char *msg __free(kfree) = NULL;
	char *stack __free(kfree) = NULL;
	const char *reason;

	if (q6v5->early_boot && !completion_done(&q6v5->subsys_booted))
		complete(&q6v5->subsys_booted);

	/* A watchdog and a fatal IRQ can describe the same restart. */
	if (!xchg(&q6v5->running, false)) {
		if (watchdog)
			complete(&q6v5->stop_done);
		return IRQ_HANDLED;
	}

	q6v5->crash_seq = q6v5->seq;
	msg = q6v5_read_message(QCOM_SMEM_HOST_ANY, q6v5->crash_reason);
	reason = msg ?: (watchdog ? "watchdog without message" : "fatal error without message");
	dev_err(q6v5->dev, "%s: %s\n", watchdog ? "watchdog" : "fatal error", reason);
	if (msg)
		qcom_q6v5_conditional_recovery(q6v5, msg);

	q6v5_notify_ssr(q6v5);
	if (q6v5->rproc->recovery_disabled)
		panic("Panicking, remoteproc %s crashed reason: %s\n", q6v5->rproc->name, reason);

#ifdef OPLUS_FEATURE_MODEM_MINIDUMP
	q6v5_report_reason(q6v5, msg);
#endif
	if (q6v5->crash_stack)
		stack = q6v5_read_message(q6v5->smem_host_id, q6v5->crash_stack);

	/* The remoteproc core holds the parent awake throughout recovery. */
	rproc_report_crash(q6v5->rproc, type);

#if IS_ENABLED(CONFIG_OPLUS_FEATURE_MM_FEEDBACK)
	if (strstr(q6v5->rproc->name, REMOTEPROC_ADSP)) {
		if (strstr(reason, "err_inject_crash"))
			mm_fb_audio_kevent_named(OPLUS_AUDIO_EVENTID_DAEMON,
				MM_FB_KEY_RATELIMIT_5MIN,
				"FieldData@@%s$$detailData@@audio$$module@@adsp", reason);
		else
			mm_fb_audio_kevent_named(OPLUS_AUDIO_EVENTID_ADSP_CRASH,
				MM_FB_KEY_RATELIMIT_5MIN,
				"FieldData@@%s$$detailData@@audio$$module@@adsp", reason);
	}
#endif
	if (stack)
		dev_err(q6v5->dev, "%s\n", stack);
	trace_rproc_qcom_event(dev_name(q6v5->dev), watchdog ? "q6v5_wdog" : "q6v5_fatal", reason);
	return IRQ_HANDLED;
}

static irqreturn_t q6v5_wdog_interrupt(int irq, void *data)
{
	return q6v5_crash_interrupt(data, RPROC_WATCHDOG);
}

static irqreturn_t q6v5_fatal_interrupt(int irq, void *data)
{
	return q6v5_crash_interrupt(data, RPROC_FATAL_ERROR);
}

static irqreturn_t q6v5_ready_interrupt(int irq, void *data)
{
	struct qcom_q6v5 *q6v5 = data;

	complete(&q6v5->start_done);

	if (q6v5->early_boot && !completion_done(&q6v5->subsys_booted))
		complete(&q6v5->subsys_booted);

	return IRQ_HANDLED;
}

/**
 * qcom_q6v5_wait_for_start() - wait for remote processor start signal
 * @q6v5:	reference to qcom_q6v5 context
 * @timeout:	timeout to wait for the event, in jiffies
 *
 * Pair prepare with exactly one unprepare, including a failed start.
 *
 * Return: 0 on success, -ETIMEDOUT on timeout
 */
int qcom_q6v5_wait_for_start(struct qcom_q6v5 *q6v5, int timeout)
{
	if (wait_for_completion_timeout(&q6v5->start_done, timeout))
		return 0;

	WRITE_ONCE(q6v5->running, false);
	return -ETIMEDOUT;
}
EXPORT_SYMBOL_GPL(qcom_q6v5_wait_for_start);

static irqreturn_t q6v5_handover_interrupt(int irq, void *data)
{
	struct qcom_q6v5 *q6v5 = data;

	if (READ_ONCE(q6v5->handover_issued) || !smp_load_acquire(&q6v5->running))
		return IRQ_HANDLED;

	if (q6v5->handover)
		q6v5->handover(q6v5);

	if (q6v5->early_boot && !completion_done(&q6v5->subsys_booted))
		complete(&q6v5->subsys_booted);

	icc_set_bw(q6v5->path, 0, 0);

	smp_store_release(&q6v5->handover_issued, true);

	return IRQ_HANDLED;
}

static irqreturn_t q6v5_stop_interrupt(int irq, void *data)
{
	struct qcom_q6v5 *q6v5 = data;

	complete(&q6v5->stop_done);

	return IRQ_HANDLED;
}

/**
 * qcom_q6v5_request_stop() - request the remote processor to stop
 * @q6v5:	reference to qcom_q6v5 context
 * @sysmon:	reference to the remote's sysmon instance, or NULL
 *
 * Return: 0 on success, negative errno on failure
 */
int qcom_q6v5_request_stop(struct qcom_q6v5 *q6v5, struct qcom_sysmon *sysmon)
{
	int ret, clear_ret;

	WRITE_ONCE(q6v5->running, false);

	/* Don't perform SMP2P dance if remote isn't running */
	if (qcom_sysmon_shutdown_acked(sysmon) || (q6v5->rproc->state != RPROC_RUNNING))
		return 0;

	ret = qcom_smem_state_update_bits(q6v5->state, BIT(q6v5->stop_bit),
					  BIT(q6v5->stop_bit));
	if (ret)
		return ret;

	if (!wait_for_completion_timeout(&q6v5->stop_done, 5 * HZ))
		ret = -ETIMEDOUT;

	clear_ret = qcom_smem_state_update_bits(q6v5->state, BIT(q6v5->stop_bit), 0);
	return ret ?: clear_ret;
}
EXPORT_SYMBOL_GPL(qcom_q6v5_request_stop);

/**
 * qcom_q6v5_panic() - panic handler to invoke a stop on the remote
 * @q6v5:	reference to qcom_q6v5 context
 *
 * Set the stop bit and sleep in order to allow the remote processor to flush
 * its caches etc for post mortem debugging.
 *
 * Return: 200ms
 */
unsigned long qcom_q6v5_panic(struct qcom_q6v5 *q6v5)
{
	qcom_smem_state_update_bits(q6v5->state,
				    BIT(q6v5->stop_bit), BIT(q6v5->stop_bit));

	return Q6V5_PANIC_DELAY_MS;
}
EXPORT_SYMBOL_GPL(qcom_q6v5_panic);

static irqreturn_t q6v5_pong_interrupt(int irq, void *data)
{
	struct qcom_q6v5 *q6v5 = NULL;

	q6v5 = data;

	if (!q6v5) {
		pr_err("Could not get driver data\n");
		return -ENODEV;
	}

	complete(&q6v5->ping_done);

	return IRQ_HANDLED;
}

int ping_subsystem(struct qcom_q6v5 *q6v5)
{
	int ret = -ETIMEDOUT;
	int ping_failed = 0;

	reinit_completion(&q6v5->ping_done);

	/* Set master kernel Ping bit */
	ret = qcom_smem_state_update_bits(q6v5->ping_state,
			    BIT(q6v5->ping_bit),
			    BIT(q6v5->ping_bit));
	if (ret) {
		dev_err(q6v5->dev, "Failed to update ping bits\n");
		return ret;
	}

	ret = wait_for_completion_timeout(&q6v5->ping_done, msecs_to_jiffies(PING_TIMEOUT));
	if (!ret) {
		ping_failed = -ETIMEDOUT;
		dev_err(q6v5->dev, "Failed to get back pong\n");
	}


	/* Clear ping bit master kernel */
	ret = qcom_smem_state_update_bits(q6v5->ping_state,
			    BIT(q6v5->ping_bit),
			    0);
	if (ret) {
		pr_err("Failed to clear master kernel bits\n");
		return ret;
	}
	if (ping_failed)
		return ping_failed;

	return ret;

}
EXPORT_SYMBOL_GPL(ping_subsystem);

int ping_subsystem_init(struct qcom_q6v5 *q6v5, struct platform_device *pdev)
{
	int irq, ret;

	if (!q6v5)
		return -ENODEV;

	q6v5->ping_state = devm_qcom_smem_state_get(&pdev->dev, "ping", &q6v5->ping_bit);
	if (IS_ERR(q6v5->ping_state))
		return dev_err_probe(&pdev->dev, PTR_ERR(q6v5->ping_state),
				     "failed to acquire ping state\n");
	if (q6v5->ping_bit >= 32)
		return -EINVAL;

	irq = platform_get_irq_byname(pdev, "pong");
	if (irq < 0)
		return irq;

	init_completion(&q6v5->ping_done);
	ret = devm_request_threaded_irq(&pdev->dev, irq, NULL, q6v5_pong_interrupt,
					IRQF_TRIGGER_RISING | IRQF_ONESHOT,
					"q6v5 pong", q6v5);
	if (ret)
		return dev_err_probe(&pdev->dev, ret, "failed to acquire pong IRQ\n");

	q6v5->pong_irq = irq;
	return 0;
}
EXPORT_SYMBOL_GPL(ping_subsystem_init);

static void q6v5_release_reasons(void *data)
{
	q6v5_clear_reasons(data);
}

static void q6v5_release_runtime(void *data)
{
	struct qcom_q6v5 *q6v5 = data;

	cancel_work_sync(&q6v5->crash_handler);
	qmp_put(q6v5->qmp);
	q6v5->qmp = NULL;
}

static int q6v5_init_resources(struct qcom_q6v5 *q6v5, struct platform_device *pdev,
			       struct rproc *rproc, int crash_reason, int crash_stack,
			       unsigned int smem_host_id, const char *load_state, bool early_boot,
			       void (*handover)(struct qcom_q6v5 *q6v5))
{
	struct q6v5_ssr_reasons *reasons;
	int ret;

	q6v5->rproc = rproc;
	q6v5->dev = &pdev->dev;
	q6v5->crash_reason = crash_reason;
	q6v5->crash_stack = crash_stack;
	q6v5->smem_host_id = smem_host_id;
	q6v5->handover = handover;
	q6v5->early_boot = early_boot;
	q6v5->ssr_subdev = NULL;

	q6v5->pong_irq = -1;
	q6v5->qmp = NULL;
	init_completion(&q6v5->start_done);
	init_completion(&q6v5->stop_done);
	init_completion(&q6v5->subsys_booted);
	INIT_WORK(&q6v5->crash_handler, qcom_q6v5_crash_handler_work);

	reasons = devm_kzalloc(q6v5->dev, sizeof(*reasons), GFP_KERNEL);
	if (!reasons)
		return -ENOMEM;
	mutex_init(&reasons->lock);
	INIT_LIST_HEAD(&reasons->head.list);
	q6v5->always_ssr_reasons = &reasons->head;
	ret = devm_add_action_or_reset(q6v5->dev, q6v5_release_reasons, reasons);
	if (ret)
		return ret;

	ret = devm_add_action_or_reset(q6v5->dev, q6v5_release_runtime, q6v5);
	if (ret)
		return ret;

	q6v5->state = devm_qcom_smem_state_get(&pdev->dev, "stop", &q6v5->stop_bit);
	if (IS_ERR(q6v5->state)) {
		dev_err(&pdev->dev, "failed to acquire stop state\n");
		return PTR_ERR(q6v5->state);
	}
	if (q6v5->stop_bit >= 32)
		return -EINVAL;

	q6v5->load_state = devm_kstrdup_const(&pdev->dev, load_state, GFP_KERNEL);
	q6v5->qmp = qmp_get(&pdev->dev);
	if (IS_ERR(q6v5->qmp)) {
		if (PTR_ERR(q6v5->qmp) != -ENODEV)
			return dev_err_probe(&pdev->dev, PTR_ERR(q6v5->qmp),
					     "failed to acquire load state\n");
		q6v5->qmp = NULL;
	} else if (!q6v5->load_state) {
		if (!load_state)
			dev_err(&pdev->dev, "load state resource string empty\n");

		return load_state ? -ENOMEM : -EINVAL;
	}

	q6v5->path = devm_of_icc_get(&pdev->dev, "rproc_ddr");
	if (IS_ERR(q6v5->path)) {
		if (PTR_ERR(q6v5->path) != -ENODATA) {
			return dev_err_probe(&pdev->dev, PTR_ERR(q6v5->path),
				     "failed to acquire rproc_ddr interconnect path\n");
		}
		q6v5->path = NULL;
	}

	q6v5->crypto_path = devm_of_icc_get(&pdev->dev, "crypto_ddr");
	if (IS_ERR(q6v5->crypto_path)) {
		if (PTR_ERR(q6v5->crypto_path) != -ENODATA) {
			return dev_err_probe(&pdev->dev, PTR_ERR(q6v5->crypto_path),
				     "failed to acquire crypto_ddr interconnect path\n");
		}
		q6v5->crypto_path = NULL;
	}

	q6v5->wdog_irq = platform_get_irq_byname(pdev, "wdog");
	if (q6v5->wdog_irq < 0)
		return q6v5->wdog_irq;

	ret = devm_request_threaded_irq(&pdev->dev, q6v5->wdog_irq,
					NULL, q6v5_wdog_interrupt,
					IRQF_TRIGGER_RISING | IRQF_ONESHOT,
					"q6v5 wdog", q6v5);
	if (ret) {
		dev_err(&pdev->dev, "failed to acquire wdog IRQ\n");
		return ret;
	}

	q6v5->fatal_irq = platform_get_irq_byname(pdev, "fatal");
	if (q6v5->fatal_irq < 0)
		return q6v5->fatal_irq;

	ret = devm_request_threaded_irq(&pdev->dev, q6v5->fatal_irq,
					NULL, q6v5_fatal_interrupt,
					IRQF_TRIGGER_RISING | IRQF_ONESHOT,
					"q6v5 fatal", q6v5);
	if (ret) {
		dev_err(&pdev->dev, "failed to acquire fatal IRQ\n");
		return ret;
	}

	q6v5->ready_irq = platform_get_irq_byname(pdev, "ready");
	if (q6v5->ready_irq < 0)
		return q6v5->ready_irq;

	ret = devm_request_threaded_irq(&pdev->dev, q6v5->ready_irq,
					NULL, q6v5_ready_interrupt,
					IRQF_TRIGGER_RISING | IRQF_ONESHOT,
					"q6v5 ready", q6v5);
	if (ret) {
		dev_err(&pdev->dev, "failed to acquire ready IRQ\n");
		return ret;
	}

	q6v5->handover_irq = platform_get_irq_byname(pdev, "handover");
	if (q6v5->handover_irq < 0)
		return q6v5->handover_irq;

	ret = devm_request_threaded_irq(&pdev->dev, q6v5->handover_irq,
					NULL, q6v5_handover_interrupt,
					IRQF_TRIGGER_RISING | IRQF_ONESHOT | IRQF_NO_AUTOEN,
					"q6v5 handover", q6v5);
	if (ret) {
		dev_err(&pdev->dev, "failed to acquire handover IRQ\n");
		return ret;
	}

	q6v5->stop_irq = platform_get_irq_byname(pdev, "stop-ack");
	if (q6v5->stop_irq < 0)
		return q6v5->stop_irq;

	ret = devm_request_threaded_irq(&pdev->dev, q6v5->stop_irq,
					NULL, q6v5_stop_interrupt,
					IRQF_TRIGGER_RISING | IRQF_ONESHOT,
					"q6v5 stop", q6v5);
	if (ret) {
		dev_err(&pdev->dev, "failed to acquire stop-ack IRQ\n");
		return ret;
	}


	return 0;
}

/**
 * qcom_q6v5_init() - initializer of the q6v5 common struct
 * @q6v5:	handle to be initialized
 * @pdev:	platform_device reference for acquiring resources
 * @rproc:	associated remoteproc instance
 * @crash_reason: SMEM id for crash reason string, or 0 if none
 * @load_state: load state resource string
 * @handover:	function to be called when proxy resources should be released
 *
 * Return: 0 on success, negative errno on failure
 */
int qcom_q6v5_init(struct qcom_q6v5 *q6v5, struct platform_device *pdev,
		   struct rproc *rproc,  int crash_reason, int crash_stack,
		   unsigned int smem_host_id, const char *load_state, bool early_boot,
		   void (*handover)(struct qcom_q6v5 *q6v5))
{
	int ret;

	if (!devres_open_group(&pdev->dev, q6v5, GFP_KERNEL))
		return -ENOMEM;

	ret = q6v5_init_resources(q6v5, pdev, rproc, crash_reason, crash_stack,
				   smem_host_id, load_state, early_boot, handover);
	if (ret)
		devres_release_group(&pdev->dev, q6v5);
	else
		devres_close_group(&pdev->dev, q6v5);

	return ret;
}
EXPORT_SYMBOL_GPL(qcom_q6v5_init);

/**
 * qcom_q6v5_deinit() - deinitialize the q6v5 common struct
 * @q6v5:	reference to qcom_q6v5 context to be deinitialized
 */
void qcom_q6v5_deinit(struct qcom_q6v5 *q6v5)
{
	if (q6v5->pong_irq >= 0) {
		devm_free_irq(q6v5->dev, q6v5->pong_irq, q6v5);
		q6v5->pong_irq = -1;
	}
	devres_release_group(q6v5->dev, q6v5);
}
EXPORT_SYMBOL_GPL(qcom_q6v5_deinit);

MODULE_LICENSE("GPL v2");
MODULE_DESCRIPTION("Qualcomm Peripheral Image Loader for Q6V5");
