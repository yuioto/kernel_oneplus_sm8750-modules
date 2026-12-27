// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2021-2023, Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/completion.h>
#include <linux/device.h>
#include <linux/err.h>
#include <linux/export.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/of.h>
#include <linux/slab.h>
#include <linux/usb/repeater.h>

static LIST_HEAD(repeater_list);
static DEFINE_SPINLOCK(repeater_lock);

struct usb_repeater_ref {
	struct device *dev;
	struct module *owner;
};

struct usb_repeater_entry {
	struct list_head list;
	struct usb_repeater *repeater;
	struct usb_repeater_ref ref;
	unsigned int users;
	bool removing;
	struct completion drained;
};

static struct usb_repeater_entry *usb_repeater_find(struct usb_repeater *r)
{
	struct usb_repeater_entry *entry;

	list_for_each_entry(entry, &repeater_list, list)
		if (entry->repeater == r)
			return entry;

	return NULL;
}

void usb_put_repeater(struct usb_repeater *r)
{
	struct usb_repeater_entry *entry;
	struct usb_repeater_ref ref;
	unsigned long flags;

	if (!r)
		return;

	spin_lock_irqsave(&repeater_lock, flags);
	entry = usb_repeater_find(r);
	if (WARN_ON_ONCE(!entry || !entry->users)) {
		spin_unlock_irqrestore(&repeater_lock, flags);
		return;
	}
	ref = entry->ref;
	if (!--entry->users && entry->removing)
		complete(&entry->drained);
	spin_unlock_irqrestore(&repeater_lock, flags);

	put_device(ref.dev);
	module_put(ref.owner);
}
EXPORT_SYMBOL_GPL(usb_put_repeater);

static struct usb_repeater *usb_repeater_acquire(struct device_node *node,
						 struct usb_repeater_ref *ref)
{
	struct usb_repeater *r = ERR_PTR(-EPROBE_DEFER);
	struct usb_repeater_entry *entry;
	unsigned long flags;

	if (!of_device_is_available(node))
		return ERR_PTR(-ENODEV);

	spin_lock_irqsave(&repeater_lock, flags);
	list_for_each_entry(entry, &repeater_list, list) {
		if (entry->removing || entry->ref.dev->of_node != node)
			continue;
		if (!try_module_get(entry->ref.owner)) {
			r = ERR_PTR(-ENODEV);
			break;
		}
		get_device(entry->ref.dev);
		r = entry->repeater;
		if (ref)
			*ref = entry->ref;
		else
			entry->users++;
		break;
	}
	spin_unlock_irqrestore(&repeater_lock, flags);
	return r;
}

static void devm_usb_repeater_release_by_node(struct device *dev, void *res)
{
	struct usb_repeater_ref *ref = res;

	/* Provider data may already be gone on deferred probe cleanup. */
	put_device(ref->dev);
	module_put(ref->owner);
}

struct usb_repeater *devm_usb_get_repeater_by_node(struct device *dev,
			struct device_node *node)
{
	struct usb_repeater_entry *entry;
	struct usb_repeater_ref *ref;
	struct usb_repeater *r;
	unsigned long flags;
	bool registered;

	ref = devres_alloc(devm_usb_repeater_release_by_node, sizeof(*ref), GFP_KERNEL);
	if (!ref)
		return ERR_PTR(-ENOMEM);

	r = usb_repeater_acquire(node, ref);
	if (IS_ERR(r)) {
		devres_free(ref);
		return r;
	}

	/* Serialize link creation with supplier unbind without nesting probe locks. */
	if (!device_trylock(ref->dev)) {
		r = ERR_PTR(-EPROBE_DEFER);
		goto release;
	}
	spin_lock_irqsave(&repeater_lock, flags);
	entry = usb_repeater_find(r);
	registered = entry && !entry->removing && entry->ref.dev == ref->dev &&
		     entry->ref.owner == ref->owner;
	spin_unlock_irqrestore(&repeater_lock, flags);
	if (!registered || !device_is_bound(ref->dev))
		r = ERR_PTR(-EPROBE_DEFER);
	else if (!device_link_add(dev, ref->dev, DL_FLAG_AUTOREMOVE_CONSUMER))
		r = ERR_PTR(-EINVAL);
	device_unlock(ref->dev);
	if (IS_ERR(r))
		goto release;

	devres_add(dev, ref);
	return r;

release:
	devm_usb_repeater_release_by_node(dev, ref);
	devres_free(ref);
	return r;
}
EXPORT_SYMBOL_GPL(devm_usb_get_repeater_by_node);

struct usb_repeater *devm_usb_get_repeater_by_phandle(struct device *dev,
	const char *phandle, u8 index)
{
	struct device_node *node;
	struct usb_repeater *r;

	if (!dev->of_node) {
		dev_dbg(dev, "device does not have a device node entry\n");
		return ERR_PTR(-EINVAL);
	}

	node = of_parse_phandle(dev->of_node, phandle, index);
	if (!node) {
		dev_dbg(dev, "failed to get %s phandle in %pOF node\n", phandle,
			dev->of_node);
		return ERR_PTR(-ENODEV);
	}

	r = devm_usb_get_repeater_by_node(dev, node);
	of_node_put(node);
	return r;
}
EXPORT_SYMBOL_GPL(devm_usb_get_repeater_by_phandle);

struct usb_repeater *usb_get_repeater_by_node(struct device_node *node)
{
	return usb_repeater_acquire(node, NULL);
}
EXPORT_SYMBOL_GPL(usb_get_repeater_by_node);

struct usb_repeater *usb_get_repeater_by_phandle(struct device *dev,
	const char *phandle, u8 index)
{
	struct device_node *node;
	struct usb_repeater *r;

	if (!dev->of_node) {
		dev_dbg(dev, "device does not have a device node entry\n");
		return ERR_PTR(-EINVAL);
	}

	node = of_parse_phandle(dev->of_node, phandle, index);
	if (!node) {
		dev_dbg(dev, "failed to get %s phandle in %pOF node\n", phandle,
			dev->of_node);
		return ERR_PTR(-ENODEV);
	}

	r = usb_get_repeater_by_node(node);
	of_node_put(node);
	return r;
}
EXPORT_SYMBOL_GPL(usb_get_repeater_by_phandle);

/**
 * usb_add_repeater_dev - Add repeater device
 * @r: repeater device available
 *
 * It shall used by any USB repeater driver to register
 * device to allow USB PHY driver to get access to it
 * for invoking repeater specific operations.
 */
int usb_add_repeater_dev(struct usb_repeater *r)
{
	struct usb_repeater_entry *entry;
	unsigned long flags;

	if (!r || !r->dev || !r->dev->driver) {
		pr_err("no repeater device\n");
		return -EINVAL;
	}

	entry = kzalloc(sizeof(*entry), GFP_KERNEL);
	if (!entry)
		return -ENOMEM;

	entry->repeater = r;
	entry->ref.dev = r->dev;
	entry->ref.owner = r->dev->driver->owner;
	init_completion(&entry->drained);

	spin_lock_irqsave(&repeater_lock, flags);
	if (usb_repeater_find(r)) {
		spin_unlock_irqrestore(&repeater_lock, flags);
		kfree(entry);
		return -EEXIST;
	}
	list_add_tail(&entry->list, &repeater_list);
	spin_unlock_irqrestore(&repeater_lock, flags);

	return 0;
}
EXPORT_SYMBOL_GPL(usb_add_repeater_dev);

/**
 * usb_remove_repeater_dev - remove repeater device
 * @r: USB repeater device to remove from repeater list
 */
void usb_remove_repeater_dev(struct usb_repeater *r)
{
	struct usb_repeater_entry *entry;
	unsigned long flags;

	spin_lock_irqsave(&repeater_lock, flags);
	entry = usb_repeater_find(r);
	if (!entry || entry->removing) {
		spin_unlock_irqrestore(&repeater_lock, flags);
		return;
	}
	entry->removing = true;
	if (entry->users) {
		/* Short-lived controller reads must finish before provider devres. */
		spin_unlock_irqrestore(&repeater_lock, flags);
		wait_for_completion(&entry->drained);
		spin_lock_irqsave(&repeater_lock, flags);
	}
	list_del(&entry->list);
	spin_unlock_irqrestore(&repeater_lock, flags);
	kfree(entry);
}
EXPORT_SYMBOL_GPL(usb_remove_repeater_dev);

MODULE_DESCRIPTION("USB repeater framework");
MODULE_LICENSE("GPL");
