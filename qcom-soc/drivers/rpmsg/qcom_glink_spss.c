// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2018-2019, 2021 The Linux Foundation. All rights reserved.
 * Copyright (c) 2022-2024 Qualcomm Innovation Center, Inc. All rights reserved.
 */

#include <linux/module.h>
#include <linux/io.h>
#include <linux/of.h>
#include <linux/of_address.h>
#include <linux/of_irq.h>
#include <linux/interrupt.h>
#include <linux/mailbox_client.h>
#include <linux/platform_device.h>
#include <linux/slab.h>
#include <linux/sizes.h>
#include <linux/soc/qcom/smem.h>
#include <linux/rpmsg/qcom_glink.h>

#include "qcom_glink_fifo.h"

#define SMEM_GLINK_NATIVE_XPRT_DESCRIPTOR	478
#define SPSS_TX_FIFO_SIZE SZ_2K
#define SPSS_RX_FIFO_SIZE SZ_2K

struct glink_spss_cfg {
	__le32 tx_tail;
	__le32 tx_head;
	__le32 tx_fifo_size;
	__le32 rx_tail;
	__le32 rx_head;
	__le32 rx_fifo_size;
};

struct glink_spss_pipe {
	struct qcom_glink_pipe native;

	__le32 *tail;
	__le32 *head;

	void *fifo;

	struct qcom_glink_spss *spss;
};

struct qcom_glink_spss {
	struct device dev;

	int irq;
	char irqname[32];
	struct qcom_glink *glink;

	struct mbox_client mbox_client;
	struct mbox_chan *mbox_chan;

	struct glink_spss_pipe *tx_pipe;
	struct glink_spss_pipe *rx_pipe;

	u32 remote_pid;
};

#define to_spss_pipe(p) container_of(p, struct glink_spss_pipe, native)

static void glink_spss_reset(struct glink_spss_pipe *np)
{
	*np->head = cpu_to_le32(0);
	*np->tail = cpu_to_le32(0);
}

static size_t glink_spss_rx_avail(struct qcom_glink_pipe *np)
{
	struct glink_spss_pipe *pipe = to_spss_pipe(np);

	return glink_fifo_avail(np->length, le32_to_cpu(READ_ONCE(*pipe->head)),
				le32_to_cpu(READ_ONCE(*pipe->tail)), false);
}

static void glink_spss_rx_peek(struct qcom_glink_pipe *np, void *data,
			       unsigned int offset, size_t count)
{
	struct glink_spss_pipe *pipe = to_spss_pipe(np);

	glink_fifo_peek(pipe->fifo, np->length, le32_to_cpu(READ_ONCE(*pipe->tail)),
			data, offset, count);
}

static void glink_spss_rx_advance(struct qcom_glink_pipe *np, size_t count)
{
	struct glink_spss_pipe *pipe = to_spss_pipe(np);

	glink_fifo_advance(pipe->tail, np->length, count);
}

static size_t glink_spss_tx_avail(struct qcom_glink_pipe *np)
{
	struct glink_spss_pipe *pipe = to_spss_pipe(np);

	return glink_fifo_avail(np->length, le32_to_cpu(READ_ONCE(*pipe->head)),
				le32_to_cpu(READ_ONCE(*pipe->tail)), true);
}

static void glink_spss_tx_write(struct qcom_glink_pipe *np, const void *hdr, size_t hlen,
				const void *data, size_t dlen)
{
	struct glink_spss_pipe *pipe = to_spss_pipe(np);

	glink_fifo_write(pipe->fifo, np->length, pipe->head, pipe->tail, hdr, hlen, data, dlen);
}

static void glink_spss_tx_kick(struct qcom_glink_pipe *np)
{
	struct qcom_glink_spss *spss = to_spss_pipe(np)->spss;
	int ret;

	ret = mbox_send_message(spss->mbox_chan, NULL);
	if (ret < 0)
		dev_err_ratelimited(&spss->dev, "failed to notify remote: %d\n", ret);
	else
		mbox_client_txdone(spss->mbox_chan, 0);
}

static irqreturn_t qcom_glink_spss_intr(int irq, void *data)
{
	struct qcom_glink_spss *spss = data;

	qcom_glink_native_rx(spss->glink);

	return IRQ_HANDLED;
}

static void qcom_glink_spss_release(struct device *dev)
{
	struct qcom_glink_spss *spss = container_of(dev, struct qcom_glink_spss, dev);

	kfree(spss);
}

static int glink_spss_advertise_cfg(struct device *dev,
				    u32 size, phys_addr_t addr)
{
	struct device_node *np = dev->of_node;
	__le64 __iomem *spss_addr;
	__le32 __iomem *spss_size;
	struct resource addr_r;
	struct resource size_r;
	int addr_idx;
	int size_idx;

	addr_idx = of_property_match_string(np, "reg-names", "qcom,spss-addr");
	size_idx = of_property_match_string(np, "reg-names", "qcom,spss-size");
	if (addr_idx < 0 || size_idx < 0) {
		dev_err(dev, "failed to find location registers\n");
		return -EINVAL;
	}

	if (of_address_to_resource(np, addr_idx, &addr_r) ||
	    of_address_to_resource(np, size_idx, &size_r) ||
	    resource_size(&addr_r) < sizeof(*spss_addr) ||
	    resource_size(&size_r) < sizeof(*spss_size) ||
	    !IS_ALIGNED(addr_r.start, sizeof(*spss_addr)) ||
	    !IS_ALIGNED(size_r.start, sizeof(*spss_size)))
		return -EINVAL;

	spss_addr = ioremap(addr_r.start, sizeof(*spss_addr));
	if (!spss_addr)
		return -ENOMEM;

	spss_size = ioremap(size_r.start, sizeof(*spss_size));
	if (!spss_size) {
		iounmap(spss_addr);
		return -ENOMEM;
	}

	wmb();
	writeq_relaxed(addr, spss_addr);
	writel_relaxed(size, spss_size);
	iounmap(spss_addr);
	iounmap(spss_size);

	return 0;
}

struct qcom_glink_spss *qcom_glink_spss_register(struct device *parent,
						 struct device_node *node)
{
	struct glink_spss_pipe *rx_pipe;
	struct glink_spss_pipe *tx_pipe;
	struct qcom_glink_spss *spss;
	struct glink_spss_cfg *cfg;
	struct qcom_glink *glink;
	struct device *dev;
	u32 remote_pid;
	size_t tx_size;
	size_t rx_size;
	size_t size;
	int ret;


	spss = kzalloc(sizeof(*spss), GFP_KERNEL);
	if (!spss)
		return ERR_PTR(-ENOMEM);

	dev = &spss->dev;

	dev->parent = parent;
	dev->of_node = node;
	dev->release = qcom_glink_spss_release;
	device_initialize(dev);
	ret = dev_set_name(dev, "%s:%pOFn", dev_name(parent->parent), node);
	if (!ret)
		ret = device_add(dev);
	if (ret) {
		pr_err("failed to register glink edge\n");
		put_device(dev);
		return ERR_PTR(ret);
	}

	ret = of_property_read_u32(dev->of_node, "qcom,remote-pid",
				   &remote_pid);
	if (ret) {
		dev_err(dev, "failed to parse qcom,remote-pid\n");
		goto err_put_dev;
	}

	spss->remote_pid = remote_pid;

	rx_pipe = devm_kzalloc(dev, sizeof(*rx_pipe), GFP_KERNEL);
	tx_pipe = devm_kzalloc(dev, sizeof(*tx_pipe), GFP_KERNEL);
	if (!rx_pipe || !tx_pipe) {
		ret = -ENOMEM;
		goto err_put_dev;
	}

	tx_size = SPSS_TX_FIFO_SIZE;
	rx_size = SPSS_RX_FIFO_SIZE;
	size = tx_size + rx_size + sizeof(*cfg);
	ret = qcom_smem_alloc(remote_pid,
			      SMEM_GLINK_NATIVE_XPRT_DESCRIPTOR, size);
	if (ret && ret != -EEXIST) {
		dev_err(dev, "failed to allocate glink descriptors\n");
		goto err_put_dev;
	}

	cfg = qcom_smem_get(remote_pid,
			    SMEM_GLINK_NATIVE_XPRT_DESCRIPTOR, &size);
	if (IS_ERR(cfg)) {
		dev_err(dev, "failed to acquire xprt descriptor\n");
		ret = PTR_ERR(cfg);
		goto err_put_dev;
	}
	if (size != tx_size + rx_size + sizeof(*cfg)) {
		dev_err(dev, "glink descriptor of invalid size\n");
		ret = -EINVAL;
		goto err_put_dev;
	}

	scnprintf(spss->irqname, 32, "glink-native-%u", remote_pid);
	spss->irq = of_irq_get(spss->dev.of_node, 0);
	if (spss->irq <= 0) {
		ret = spss->irq ?: -EINVAL;
		goto err_put_dev;
	}
	ret = devm_request_irq(&spss->dev, spss->irq, qcom_glink_spss_intr,
			       IRQF_NO_SUSPEND | IRQF_NO_AUTOEN,
			       spss->irqname, spss);
	if (ret) {
		dev_err(&spss->dev, "failed to request IRQ\n");
		goto err_put_dev;
	}

	spss->mbox_client.dev = &spss->dev;
	spss->mbox_client.knows_txdone = true;
	spss->mbox_chan = mbox_request_channel(&spss->mbox_client, 0);
	if (IS_ERR(spss->mbox_chan)) {
		ret = dev_err_probe(&spss->dev, PTR_ERR(spss->mbox_chan),
				    "failed to acquire IPC channel\n");
		goto err_put_dev;
	}

	cfg->tx_fifo_size = cpu_to_le32(tx_size);
	cfg->rx_fifo_size = cpu_to_le32(rx_size);

	tx_pipe->spss = spss;
	spss->tx_pipe = tx_pipe;
	tx_pipe->tail = &cfg->tx_tail;
	tx_pipe->head = &cfg->tx_head;
	tx_pipe->native.length = tx_size;
	tx_pipe->fifo = (u8 *)cfg + sizeof(*cfg);

	rx_pipe->spss = spss;
	spss->rx_pipe = rx_pipe;
	rx_pipe->tail = &cfg->rx_tail;
	rx_pipe->head = &cfg->rx_head;
	rx_pipe->native.length = rx_size;
	rx_pipe->fifo = (u8 *)cfg + sizeof(*cfg) + tx_size;

	rx_pipe->native.avail = glink_spss_rx_avail;
	rx_pipe->native.peek = glink_spss_rx_peek;
	rx_pipe->native.advance = glink_spss_rx_advance;

	tx_pipe->native.avail = glink_spss_tx_avail;
	tx_pipe->native.write = glink_spss_tx_write;
	tx_pipe->native.kick = glink_spss_tx_kick;

	*rx_pipe->tail = 0;
	*tx_pipe->head = 0;

	ret = glink_spss_advertise_cfg(dev, size, qcom_smem_virt_to_phys(cfg));
	if (ret)
		goto err_free_mbox;

	glink = qcom_glink_native_probe(dev,
					GLINK_FEATURE_INTENT_REUSE,
					&rx_pipe->native, &tx_pipe->native,
					false);
	if (IS_ERR(glink)) {
		ret = PTR_ERR(glink);
		goto err_free_mbox;
	}

	spss->glink = glink;

	enable_irq(spss->irq);

	ret = qcom_glink_native_start(glink);
	if (ret) {
		qcom_glink_spss_unregister(spss);
		return ERR_PTR(ret);
	}

	return spss;

err_free_mbox:
	mbox_free_channel(spss->mbox_chan);

err_put_dev:
	device_unregister(dev);

	return ERR_PTR(ret);
}
EXPORT_SYMBOL_GPL(qcom_glink_spss_register);

void qcom_glink_spss_unregister(struct qcom_glink_spss *spss)
{
	if (!spss)
		return;

	disable_irq(spss->irq);

	qcom_glink_native_remove(spss->glink);

	mbox_free_channel(spss->mbox_chan);

	glink_spss_reset(spss->tx_pipe);
	glink_spss_reset(spss->rx_pipe);

	device_unregister(&spss->dev);
}
EXPORT_SYMBOL_GPL(qcom_glink_spss_unregister);

MODULE_DESCRIPTION("QTI GLINK SPSS driver");
MODULE_LICENSE("GPL");
