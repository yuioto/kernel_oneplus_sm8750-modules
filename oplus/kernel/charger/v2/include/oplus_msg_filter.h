// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (C) 2024-2025 Oplus. All rights reserved.
 */

#ifndef _OPLUS_MSG_FILTER_H_
#define _OPLUS_MSG_FILTER_H_

#include <linux/spinlock.h>
#include <linux/workqueue.h>

struct oplus_msg_filter {
	spinlock_t lock;
	struct delayed_work work;
	unsigned long dead_zone;
	unsigned long max_delay;
	unsigned long last_update;
	unsigned long deadline;
	bool first;
	bool pending;
	void (*notify)(void);
};

#define DEFINE_OPLUS_MSG_FILTER(name) \
	struct oplus_msg_filter name = { .lock = __SPIN_LOCK_UNLOCKED(name.lock) }

void oplus_msg_filter_init(struct oplus_msg_filter *filter, unsigned int dead_zone_ms,
			   unsigned int max_delay_ms, void (*notify)(void));
void oplus_msg_filter_update(struct oplus_msg_filter *filter, unsigned int grace_ms);
void oplus_msg_filter_stop(struct oplus_msg_filter *filter);

#endif
