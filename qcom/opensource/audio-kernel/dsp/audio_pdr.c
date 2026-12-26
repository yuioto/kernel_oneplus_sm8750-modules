// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2016-2017, 2020 The Linux Foundation. All rights reserved.
 */

#include <linux/module.h>
#include <linux/slab.h>
#include "audio_pdr.h"

struct audio_pdr_service {
	struct pdr_handle *pdr_handle;
	char service_name[SERVREG_NAME_LENGTH + 1];
	char service_path[SERVREG_NAME_LENGTH + 1];
};

static DEFINE_MUTEX(audio_pdr_lock);
static struct audio_pdr_service audio_pdr_services[AUDIO_PDR_DOMAIN_MAX] = {
	{	/* AUDIO_PDR_DOMAIN_ADSP */
		.service_name = "avs/audio",
		.service_path = "msm/adsp/audio_pd",
	}
};

void *audio_pdr_service_register(int domain_id, void (*cb)(int, char *, void *))
{
	struct audio_pdr_service *service;
	struct pdr_handle *handle;
	struct pdr_service *lookup;

	if (domain_id < 0 || domain_id >= AUDIO_PDR_DOMAIN_MAX || !cb)
		return ERR_PTR(-EINVAL);

	guard(mutex)(&audio_pdr_lock);
	service = &audio_pdr_services[domain_id];
	if (service->pdr_handle)
		return ERR_PTR(-EBUSY);

	handle = pdr_handle_alloc(cb, NULL);
	if (IS_ERR(handle))
		return handle;
	lookup = pdr_add_lookup(handle, service->service_name, service->service_path);
	if (IS_ERR(lookup)) {
		pdr_handle_release(handle);
		return lookup;
	}
	service->pdr_handle = handle;
	return lookup;
}
EXPORT_SYMBOL(audio_pdr_service_register);

int audio_pdr_service_deregister(int domain_id)
{
	if ((domain_id < 0) ||
	    (domain_id >= AUDIO_PDR_DOMAIN_MAX)) {
		pr_err("%s: Invalid service ID %d\n", __func__, domain_id);
		return -EINVAL;
	}
	guard(mutex)(&audio_pdr_lock);
	pdr_handle_release(audio_pdr_services[domain_id].pdr_handle);
	audio_pdr_services[domain_id].pdr_handle = NULL;

	return 0;
}
EXPORT_SYMBOL(audio_pdr_service_deregister);

static int __init audio_pdr_late_init(void)
{
	return 0;
}
module_init(audio_pdr_late_init);

static void __exit audio_pdr_late_exit(void)
{
	int i;

	for (i = 0; i < AUDIO_PDR_DOMAIN_MAX; i++)
		audio_pdr_service_deregister(i);
}
module_exit(audio_pdr_late_exit);

MODULE_DESCRIPTION("PDR framework driver");
MODULE_LICENSE("GPL v2");
