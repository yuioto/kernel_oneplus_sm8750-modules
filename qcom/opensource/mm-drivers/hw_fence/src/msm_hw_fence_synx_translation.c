// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2023-2024 Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/types.h>
#include <linux/slab.h>
#include <synx_api.h>
#include <synx_hwfence.h>
#include <synx_interop.h>
#include "msm_hw_fence.h"
#include "hw_fence_drv_priv.h"
#include "hw_fence_drv_utils.h"
#include "hw_fence_drv_debug.h"
#include "hw_fence_drv_interop.h"

/**
 * MAX_SUPPORTED_DPU0: Maximum number of dpu clients supported
 * MAX_SUPPORTED_TEST: Maximum number of validation clients supported
 */
#define MAX_SUPPORTED_DPU0 (HW_FENCE_CLIENT_ID_CTL5 - HW_FENCE_CLIENT_ID_CTL0)
#define MAX_SUPPORTED_TEST (HW_FENCE_CLIENT_ID_VAL6 - HW_FENCE_CLIENT_ID_VAL0)

static enum hw_fence_client_id _get_hw_fence_client_id(enum synx_client_id synx_client_id)
{
	enum hw_fence_client_id hw_fence_client_id;

	switch ((int)synx_client_id) {
	case SYNX_CLIENT_HW_FENCE_GFX_CTX0:
		hw_fence_client_id = HW_FENCE_CLIENT_ID_CTX0;
		break;
	case SYNX_CLIENT_HW_FENCE_IPE_CTX0 ... SYNX_CLIENT_HW_FENCE_IPE_CTX0 +
			SYNX_MAX_SIGNAL_PER_CLIENT - 1:
		hw_fence_client_id = synx_client_id - SYNX_CLIENT_HW_FENCE_IPE_CTX0 +
			HW_FENCE_CLIENT_ID_IPE;
		break;
	case SYNX_CLIENT_HW_FENCE_VID_CTX0 ... SYNX_CLIENT_HW_FENCE_VID_CTX0 +
			SYNX_MAX_SIGNAL_PER_CLIENT - 1:
		hw_fence_client_id = synx_client_id - SYNX_CLIENT_HW_FENCE_VID_CTX0 +
			HW_FENCE_CLIENT_ID_VPU;
		break;
	case SYNX_CLIENT_HW_FENCE_DPU0_CTL0 ... SYNX_CLIENT_HW_FENCE_DPU0_CTL0 + MAX_SUPPORTED_DPU0:
		hw_fence_client_id = synx_client_id - SYNX_CLIENT_HW_FENCE_DPU0_CTL0 +
			HW_FENCE_CLIENT_ID_CTL0;
		break;
	case SYNX_CLIENT_HW_FENCE_IPA_CTX0 ... SYNX_CLIENT_HW_FENCE_IPA_CTX0 +
			SYNX_MAX_SIGNAL_PER_CLIENT - 1:
		hw_fence_client_id = synx_client_id - SYNX_CLIENT_HW_FENCE_IPA_CTX0 +
			HW_FENCE_CLIENT_ID_IPA;
		break;
	case SYNX_CLIENT_HW_FENCE_IFE0_CTX0 ... SYNX_CLIENT_HW_FENCE_IFE11_CTX0 +
			SYNX_MAX_SIGNAL_PER_CLIENT - 1:
		hw_fence_client_id = synx_client_id - SYNX_CLIENT_HW_FENCE_IFE0_CTX0 +
			HW_FENCE_CLIENT_ID_IFE0;
		break;
	case SYNX_CLIENT_HW_FENCE_TEST_CTX0 ... SYNX_CLIENT_HW_FENCE_TEST_CTX0 + MAX_SUPPORTED_TEST:
		hw_fence_client_id = synx_client_id - SYNX_CLIENT_HW_FENCE_TEST_CTX0 +
			HW_FENCE_CLIENT_ID_VAL0;
		break;
	default:
		HWFNC_ERR("Unsupported hw-fence client for synx_id:%d\n", synx_client_id);
		hw_fence_client_id = HW_FENCE_CLIENT_MAX;
		break;
	}

	return hw_fence_client_id;
}

static bool is_hw_fence_client(enum synx_client_id synx_client_id)
{
	return synx_client_id >= SYNX_HW_FENCE_CLIENT_START
		&& synx_client_id < SYNX_HW_FENCE_CLIENT_END;
}

struct synx_session *synx_hwfence_initialize(struct synx_initialization_params *params)
{
	struct synx_session *session = NULL;
	enum hw_fence_client_id client_id;
	void *client_handle;

	if (!hw_fence_driver_enable)
		return ERR_PTR(-SYNX_INVALID);

	if (IS_ERR_OR_NULL(params)) {
		HWFNC_ERR("invalid params:0x%pK\n", params);
		return ERR_PTR(-SYNX_INVALID);
	}

	client_id = _get_hw_fence_client_id(params->id);
	if (!is_hw_fence_client(params->id) || client_id == HW_FENCE_CLIENT_MAX) {
		HWFNC_ERR("Initializing session for invalid synx_id:%d\n", params->id);
		return ERR_PTR(-SYNX_INVALID);
	}

	session = kzalloc(sizeof(struct synx_session), GFP_KERNEL);
	if (!session)
		return ERR_PTR(-SYNX_NOMEM);

	client_handle = msm_hw_fence_register(client_id,
		(struct msm_hw_fence_mem_addr *)params->ptr);
	if (IS_ERR_OR_NULL(client_handle)) {
		kfree(session);
		HWFNC_ERR("failed to initialize synx_id:%d ret:%ld\n", params->id,
			PTR_ERR(client_handle));
		return ERR_PTR(hw_fence_interop_to_synx_status(PTR_ERR(client_handle) ?: -EINVAL));
	}
	if (hw_fence_drv_data->hw_fence_table_entries > HW_FENCE_HANDLE_INDEX_MASK + 1) {
		msm_hw_fence_deregister(client_handle);
		kfree(session);
		return ERR_PTR(-SYNX_INVALID);
	}
	session->client = client_handle;
	session->type = params->id;
	HWFNC_DBG_INIT("initialized session synx_id:%d hw_fence_id:%d\n", params->id, client_id);

	return session;
}
EXPORT_SYMBOL_GPL(synx_hwfence_initialize);

static int synx_hwfence_uninitialize(struct synx_session *session)
{
	int ret;

	if (IS_ERR_OR_NULL(session) || !is_hw_fence_client(session->type)) {
		HWFNC_ERR("invalid session:0x%pK synx_id:%d\n", session,
			IS_ERR_OR_NULL(session) ? -1 : session->type);
		return -SYNX_INVALID;
	}

	ret = msm_hw_fence_deregister(session->client);
	if (ret)
		HWFNC_ERR("Failed to deregister synx_id:%d ret:%d\n", session->type, ret);
	else
		kfree(session);

	return hw_fence_interop_to_synx_status(ret);
}

static int synx_hwfence_create(struct synx_session *session, struct synx_create_params *params)
{
	int ret = 0;
	struct msm_hw_fence_create_params hwfence_params = {};
	u64 handle;

	if (IS_ERR_OR_NULL(session) || !is_hw_fence_client(session->type) ||
			IS_ERR_OR_NULL(params)) {
		HWFNC_ERR("invalid session:0x%pK synx_id:%d params:0x%pK\n", session,
			IS_ERR_OR_NULL(session) ? -1 : session->type, params);
		return -SYNX_INVALID;
	}

	if (IS_ERR_OR_NULL(params->h_synx) || (params->flags > SYNX_CREATE_MAX_FLAGS) ||
			(params->flags & SYNX_CREATE_CSL_FENCE)) {
		HWFNC_ERR("synx_id:%d invalid create params h_synx:0x%pK flags:0x%x\n",
			session->type, params->h_synx, params->flags);
		return -SYNX_INVALID;
	}

	/* if SYNX_CREATE_DMA_FENCE specified and no dma-fence, fail */
	if (!params->fence && (params->flags & SYNX_CREATE_DMA_FENCE)) {
		HWFNC_ERR("synx_id:%d invalid fence:%pK params flags:0x%x\n",
			session->type, params->fence, params->flags);
		return -SYNX_INVALID;
	}

	hwfence_params.fence = params->fence;
	hwfence_params.handle = &handle;
	ret = msm_hw_fence_create(session->client, &hwfence_params);
	if (ret) {
		HWFNC_ERR("synx_id:%d failed create fence:0x%pK flags:0x%x ret:%d\n", session->type,
			params->fence, params->flags, ret);
		return hw_fence_interop_to_synx_status(ret);
	}
	if (handle > HW_FENCE_HANDLE_INDEX_MASK) {
		HWFNC_ERR("synx_id:%d fence handle:%llu would overflow h_synx\n", session->type,
			handle);
		hw_fence_destroy_refcount(hw_fence_drv_data, handle, HW_FENCE_FCTL_REFCOUNT);
		msm_hw_fence_destroy_with_handle(session->client, handle);
		return -SYNX_INVALID;
	}
	*params->h_synx = SYNX_HW_FENCE_HANDLE_FLAG | handle;

	return SYNX_SUCCESS;
}

static int synx_hwfence_release(struct synx_session *session, u32 h_synx)
{
	int ret;

	if (IS_ERR_OR_NULL(session) || !is_hw_fence_client(session->type) ||
			!(h_synx & SYNX_HW_FENCE_HANDLE_FLAG)) {
		HWFNC_ERR("invalid session:0x%pK synx_id:%d\n", session,
			IS_ERR_OR_NULL(session) ? -1 : session->type);
		return -SYNX_INVALID;
	}

	h_synx &= HW_FENCE_HANDLE_INDEX_MASK;
	ret = msm_hw_fence_destroy_with_handle(session->client, h_synx);
	if (ret)
		HWFNC_ERR("synx_id:%d failed to destroy fence h_synx:%u ret:%d\n", session->type,
			h_synx, ret);

	return hw_fence_interop_to_synx_status(ret);
}

static int synx_hwfence_signal(struct synx_session *session, u32 h_synx,
	enum synx_signal_status status)
{
	struct msm_hw_fence_client *hw_fence_client;
	u32 error;
	int ret;

	if (IS_ERR_OR_NULL(session) || !is_hw_fence_client(session->type) || !session->client ||
			!(h_synx & SYNX_HW_FENCE_HANDLE_FLAG) ||
			!(status == SYNX_STATE_SIGNALED_SUCCESS ||
			status == SYNX_STATE_SIGNALED_CANCEL ||
			status > SYNX_STATE_SIGNALED_MAX)) {
		HWFNC_ERR("invalid session:0x%pK synx_id:%d client:0x%pK h_synx:%u status:%u\n",
			session, IS_ERR_OR_NULL(session) ? -1 : session->type,
			IS_ERR_OR_NULL(session) ? NULL : session->client, h_synx, status);
		return -SYNX_INVALID;
	}

	error = hw_fence_interop_to_hw_fence_error(status);
	h_synx &= HW_FENCE_HANDLE_INDEX_MASK;
	ret = msm_hw_fence_update_txq(session->client, h_synx, 0, error);
	if (ret) {
		HWFNC_ERR("synx_id:%d failed to signal fence h_synx:%u status:%d ret:%d\n",
			session->type, h_synx, status, ret);
		goto error;
	}

	hw_fence_client = (struct msm_hw_fence_client *)session->client;
	if (hw_fence_client->txq_update_send_ipc)
		hw_fence_ipcc_trigger_signal(hw_fence_drv_data,
			hw_fence_client->ipc_client_pid, hw_fence_drv_data->ipcc_fctl_vid,
			hw_fence_client->ipc_signal_id);

error:
	return hw_fence_interop_to_synx_status(ret);
}

static int synx_hwfence_wait(struct synx_session *session, u32 h_synx, u64 timeout_ms)
{
	int ret = -EINVAL;
	u32 error;

	if (IS_ERR_OR_NULL(session) || !is_hw_fence_client(session->type) ||
			!(h_synx & SYNX_HW_FENCE_HANDLE_FLAG)) {
		HWFNC_ERR("invalid session:0x%pK synx_id:%d\n", session,
			IS_ERR_OR_NULL(session) ? -1 : session->type);
		return -SYNX_INVALID;
	}

#if IS_ENABLED(CONFIG_DEBUG_FS)
	if (session->type >= SYNX_CLIENT_HW_FENCE_TEST_CTX0
			&& session->type <= SYNX_CLIENT_HW_FENCE_TEST_CTX0 + MAX_SUPPORTED_TEST)
		ret = hw_fence_debug_wait_val(hw_fence_drv_data, session->client, NULL, h_synx,
			HW_FENCE_HANDLE_INDEX_MASK, timeout_ms, &error);
#endif /* CONFIG_DEBUG_FS */

	if (ret) {
		HWFNC_ERR("synx_id:%d failed to wait on fence h_synx:%u timeout_ms:%llu\n",
			session->type, h_synx, timeout_ms);
		return hw_fence_interop_to_synx_status(ret);
	}

	return hw_fence_interop_to_synx_signal_status(MSM_HW_FENCE_FLAG_SIGNAL, error);
}

int synx_hwfence_recover(enum synx_client_id id)
{
	int ret;

	if (!is_hw_fence_client(id)) {
		HWFNC_ERR("invalid synx_id:%d\n", id);
		return -SYNX_INVALID;
	}

	ret = msm_hw_fence_reset_client_by_id(_get_hw_fence_client_id(id),
		MSM_HW_FENCE_RESET_WITHOUT_DESTROY);
	if (ret)
		HWFNC_ERR("synx_id:%d failed to recover ret:%d\n", id, ret);

	return hw_fence_interop_to_synx_status(ret);
}
EXPORT_SYMBOL_GPL(synx_hwfence_recover);

static void *synx_hwfence_get_fence(struct synx_session *session, u32 h_synx)
{
	if (IS_ERR_OR_NULL(session) || !is_hw_fence_client(session->type) ||
			!(h_synx & SYNX_HW_FENCE_HANDLE_FLAG)) {
		HWFNC_ERR("invalid session:0x%pK synx_id:%d h_synx:%u\n", session,
			IS_ERR_OR_NULL(session) ? -1 : session->type, h_synx);
		return ERR_PTR(-SYNX_INVALID);
	}

	return (void *)hw_fence_interop_get_fence(h_synx);
}

static int synx_hwfence_get_status(struct synx_session *session, u32 h_synx)
{
	u64 flags;
	u32 error;
	int ret;

	if (IS_ERR_OR_NULL(session) || !is_hw_fence_client(session->type) ||
			!(h_synx & SYNX_HW_FENCE_HANDLE_FLAG)) {
		HWFNC_ERR("invalid session:0x%pK synx_id:%d h_synx:%u\n", session,
			IS_ERR_OR_NULL(session) ? -1 : session->type, h_synx);
		return SYNX_STATE_INVALID;
	}

	h_synx &= HW_FENCE_HANDLE_INDEX_MASK;
	ret = hw_fence_synx_status(hw_fence_drv_data, h_synx, 0, &flags, &error);
	if (ret) {
		HWFNC_ERR("Failed to get status for client:%d h_synx:%u\n", session->type, h_synx);
		return SYNX_STATE_INVALID;
	}

	return hw_fence_interop_to_synx_signal_status(flags, error);
}

static struct dma_fence *synx_hwfence_import_get(struct synx_import_indv_params *params)
{
	typeof(synx_interops.get_fence) get;
	struct dma_fence *fence;
	u32 kind = params->flags & (SYNX_IMPORT_DMA_FENCE | SYNX_IMPORT_SYNX_FENCE);
	u32 handle;
	int idx;

	if (IS_ERR_OR_NULL(params->new_h_synx) || IS_ERR_OR_NULL(params->fence))
		return NULL;
	if (kind == SYNX_IMPORT_DMA_FENCE)
		return dma_fence_get(params->fence);
	if (kind != SYNX_IMPORT_SYNX_FENCE)
		return NULL;

	handle = *(u32 *)params->fence;
	if (handle & SYNX_HW_FENCE_HANDLE_FLAG)
		return hw_fence_interop_get_fence(handle);
	idx = srcu_read_lock(&hw_fence_interop_srcu);
	get = READ_ONCE(synx_interops.get_fence);
	fence = handle && get ? get(handle) : NULL;
	srcu_read_unlock(&hw_fence_interop_srcu, idx);
	return fence;
}

static int synx_hwfence_back_fence(struct dma_fence *fence)
{
	struct dma_fence_array *array = to_dma_fence_array(fence);
	struct synx_import_indv_params params = { .flags = SYNX_IMPORT_DMA_FENCE };
	u32 i, tmp = 0;
	int ret;

	/* Exchange interop handles privately, including for individual array members. */
	params.new_h_synx = &tmp;
	if (!array) {
		params.fence = fence;
		return hw_fence_interop_create_fence_from_import(&params);
	}

	if (!array->num_fences || !array->fences)
		return -SYNX_INVALID;
	for (i = 0; i < array->num_fences; i++) {
		if (IS_ERR_OR_NULL(array->fences[i]) || dma_fence_is_array(array->fences[i]))
			return -SYNX_INVALID;
		tmp = 0;
		params.fence = array->fences[i];
		ret = hw_fence_interop_create_fence_from_import(&params);
		if (ret)
			return ret;
	}
	return SYNX_SUCCESS;
}

static int synx_hwfence_import(struct synx_session *session, struct synx_import_params *params)
{
	struct dma_fence *single, **fences = &single;
	struct synx_import_indv_params *list;
	u64 handle, *handles = &handle;
	u32 i, held = 0, count;
	int ret;

	if (IS_ERR_OR_NULL(session) || !is_hw_fence_client(session->type) ||
	    IS_ERR_OR_NULL(params))
		return -SYNX_INVALID;

	if (params->type == SYNX_IMPORT_ARR_PARAMS) {
		list = params->arr.list;
		count = params->arr.num_fences;
		if (IS_ERR_OR_NULL(list) || !count)
			return -SYNX_INVALID;
	} else if (params->type == SYNX_IMPORT_INDV_PARAMS) {
		list = &params->indv;
		count = 1;
	} else {
		return -SYNX_NOSUPPORT;
	}

	ret = hw_fence_check_valid_fctl(hw_fence_drv_data, session->client);
	if (ret)
		return hw_fence_interop_to_synx_status(ret);
	if (hw_fence_drv_data->hw_fence_table_entries > HW_FENCE_HANDLE_INDEX_MASK + 1)
		return -SYNX_INVALID;

	if (count > 1) {
		handles = kcalloc(count, sizeof(*handles) + sizeof(*fences), GFP_ATOMIC);
		if (!handles)
			return -SYNX_NOMEM;
		fences = (void *)(handles + count);
	}

	for (i = 0; i < count; i++) {
		fences[i] = synx_hwfence_import_get(&list[i]);
		if (IS_ERR_OR_NULL(fences[i])) {
			ret = -SYNX_INVALID;
			goto out;
		}
		held++;
	}
	for (i = 0; i < count; i++) {
		ret = synx_hwfence_back_fence(fences[i]);
		if (ret)
			goto out;
	}

	/* Register one batch so failures unwind all new waits before publishing any handle. */
	ret = msm_hw_fence_wait_update_v2(session->client, fences, handles, NULL, count, true);
	if (ret) {
		ret = hw_fence_interop_to_synx_status(ret);
		goto out;
	}
	for (i = 0; i < count; i++)
		*list[i].new_h_synx = SYNX_HW_FENCE_HANDLE_FLAG | handles[i];
out:
	while (held)
		dma_fence_put(fences[--held]);
	if (handles != &handle)
		kfree(handles);
	return ret;
}

int synx_hwfence_init_ops(struct synx_ops *hwfence_ops)
{
	if (IS_ERR_OR_NULL(hwfence_ops)) {
		HWFNC_ERR("invalid ops\n");
		return -SYNX_INVALID;
	}

	hwfence_ops->uninitialize = synx_hwfence_uninitialize;
	hwfence_ops->create = synx_hwfence_create;
	hwfence_ops->release = synx_hwfence_release;
	hwfence_ops->signal = synx_hwfence_signal;
	hwfence_ops->import = synx_hwfence_import;
	hwfence_ops->get_fence = synx_hwfence_get_fence;
	hwfence_ops->get_status = synx_hwfence_get_status;
	hwfence_ops->wait = synx_hwfence_wait;

	return SYNX_SUCCESS;
}
EXPORT_SYMBOL_GPL(synx_hwfence_init_ops);

int synx_hwfence_enable_resources(enum synx_client_id id, enum synx_resource_type resource,
	bool enable)
{
	int ret;

	if (!hw_fence_driver_enable)
		return -SYNX_INVALID;

	if (hw_fence_check_hw_fence_driver(hw_fence_drv_data))
		return -SYNX_INVALID;

	if (!is_hw_fence_client(id) || !(resource == SYNX_RESOURCE_SOCCP)) {
		HWFNC_ERR("enabling hw-fence resources for invalid client id:%d res:%d enable:%d\n",
			id, resource, enable);
		return -SYNX_INVALID;
	}

	if (!hw_fence_drv_data->has_soccp)
		return SYNX_SUCCESS;

	ret = hw_fence_utils_set_power_vote(hw_fence_drv_data, enable);
	if (ret)
		HWFNC_ERR("Failed to vote for SOCCP state:%d\n", enable);

	return hw_fence_interop_to_synx_status(ret);
}
EXPORT_SYMBOL_GPL(synx_hwfence_enable_resources);
