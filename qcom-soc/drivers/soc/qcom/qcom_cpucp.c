// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2020-2021, The Linux Foundation. All rights reserved.
 * Copyright (c) 2022-2025 Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/module.h>
#include <linux/irq.h>
#include <linux/interrupt.h>
#include <linux/irqdomain.h>
#include <linux/platform_device.h>
#include <linux/mailbox_controller.h>

/* CPUCP Register values */
#define CPUCP_SEND_IRQ_VAL		BIT(28)
#define CPUCP_CLEAR_IRQ_VAL		BIT(3)
#define CPUCP_STATUS_IRQ_VAL		BIT(3)
#define APSS_CPUCP_RX_MBOX_CMD_MASK	0xFFFFFFFFFFFFFFFF

/**
 * struct cpucp_ipc     ipc per channel
 * @mbox:		mailbox-controller interface
 * @chans:		The mailbox clients' channel array
 * @chans_locks:	Serialize RX callbacks with client binding and shutdown
 * @desc:		SoC specific mbox descriptor
 * @tx_irq_base:	Memory address for sending irq
 * @rx_irq_base:	Memory address for receiving irq
 * @dev:		Device associated with this instance
 * @irq:		CPUCP to HLOS irq
 * @rx_chans:		Bitmask of channels to monitor on rx
 */
struct qcom_cpucp_ipc {
	struct mbox_controller mbox;
	struct mbox_chan *chans;
	spinlock_t *chans_locks;
	const struct qcom_cpucp_mbox_desc *desc;
	void __iomem *tx_irq_base;
	void __iomem *rx_irq_base;
	struct device *dev;
	int irq;
	u32 rx_chans;
};

struct qcom_cpucp_mbox_desc {
	u32 enable_reg;
	u32 map_reg;
	u32 rx_reg;
	u32 send_reg;
	u32 status_reg;
	u32 clear_reg;
	u32 chan_stride;
	bool v2_mbox;
	u32 num_chans;
};

static irqreturn_t qcom_cpucp_rx_interrupt(int irq, void *p)
{
	struct qcom_cpucp_ipc *cpucp_ipc = p;
	const struct qcom_cpucp_mbox_desc *desc = cpucp_ipc->desc;
	u32 val;
	int i;
	unsigned long flags;

	for (i = 0; i < desc->num_chans; i++) {
		val = readl(cpucp_ipc->rx_irq_base + desc->status_reg + (i * desc->chan_stride));
		if (val & CPUCP_STATUS_IRQ_VAL) {
			writel(CPUCP_CLEAR_IRQ_VAL,
			       cpucp_ipc->rx_irq_base + desc->clear_reg + (i * desc->chan_stride));
			/* Make sure reg write is complete before proceeding */
			mb();
			spin_lock_irqsave(&cpucp_ipc->chans_locks[i], flags);
			if (cpucp_ipc->chans[i].con_priv)
				mbox_chan_received_data(&cpucp_ipc->chans[i], NULL);
			spin_unlock_irqrestore(&cpucp_ipc->chans_locks[i], flags);
		}
	}

	return IRQ_HANDLED;
}

static irqreturn_t qcom_cpucp_v2_mbox_rx_interrupt(int irq, void *p)
{
	struct qcom_cpucp_ipc *cpucp_ipc = p;
	const struct qcom_cpucp_mbox_desc *desc = cpucp_ipc->desc;
	irqreturn_t ret = IRQ_NONE;
	u64 status, data;
	int i;
	unsigned long flags;

	status = readq(cpucp_ipc->rx_irq_base + desc->status_reg);

	for (i = 0; i < desc->num_chans; i++) {
		if (cpucp_ipc->rx_chans && !(cpucp_ipc->rx_chans & BIT(i)))
			continue;
		if (status & ((u64)1 << i)) {
			data = readq(cpucp_ipc->rx_irq_base + desc->rx_reg +
						(i * desc->chan_stride));
			/* Acknowledge only the channel whose payload we consumed. */
			/* https://android.googlesource.com/kernel/common/+/android16-6.12/drivers/mailbox/qcom-cpucp-mbox.c */
			writeq(BIT(i), cpucp_ipc->rx_irq_base + desc->clear_reg);
			/* Make sure reg write is complete before proceeding */
			mb();
			spin_lock_irqsave(&cpucp_ipc->chans_locks[i], flags);
			if (cpucp_ipc->chans[i].con_priv)
				mbox_chan_received_data(&cpucp_ipc->chans[i], (void *)&data);
			spin_unlock_irqrestore(&cpucp_ipc->chans_locks[i], flags);
			ret = IRQ_HANDLED;
		}
	}

	return ret;
}

/* Sun PDP0 and PDP1 share the RX register bank, including enable and map. */
static DEFINE_SPINLOCK(cpucp_rx_lock);

static void qcom_cpucp_update_rx(struct qcom_cpucp_ipc *ipc, u32 reg, u64 bits, bool set)
{
	void __iomem *addr = ipc->rx_irq_base + reg;
	unsigned long flags;
	u64 val;

	spin_lock_irqsave(&cpucp_rx_lock, flags);
	val = readq(addr);
	writeq(set ? val | bits : val & ~bits, addr);
	spin_unlock_irqrestore(&cpucp_rx_lock, flags);
}

static void qcom_cpucp_route_rx(struct qcom_cpucp_ipc *ipc, bool enable)
{
	const struct qcom_cpucp_mbox_desc *desc = ipc->desc;
	u64 mask = ipc->rx_chans ?: APSS_CPUCP_RX_MBOX_CMD_MASK;

	if (!desc->v2_mbox)
		return;

	if (!enable)
		qcom_cpucp_update_rx(ipc, desc->enable_reg, mask, false);
	qcom_cpucp_update_rx(ipc, desc->map_reg, mask, enable);
}

static int qcom_cpucp_mbox_startup(struct mbox_chan *chan)
{
	struct qcom_cpucp_ipc *ipc = container_of(chan->mbox, struct qcom_cpucp_ipc, mbox);
	unsigned int id = chan - ipc->chans;
	unsigned long flags;

	if (ipc->rx_chans && !(ipc->rx_chans & BIT(id)))
		return 0;

	/* Mailbox core has installed chan->cl by this point. */
	spin_lock_irqsave(&ipc->chans_locks[id], flags);
	chan->con_priv = ipc;
	spin_unlock_irqrestore(&ipc->chans_locks[id], flags);

	if (ipc->desc->v2_mbox)
		qcom_cpucp_update_rx(ipc, ipc->desc->enable_reg, BIT(id), true);

	return 0;
}

static void qcom_cpucp_mbox_shutdown(struct mbox_chan *chan)
{
	struct qcom_cpucp_ipc *ipc = container_of(chan->mbox, struct qcom_cpucp_ipc, mbox);
	unsigned int id = chan - ipc->chans;
	unsigned long flags;

	if (ipc->rx_chans && !(ipc->rx_chans & BIT(id)))
		return;

	if (ipc->desc->v2_mbox)
		qcom_cpucp_update_rx(ipc, ipc->desc->enable_reg, BIT(id), false);

	spin_lock_irqsave(&ipc->chans_locks[id], flags);
	chan->con_priv = NULL;
	spin_unlock_irqrestore(&ipc->chans_locks[id], flags);
}

static int qcom_cpucp_mbox_send_data(struct mbox_chan *chan, void *data)
{
	struct qcom_cpucp_ipc *cpucp_ipc = container_of(chan->mbox, struct qcom_cpucp_ipc, mbox);
	unsigned int chan_id = chan - cpucp_ipc->chans;
	const struct qcom_cpucp_mbox_desc *desc = cpucp_ipc->desc;
	u32 offset = desc->v2_mbox ? (chan_id * desc->chan_stride) : 0;
	u32 val = CPUCP_SEND_IRQ_VAL;

	if (desc->v2_mbox) {
		if (data == NULL)
			return 0;
		val = *(u32 *)data;
	}

	writel(val, cpucp_ipc->tx_irq_base + desc->send_reg + offset);

	return 0;
}

static const struct mbox_chan_ops cpucp_mbox_chan_ops = {
	.startup = qcom_cpucp_mbox_startup,
	.send_data = qcom_cpucp_mbox_send_data,
	.shutdown = qcom_cpucp_mbox_shutdown
};

static int qcom_cpucp_ipc_setup_mbox(struct qcom_cpucp_ipc *cpucp_ipc)
{
	struct mbox_controller *mbox;
	struct device *dev = cpucp_ipc->dev;

	mbox = &cpucp_ipc->mbox;
	mbox->dev = dev;
	mbox->num_chans = cpucp_ipc->desc->num_chans;
	mbox->chans = cpucp_ipc->chans;
	mbox->ops = &cpucp_mbox_chan_ops;
	mbox->txdone_irq = false;
	mbox->txdone_poll = false;

	return mbox_controller_register(mbox);
}

static int qcom_cpucp_probe(struct platform_device *pdev)
{
	const struct qcom_cpucp_mbox_desc *desc;
	struct qcom_cpucp_ipc *cpucp_ipc;
	struct resource *res;
	unsigned long flags = IRQF_TRIGGER_HIGH | IRQF_NO_SUSPEND;
	int i, ret;

	desc = device_get_match_data(&pdev->dev);
	if (!desc)
		return -EINVAL;

	cpucp_ipc = devm_kzalloc(&pdev->dev, sizeof(*cpucp_ipc), GFP_KERNEL);
	if (!cpucp_ipc)
		return -ENOMEM;

	cpucp_ipc->dev = &pdev->dev;
	cpucp_ipc->desc = desc;

	res = platform_get_resource_byname(pdev, IORESOURCE_MEM, "tx");
	if (!res) {
		dev_err(&pdev->dev, "Failed to get the device base address\n");
		return -ENODEV;
	}

	cpucp_ipc->tx_irq_base = devm_ioremap(&pdev->dev, res->start,
			resource_size(res));
	if (!cpucp_ipc->tx_irq_base) {
		dev_err(&pdev->dev, "Failed to ioremap cpucp tx irq addr\n");
		return -ENOMEM;
	}

	res = platform_get_resource_byname(pdev, IORESOURCE_MEM, "rx");
	if (!res) {
		dev_err(&pdev->dev, "Failed to get the device base address\n");
		return -ENODEV;
	}

	cpucp_ipc->rx_irq_base = devm_ioremap(&pdev->dev, res->start,
			resource_size(res));
	if (!cpucp_ipc->rx_irq_base) {
		dev_err(&pdev->dev, "Failed to ioremap cpucp rx irq addr\n");
		return -ENOMEM;
	}

	cpucp_ipc->chans = devm_kzalloc(&pdev->dev, desc->num_chans *
					sizeof(struct mbox_chan), GFP_KERNEL);
	if (!cpucp_ipc->chans)
		return -ENOMEM;

	cpucp_ipc->chans_locks = devm_kzalloc(&pdev->dev, desc->num_chans *
					sizeof(spinlock_t), GFP_KERNEL);
	if (!cpucp_ipc->chans_locks)
		return -ENOMEM;
	for (i = 0; i < desc->num_chans; i++)
		spin_lock_init(&cpucp_ipc->chans_locks[i]);

	cpucp_ipc->irq = platform_get_irq(pdev, 0);
	if (cpucp_ipc->irq < 0) {
		dev_err(&pdev->dev, "Failed to get the IRQ\n");
		return cpucp_ipc->irq;
	}

	if (of_property_present(pdev->dev.of_node, "qcom,rx-chans")) {
		ret = of_property_read_u32(pdev->dev.of_node, "qcom,rx-chans",
					   &cpucp_ipc->rx_chans);
		if (ret || !cpucp_ipc->rx_chans ||
		    cpucp_ipc->rx_chans & ~GENMASK(desc->num_chans - 1, 0))
			return dev_err_probe(&pdev->dev, -EINVAL, "Invalid RX channel mask\n");
		flags |= IRQF_SHARED;
	}
	qcom_cpucp_route_rx(cpucp_ipc, false);
	ret = devm_request_irq(&pdev->dev, cpucp_ipc->irq,
			desc->v2_mbox ? qcom_cpucp_v2_mbox_rx_interrupt : qcom_cpucp_rx_interrupt,
			flags, "qcom_cpucp", cpucp_ipc);

	if (ret < 0)
		return dev_err_probe(&pdev->dev, ret, "Failed to register the irq\n");

	qcom_cpucp_route_rx(cpucp_ipc, true);

	ret = qcom_cpucp_ipc_setup_mbox(cpucp_ipc);
	if (ret) {
		qcom_cpucp_route_rx(cpucp_ipc, false);
		return dev_err_probe(&pdev->dev, ret, "Failed to create mailbox\n");
	}

	platform_set_drvdata(pdev, cpucp_ipc);

	return 0;
}

static void qcom_cpucp_remove(struct platform_device *pdev)
{
	struct qcom_cpucp_ipc *cpucp_ipc = platform_get_drvdata(pdev);

	mbox_controller_unregister(&cpucp_ipc->mbox);
	qcom_cpucp_route_rx(cpucp_ipc, false);
}

static const struct qcom_cpucp_mbox_desc cpucp_mbox_desc = {
	.send_reg = 0xC,
	.chan_stride = 0x1000,
	.status_reg = 0x30C,
	.clear_reg = 0x308,
	.v2_mbox = false,
	.num_chans = 2,
};

static const struct qcom_cpucp_mbox_desc cpucp_v2_mbox_desc = {
	.rx_reg = 0x100,
	.send_reg = 0x104,
	.chan_stride = 0x8,
	.map_reg = 0x4000,
	.status_reg = 0x4400,
	.clear_reg = 0x4800,
	.enable_reg = 0x4C00,
	.v2_mbox = true,
	.num_chans = 8,
};

static const struct of_device_id qcom_cpucp_of_match[] = {
	{ .compatible = "qcom,cpucp-v2", .data = &cpucp_v2_mbox_desc},
	{ .compatible = "qcom,cpucp", .data = &cpucp_mbox_desc},
	{}
};
MODULE_DEVICE_TABLE(of, qcom_cpucp_of_match);

static struct platform_driver qcom_cpucp_driver = {
	.probe = qcom_cpucp_probe,
	.remove = qcom_cpucp_remove,
	.driver = {
		.name = "qcom_cpucp",
		.of_match_table = qcom_cpucp_of_match,
		.suppress_bind_attrs = true,
	},
};
module_platform_driver(qcom_cpucp_driver);

MODULE_DESCRIPTION("QTI CPUCP Driver");
MODULE_LICENSE("GPL");
