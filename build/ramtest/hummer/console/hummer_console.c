// SPDX-License-Identifier: GPL-2.0-only
/* PKR110 RAM diagnostic only. Claim normal memory before registering a console. */
#include <linux/device.h>
#include <linux/gfp.h>
#include <linux/ioport.h>
#include <linux/kmsg_dump.h>
#include <linux/libnvdimm.h>
#include <linux/memory_hotplug.h>
#include <linux/mm.h>
#include <linux/module.h>
#include <linux/of.h>
#include <linux/of_reserved_mem.h>
#include <linux/platform_device.h>
#include <linux/pstore_ram.h>
#include <linux/reboot.h>
#include <linux/sizes.h>

#define DAILY_CONSOLE_BASE	0x880000000ULL
#define DAILY_CONSOLE_SIZE	SZ_256K
#define START_PFN		PHYS_PFN(DAILY_CONSOLE_BASE)
#define CONSOLE_PAGES		(DAILY_CONSOLE_SIZE >> PAGE_SHIFT)
#define END_PFN			(START_PFN + CONSOLE_PAGES)

static struct platform_device *console_pdev;

static bool __init hummer_board(void)
{
	struct device_node *np;
	struct reserved_mem *rmem;
	const char *model;
	bool match;

	np = of_find_node_by_path("/");
	if (!np)
		return false;
	match = !of_property_read_string(np, "model", &model) &&
		!strcmp(model, "Qualcomm Technologies, Inc. Sun MTP,hummer");
	of_node_put(np);
	if (!match)
		return false;

	np = of_find_node_by_path("/reserved-memory/ramoops-region");
	if (!np)
		return false;
	rmem = of_reserved_mem_lookup(np);
	match = rmem && rmem->size == SZ_2M + DAILY_CONSOLE_SIZE &&
		of_property_read_bool(np, "no-map") &&
		(rmem->base >= DAILY_CONSOLE_BASE + DAILY_CONSOLE_SIZE ||
		 rmem->base + rmem->size <= DAILY_CONSOLE_BASE);
	of_node_put(np);
	return match;
}

static int __init claim_console(void)
{
	unsigned long pfn;
	struct zone *zone = NULL;

	if (region_intersects(DAILY_CONSOLE_BASE, DAILY_CONSOLE_SIZE,
			      IORESOURCE_SYSTEM_RAM, IORES_DESC_NONE) != REGION_INTERSECTS)
		return -ENODEV;

	for (pfn = START_PFN; pfn < END_PFN; ++pfn) {
		struct page *page = pfn_to_online_page(pfn);

		if (!page || PageReserved(page) || (zone && page_zone(page) != zone))
			return -EBUSY;
		zone = page_zone(page);
	}

	return alloc_contig_range(START_PFN, END_PFN, ACR_FLAGS_NONE,
				  GFP_KERNEL | __GFP_ZERO | __GFP_NORETRY | __GFP_NOWARN);
}

static void clean_console(void)
{
	arch_wb_cache_pmem(page_address(pfn_to_page(START_PFN)), DAILY_CONSOLE_SIZE);
}

static int sync_console(struct notifier_block *nb, unsigned long action, void *arg)
{
	clean_console();
	return NOTIFY_DONE;
}

static void sync_shutdown_console(struct kmsg_dumper *dumper,
				  struct kmsg_dump_detail *detail)
{
	if (detail->reason == KMSG_DUMP_SHUTDOWN)
		clean_console();
}

static struct kmsg_dumper console_dumper = {
	.dump = sync_shutdown_console,
	.max_reason = KMSG_DUMP_SHUTDOWN,
};

static struct notifier_block console_nb = {
	.notifier_call = sync_console,
};

static int __init hummer_console_init(void)
{
	const struct ramoops_platform_data data = {
		.mem_address = DAILY_CONSOLE_BASE,
		.mem_size = DAILY_CONSOLE_SIZE,
		.console_size = DAILY_CONSOLE_SIZE,
		.mem_type = 2, /* MEM_TYPE_NORMAL, same cache policy as the linear map */
	};
	struct platform_device *pdev;
	int ret;

	if (!IS_ENABLED(CONFIG_INITRAMFS_FORCE) || !IS_ENABLED(CONFIG_ARCH_HAS_PMEM_API) ||
	    !IS_ENABLED(CONFIG_ARM64_4K_PAGES) || !hummer_board())
		return -ENODEV;
	ret = claim_console();
	if (ret)
		return ret;

	pdev = platform_device_register_data(NULL, "ramoops", PLATFORM_DEVID_NONE,
					    &data, sizeof(data));
	if (IS_ERR(pdev)) {
		ret = PTR_ERR(pdev);
		goto free_pages;
	}
	device_lock(&pdev->dev);
	ret = device_is_bound(&pdev->dev) ? 0 : -ENODEV;
	device_unlock(&pdev->dev);
	if (ret)
		goto unregister_device;
	ret = register_reboot_notifier(&console_nb);
	if (ret)
		goto unregister_device;
	ret = kmsg_dump_register(&console_dumper);
	if (ret) {
		unregister_reboot_notifier(&console_nb);
		goto unregister_device;
	}

	console_pdev = pdev;
	pr_notice("HUMMER-SMOKE allocated console ready\n");
	return 0;

unregister_device:
	platform_device_unregister(pdev);
free_pages:
	free_contig_range(START_PFN, CONSOLE_PAGES);
	return ret;
}
module_init(hummer_console_init);

static void __exit hummer_console_exit(void)
{
	kmsg_dump_unregister(&console_dumper);
	unregister_reboot_notifier(&console_nb);
	platform_device_unregister(console_pdev);
	free_contig_range(START_PFN, CONSOLE_PAGES);
}
module_exit(hummer_console_exit);

MODULE_DESCRIPTION("PKR110 temporary RAM diagnostic console");
MODULE_LICENSE("GPL");
