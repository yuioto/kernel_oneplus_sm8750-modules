// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2019-2020, The Linux Foundation. All rights reserved.
 * Copyright (c) 2022-2024 Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/clk.h>
#include <linux/clk-provider.h>
#include <linux/list.h>
#include <linux/mutex.h>
#include <linux/slab.h>
#include <dsp/digital-cdc-rsc-mgr.h>

struct hw_vote_client {
	struct list_head node;
	struct clk *handle;
	unsigned int users;
};

struct hw_vote {
	struct list_head node;
	struct list_head clients;
	struct clk *clk;
	bool active;
};

static DEFINE_MUTEX(hw_vote_lock);
static LIST_HEAD(hw_votes);
static bool is_init_done;

static struct hw_vote *find_vote(struct clk *handle)
{
	struct hw_vote *vote;

	list_for_each_entry(vote, &hw_votes, node)
		if (clk_is_match(vote->clk, handle))
			return vote;
	return NULL;
}

static struct hw_vote_client *find_client(struct hw_vote *vote, struct clk *handle)
{
	struct hw_vote_client *client;

	list_for_each_entry(client, &vote->clients, node)
		if (client->handle == handle)
			return client;
	return NULL;
}

static void free_vote(struct hw_vote *vote)
{
	if (vote->active)
		clk_disable_unprepare(vote->clk);
	clk_put(vote->clk);
	list_del(&vote->node);
	kfree(vote);
}

static int prepare_vote(struct hw_vote *vote)
{
	int ret;

	if (vote->active)
		return 0;

	ret = clk_prepare_enable(vote->clk);
	if (!ret)
		vote->active = true;
	return ret;
}

int digital_cdc_rsc_mgr_hw_vote_enable(struct clk *vote_handle, struct device *dev)
{
	struct hw_vote_client *client;
	struct hw_vote *vote;
	int ret;

	guard(mutex)(&hw_vote_lock);
	if (!is_init_done || IS_ERR_OR_NULL(vote_handle))
		return -EINVAL;

	vote = find_vote(vote_handle);
	if (!vote) {
		vote = kzalloc(sizeof(*vote), GFP_KERNEL);
		if (!vote)
			return -ENOMEM;
		/* Keep one CCF reference independent of the first client's lifetime. */
		vote->clk = clk_hw_get_clk(__clk_get_hw(vote_handle), "cdc-vote");
		if (IS_ERR_OR_NULL(vote->clk)) {
			ret = vote->clk ? PTR_ERR(vote->clk) : -ENODEV;
			kfree(vote);
			return ret;
		}
		INIT_LIST_HEAD(&vote->clients);
		list_add_tail(&vote->node, &hw_votes);
	}

	client = find_client(vote, vote_handle);
	if (!client) {
		client = kzalloc(sizeof(*client), GFP_KERNEL);
		if (!client) {
			ret = -ENOMEM;
			goto release;
		}
		client->handle = vote_handle;
		list_add_tail(&client->node, &vote->clients);
	}
	if (client->users == UINT_MAX)
		return -EOVERFLOW;

	ret = prepare_vote(vote);
	if (!ret) {
		client->users++;
		return 0;
	}
	if (!client->users) {
		list_del(&client->node);
		kfree(client);
	}
release:
	if (list_empty(&vote->clients))
		free_vote(vote);
	return ret;
}
EXPORT_SYMBOL(digital_cdc_rsc_mgr_hw_vote_enable);

void digital_cdc_rsc_mgr_hw_vote_disable(struct clk *vote_handle, struct device *dev)
{
	struct hw_vote_client *client;
	struct hw_vote *vote;

	guard(mutex)(&hw_vote_lock);
	vote = find_vote(vote_handle);
	if (!vote)
		return;
	client = find_client(vote, vote_handle);
	if (!client || --client->users)
		return;
	list_del(&client->node);
	kfree(client);
	if (list_empty(&vote->clients))
		free_vote(vote);
}
EXPORT_SYMBOL(digital_cdc_rsc_mgr_hw_vote_disable);

void digital_cdc_rsc_mgr_hw_vote_reset(struct clk *vote_handle)
{
	struct hw_vote *vote;
	int ret;

	guard(mutex)(&hw_vote_lock);
	vote = find_vote(vote_handle);
	if (!vote)
		return;
	if (vote->active) {
		clk_disable_unprepare(vote->clk);
		vote->active = false;
	}
	ret = prepare_vote(vote);
	if (ret)
		pr_err_ratelimited("LPASS vote restore failed: %d\n", ret);
}
EXPORT_SYMBOL(digital_cdc_rsc_mgr_hw_vote_reset);

void digital_cdc_rsc_mgr_init(void)
{
	guard(mutex)(&hw_vote_lock);
	is_init_done = true;
}

void digital_cdc_rsc_mgr_exit(void)
{
	struct hw_vote_client *client, *next;
	struct hw_vote *vote, *tmp;

	guard(mutex)(&hw_vote_lock);
	is_init_done = false;
	list_for_each_entry_safe(vote, tmp, &hw_votes, node) {
		list_for_each_entry_safe(client, next, &vote->clients, node) {
			list_del(&client->node);
			kfree(client);
		}
		free_vote(vote);
	}
}
