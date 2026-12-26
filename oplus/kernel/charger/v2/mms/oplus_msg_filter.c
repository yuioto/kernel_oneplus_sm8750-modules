// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (C) 2024-2025 Oplus. All rights reserved.
 */

#include <linux/jiffies.h>
#include <linux/kernel.h>
#include <oplus_msg_filter.h>

static void oplus_msg_filter_work(struct work_struct *work)
{
	struct oplus_msg_filter *filter =
		container_of(to_delayed_work(work), struct oplus_msg_filter, work);
	unsigned long flags;
	void (*notify)(void);

	/* A change during notification must schedule a new update. */
	spin_lock_irqsave(&filter->lock, flags);
	filter->pending = false;
	filter->first = false;
	filter->last_update = jiffies;
	notify = filter->notify;
	spin_unlock_irqrestore(&filter->lock, flags);

	if (notify)
		notify();
}

void oplus_msg_filter_init(struct oplus_msg_filter *filter, unsigned int dead_zone_ms,
			   unsigned int max_delay_ms, void (*notify)(void))
{
	unsigned long flags;

	INIT_DELAYED_WORK(&filter->work, oplus_msg_filter_work);
	spin_lock_irqsave(&filter->lock, flags);
	filter->dead_zone = msecs_to_jiffies(dead_zone_ms);
	filter->max_delay = msecs_to_jiffies(max_delay_ms);
	filter->first = true;
	filter->pending = false;
	filter->notify = notify;
	spin_unlock_irqrestore(&filter->lock, flags);
}

void oplus_msg_filter_update(struct oplus_msg_filter *filter, unsigned int grace_ms)
{
	unsigned long now, elapsed, delay = 0, flags;

	spin_lock_irqsave(&filter->lock, flags);
	if (!filter->notify)
		goto out;

	now = jiffies;
	elapsed = now - filter->last_update;
	if (!filter->first && elapsed < filter->max_delay) {
		unsigned long min_delay = 0;

		if (elapsed < filter->dead_zone)
			min_delay = filter->dead_zone - elapsed;
		delay = clamp_t(unsigned long, msecs_to_jiffies(grace_ms),
				min_delay, filter->max_delay - elapsed);
	}

	/* Coalescing may advance a pending notification, never postpone it. */
	if (!filter->pending || time_before(now + delay, filter->deadline)) {
		filter->pending = true;
		filter->deadline = now + delay;
		mod_delayed_work(system_percpu_wq, &filter->work, delay);
	}
out:
	spin_unlock_irqrestore(&filter->lock, flags);
}

void oplus_msg_filter_stop(struct oplus_msg_filter *filter)
{
	unsigned long flags;

	spin_lock_irqsave(&filter->lock, flags);
	filter->notify = NULL;
	spin_unlock_irqrestore(&filter->lock, flags);
	cancel_delayed_work_sync(&filter->work);
}
