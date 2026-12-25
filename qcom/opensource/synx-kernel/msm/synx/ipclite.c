// SPDX-License-Identifier: GPL-2.0-only
/*
 * Copyright (c) 2021-2024, Qualcomm Innovation Center, Inc. All rights reserved.
 */
#define pr_fmt(fmt) "%s:%s: " fmt, KBUILD_MODNAME, __func__

#include <linux/module.h>
#include <linux/irq.h>
#include <linux/interrupt.h>
#include <linux/irqdomain.h>
#include <linux/platform_device.h>

#include <linux/of.h>
#include <linux/of_address.h>
#include <linux/of_irq.h>
#include <asm/memory.h>
#include <linux/sizes.h>

#include <linux/hwspinlock.h>

#include <linux/sysfs.h>

#include "ipclite_client.h"
#include "ipclite.h"

static struct ipclite_info *ipclite;
static struct ipclite_client __rcu *synx_client;
static DEFINE_MUTEX(synx_client_lock);
static struct ipclite_client __rcu *test_client;
static struct ipclite_debug_info *ipclite_dbg_info;
static struct ipclite_debug_struct *ipclite_dbg_struct;
static struct ipclite_debug_inmem_buf *ipclite_dbg_inmem;
static struct mutex ssr_mutex;
static bool ipclite_online;

static uint32_t ipclite_debug_level = IPCLITE_ERR | IPCLITE_WARN | IPCLITE_INFO;
static uint32_t ipclite_debug_control = IPCLITE_DMESG_LOG, ipclite_debug_dump;
static uint32_t enabled_hosts, partitions, major_ver, minor_ver;
static uint64_t feature_mask;

static inline bool is_host_enabled(uint32_t host)
{
	return (1U & (enabled_hosts >> host));
}

static inline bool is_loopback_except_apps(uint32_t h0, uint32_t h1)
{
	return (h0 == h1 && h0 != IPCMEM_APPS);
}

static void ipclite_inmem_log(const char *psztStr, ...)
{
	uint32_t local_index = 0;
	va_list pArgs;

	if (!ipclite_dbg_info || !ipclite_dbg_inmem)
		return;
	va_start(pArgs, psztStr);

	/* Incrementing the index atomically and storing the index in local variable */
	local_index = ipclite_global_atomic_inc((ipclite_atomic_int32_t *)
							&ipclite_dbg_info->debug_log_index);
	local_index %= IPCLITE_LOG_BUF_SIZE;

	/* Writes data on the index location */
	vsnprintf(ipclite_dbg_inmem->IPCLITELog[local_index], IPCLITE_LOG_MSG_SIZE, psztStr, pArgs);

	va_end(pArgs);
}

static void ipclite_dump_debug_struct(void)
{
	int i = 0, host = 0;
	struct ipclite_debug_struct *temp_dbg_struct;

	/* Check if debug structures are initialized */
	if (!ipclite_dbg_info || !ipclite_dbg_struct) {
		pr_err("Debug Structures not initialized\n");
		return;
	}

	/* Check if debug structures are enabled before printing */
	if (!(IS_DEBUG_CONFIG(IPCLITE_DBG_STRUCT))) {
		pr_err("Debug Structures not enabled\n");
		return;
	}

	/* Dumping the debug structures */
	pr_info("------------------- Dumping IPCLite Debug Structure -------------------\n");

	for (host = 0; host < IPCMEM_NUM_HOSTS; host++) {
		if (!is_host_enabled(host))
			continue;
		temp_dbg_struct = (struct ipclite_debug_struct *)
					(((char *)ipclite_dbg_struct) +
					(sizeof(*temp_dbg_struct) * host));

		pr_info("---------- Host ID: %d dbg_mem:%p ----------\n",
				host, temp_dbg_struct);
		pr_info("Total Signals Sent : %d Total Signals Received : %d\n",
				temp_dbg_struct->dbg_info_overall.total_numsig_sent,
				temp_dbg_struct->dbg_info_overall.total_numsig_recv);
		pr_info("Last Signal Sent to Host ID : %d Last Signal Received from Host ID : %d\n",
				temp_dbg_struct->dbg_info_overall.last_sent_host_id,
				temp_dbg_struct->dbg_info_overall.last_recv_host_id);
		pr_info("Last Signal ID Sent : %d Last Signal ID Received : %d\n",
				temp_dbg_struct->dbg_info_overall.last_sigid_sent,
				temp_dbg_struct->dbg_info_overall.last_sigid_recv);

		for (i = 0; i < IPCMEM_NUM_HOSTS; i++) {
			if (!is_host_enabled(i))
				continue;
			pr_info("----------> Host ID : %d Host ID : %d\n", host, i);
			pr_info("No. of Messages Sent : %d No. of Messages Received : %d\n",
			temp_dbg_struct->dbg_info_host[i].numsig_sent,
			temp_dbg_struct->dbg_info_host[i].numsig_recv);
			pr_info("No. of Interrupts Received : %d\n",
			temp_dbg_struct->dbg_info_host[i].num_intr);
			pr_info("TX Write Index : %d TX Read Index : %d\n",
			temp_dbg_struct->dbg_info_host[i].tx_wr_index,
			temp_dbg_struct->dbg_info_host[i].tx_rd_index);
			pr_info("TX Write Index[0] : %d TX Read Index[0] : %d\n",
			temp_dbg_struct->dbg_info_host[i].prev_tx_wr_index[0],
			temp_dbg_struct->dbg_info_host[i].prev_tx_rd_index[0]);
			pr_info("TX Write Index[1] : %d TX Read Index[1] : %d\n",
			temp_dbg_struct->dbg_info_host[i].prev_tx_wr_index[1],
			temp_dbg_struct->dbg_info_host[i].prev_tx_rd_index[1]);
			pr_info("RX Write Index : %d RX Read Index : %d\n",
			temp_dbg_struct->dbg_info_host[i].rx_wr_index,
			temp_dbg_struct->dbg_info_host[i].rx_rd_index);
			pr_info("RX Write Index[0] : %d RX Read Index[0] : %d\n",
			temp_dbg_struct->dbg_info_host[i].prev_rx_wr_index[0],
			temp_dbg_struct->dbg_info_host[i].prev_rx_rd_index[0]);
			pr_info("RX Write Index[1] : %d RX Read Index[1] : %d\n",
			temp_dbg_struct->dbg_info_host[i].prev_rx_wr_index[1],
			temp_dbg_struct->dbg_info_host[i].prev_rx_rd_index[1]);
		}
	}
	return;
}

static void ipclite_dump_inmem_logs(void)
{
	int i = 0;
	uint32_t local_index = 0;

	/* Check if debug and inmem structures are initialized */
	if (!ipclite_dbg_info || !ipclite_dbg_inmem) {
		pr_err("Debug structures not initialized\n");
		return;
	}

	/* Check if debug structures are enabled before printing */
	if (!(IS_DEBUG_CONFIG(IPCLITE_INMEM_LOG))) {
		pr_err("In-Memory Logs not enabled\n");
		return;
	}

	/* Dumping the debug in-memory logs */
	pr_info("------------------- Dumping In-Memory Logs -------------------\n");

	/* Storing the index atomically in local variable */
	local_index = ipclite_global_atomic_load_u32((ipclite_atomic_uint32_t *)
							&ipclite_dbg_info->debug_log_index);

	/* Printing from current index till the end of buffer */
	for (i = local_index % IPCLITE_LOG_BUF_SIZE; i < IPCLITE_LOG_BUF_SIZE; i++) {
		if (ipclite_dbg_inmem->IPCLITELog[i][0])
			pr_info("%.*s\n", IPCLITE_LOG_MSG_SIZE, ipclite_dbg_inmem->IPCLITELog[i]);
	}

	/* Printing from 0th index to current-1 index */
	for (i = 0; i < local_index % IPCLITE_LOG_BUF_SIZE; i++) {
		if (ipclite_dbg_inmem->IPCLITELog[i][0])
			pr_info("%.*s\n", IPCLITE_LOG_MSG_SIZE, ipclite_dbg_inmem->IPCLITELog[i]);
	}

	return;
}

int ipclite_hw_mutex_acquire(void)
{
	unsigned long flags;
	int ret;

	if (unlikely(!ipclite || !ipclite->ipcmem.toc_data.host_info)) {
		pr_err("IPCLite not initialized\n");
		return -ENOMEM;
	}
	ret = hwspin_lock_timeout_irqsave(ipclite->hwlock,
					HWSPINLOCK_TIMEOUT, &flags);
	if (ret) {
		pr_err("Hw mutex lock acquire failed\n");
		return ret;
	}
	ipclite->hw_mutex_flags = flags;
	ipclite->ipcmem.toc_data.host_info->hwlock_owner = IPCMEM_APPS;
	return ret;
}
EXPORT_SYMBOL(ipclite_hw_mutex_acquire);

int ipclite_hw_mutex_release(void)
{
	unsigned long flags;

	if (unlikely(!ipclite || !ipclite->ipcmem.toc_data.host_info)) {
		pr_err("IPCLite not initialized\n");
		return -ENOMEM;
	}
	if (ipclite->ipcmem.toc_data.host_info->hwlock_owner != IPCMEM_APPS)
		return -EINVAL;

	ipclite->ipcmem.toc_data.host_info->hwlock_owner = IPCMEM_INVALID_HOST;
	flags = ipclite->hw_mutex_flags;
	hwspin_unlock_irqrestore(ipclite->hwlock, &flags);
	return 0;
}
EXPORT_SYMBOL(ipclite_hw_mutex_release);

/* Atomic Functions Start */
void ipclite_atomic_init_u32(ipclite_atomic_uint32_t *addr, uint32_t data)
{
	BUG_ON(addr == NULL);

	atomic_set(addr, data);
}
EXPORT_SYMBOL(ipclite_atomic_init_u32);

void ipclite_atomic_init_i32(ipclite_atomic_int32_t *addr, int32_t data)
{
	BUG_ON(addr == NULL);

	atomic_set(addr, data);
}
EXPORT_SYMBOL(ipclite_atomic_init_i32);

void ipclite_global_atomic_store_u32(ipclite_atomic_uint32_t *addr, uint32_t data)
{
	BUG_ON(addr == NULL);

	ATOMIC_HW_MUTEX_ACQUIRE;

	atomic_set(addr, data);

	ATOMIC_HW_MUTEX_RELEASE;
}
EXPORT_SYMBOL(ipclite_global_atomic_store_u32);

void ipclite_global_atomic_store_i32(ipclite_atomic_int32_t *addr, int32_t data)
{
	BUG_ON(addr == NULL);

	ATOMIC_HW_MUTEX_ACQUIRE;

	atomic_set(addr, data);

	ATOMIC_HW_MUTEX_RELEASE;
}
EXPORT_SYMBOL(ipclite_global_atomic_store_i32);

uint32_t ipclite_global_atomic_load_u32(ipclite_atomic_uint32_t *addr)
{
	uint32_t ret = 0;

	BUG_ON(addr == NULL);

	ATOMIC_HW_MUTEX_ACQUIRE;

	ret = atomic_read(addr);

	ATOMIC_HW_MUTEX_RELEASE;

	return ret;
}
EXPORT_SYMBOL(ipclite_global_atomic_load_u32);

int32_t ipclite_global_atomic_load_i32(ipclite_atomic_int32_t *addr)
{
	int32_t ret = 0;

	BUG_ON(addr == NULL);

	ATOMIC_HW_MUTEX_ACQUIRE;

	ret = atomic_read(addr);

	ATOMIC_HW_MUTEX_RELEASE;

	return ret;
}
EXPORT_SYMBOL(ipclite_global_atomic_load_i32);

uint32_t ipclite_global_test_and_set_bit(uint32_t nr, ipclite_atomic_uint32_t *addr)
{
	uint32_t ret = 0, mask = (1 << nr);

	BUG_ON(addr == NULL);

	ATOMIC_HW_MUTEX_ACQUIRE;

	ret = atomic_fetch_or(mask, addr);

	ATOMIC_HW_MUTEX_RELEASE;

	return ret;
}
EXPORT_SYMBOL(ipclite_global_test_and_set_bit);

uint32_t ipclite_global_test_and_clear_bit(uint32_t nr, ipclite_atomic_uint32_t *addr)
{
	uint32_t ret = 0, mask = (1 << nr);

	BUG_ON(addr == NULL);

	ATOMIC_HW_MUTEX_ACQUIRE;

	ret = atomic_fetch_and(~mask, addr);

	ATOMIC_HW_MUTEX_RELEASE;

	return ret;
}
EXPORT_SYMBOL(ipclite_global_test_and_clear_bit);

int32_t ipclite_global_atomic_inc(ipclite_atomic_int32_t *addr)
{
	int32_t ret = 0;

	BUG_ON(addr == NULL);

	ATOMIC_HW_MUTEX_ACQUIRE;

	ret = atomic_fetch_add(1, addr);

	ATOMIC_HW_MUTEX_RELEASE;

	return ret;
}
EXPORT_SYMBOL(ipclite_global_atomic_inc);

int32_t ipclite_global_atomic_dec(ipclite_atomic_int32_t *addr)
{
	int32_t ret = 0;

	BUG_ON(addr == NULL);

	ATOMIC_HW_MUTEX_ACQUIRE;

	ret = atomic_fetch_sub(1, addr);

	ATOMIC_HW_MUTEX_RELEASE;

	return ret;
}
EXPORT_SYMBOL(ipclite_global_atomic_dec);
/* Atomic Functions End */

static size_t ipcmem_rx_avail(struct ipclite_fifo *rx_fifo)
{
	size_t len = 0;
	u32 head = 0, tail = 0;

	head = le32_to_cpu(READ_ONCE(*rx_fifo->head));
	tail = le32_to_cpu(READ_ONCE(*rx_fifo->tail));
	if (head >= rx_fifo->length || tail >= rx_fifo->length ||
	    !IS_ALIGNED(head | tail, FIFO_ALIGNMENT))
		return 0;

	IPCLITE_OS_LOG(IPCLITE_DBG, "head=%d, tail=%d\n", head, tail);

	if (head < tail)
		len = rx_fifo->length - tail + head;
	else
		len = head - tail;

	if (WARN_ON_ONCE(len > rx_fifo->length))
		len = 0;

	IPCLITE_OS_LOG(IPCLITE_DBG, "len=%zu\n", len);

	return len;
}

static void ipcmem_rx_peak(struct ipclite_fifo *rx_fifo,
			       void *data, size_t count)
{
	size_t len = 0;
	u32 tail = 0;

	tail = le32_to_cpu(READ_ONCE(*rx_fifo->tail));

	if (tail >= rx_fifo->length || count > rx_fifo->length)
		return;

	len = min_t(size_t, count, rx_fifo->length - tail);
	if (len)
		memcpy_fromio(data, rx_fifo->fifo + tail, len);

	if (len != count)
		memcpy_fromio(data + len, rx_fifo->fifo, (count - len));
}

static void ipcmem_rx_advance(struct ipclite_fifo *rx_fifo,
				  size_t count, uint32_t core_id)
{
	u32 tail = 0;

	tail = le32_to_cpu(READ_ONCE(*rx_fifo->tail));

	tail += count;
	if (tail >= rx_fifo->length)
		tail %= rx_fifo->length;

	WRITE_ONCE(*rx_fifo->tail, cpu_to_le32(tail));

	/* Storing the debug data in debug structures */
	if (IS_DEBUG_CONFIG(IPCLITE_DBG_STRUCT)) {
		ipclite_dbg_struct->dbg_info_host[core_id].prev_rx_wr_index[1] =
				ipclite_dbg_struct->dbg_info_host[core_id].prev_rx_wr_index[0];
		ipclite_dbg_struct->dbg_info_host[core_id].prev_rx_wr_index[0] =
				ipclite_dbg_struct->dbg_info_host[core_id].rx_wr_index;
		ipclite_dbg_struct->dbg_info_host[core_id].rx_wr_index = *rx_fifo->head;

		ipclite_dbg_struct->dbg_info_host[core_id].prev_rx_rd_index[1] =
				ipclite_dbg_struct->dbg_info_host[core_id].prev_rx_rd_index[0];
		ipclite_dbg_struct->dbg_info_host[core_id].prev_rx_rd_index[0] =
				ipclite_dbg_struct->dbg_info_host[core_id].rx_rd_index;
		ipclite_dbg_struct->dbg_info_host[core_id].rx_rd_index = *rx_fifo->tail;

		ipclite_dbg_struct->dbg_info_overall.total_numsig_recv++;
		ipclite_dbg_struct->dbg_info_host[core_id].numsig_recv++;
	}
}

static size_t ipcmem_tx_avail(struct ipclite_fifo *tx_fifo)
{
	u32 head = 0, tail = 0, avail = 0;

	head = le32_to_cpu(READ_ONCE(*tx_fifo->head));
	tail = le32_to_cpu(READ_ONCE(*tx_fifo->tail));
	if (head >= tx_fifo->length || tail >= tx_fifo->length ||
	    !IS_ALIGNED(head | tail, FIFO_ALIGNMENT))
		return 0;

	if (tail <= head)
		avail = tx_fifo->length - head + tail;
	else
		avail = tail - head;

	if (avail < FIFO_FULL_RESERVE)
		avail = 0;
	else
		avail -= FIFO_FULL_RESERVE;

	if (WARN_ON_ONCE(avail > tx_fifo->length))
		avail = 0;

	return avail;
}

static unsigned int ipcmem_tx_write_one(struct ipclite_fifo *tx_fifo,
					    unsigned int head,
					    const void *data, size_t count)
{
	size_t len = 0;

	if (head >= tx_fifo->length || count > tx_fifo->length)
		return head;

	len = min_t(size_t, count, tx_fifo->length - head);
	if (len)
		memcpy_toio(tx_fifo->fifo + head, data, len);

	if (len != count)
		memcpy_toio(tx_fifo->fifo, data + len, count - len);

	head += count;
	if (head >= tx_fifo->length)
		head -= tx_fifo->length;

	return head;
}

static void ipcmem_tx_write(struct ipclite_fifo *tx_fifo,
			const void *data, size_t dlen, uint32_t core_id, uint32_t signal_id)
{
	unsigned int head = 0;

	head = le32_to_cpu(READ_ONCE(*tx_fifo->head));
	head = ipcmem_tx_write_one(tx_fifo, head, data, dlen);

	head = ALIGN(head, 8);
	if (head >= tx_fifo->length)
		head -= tx_fifo->length;

	/* Ensure ordering of fifo and head update */
	wmb();

	WRITE_ONCE(*tx_fifo->head, cpu_to_le32(head));

	IPCLITE_OS_LOG(IPCLITE_DBG, "head : %d core_id : %d signal_id : %d\n",
						*tx_fifo->head, core_id, signal_id);

	/* Storing the debug data in debug structures */
	if (IS_DEBUG_CONFIG(IPCLITE_DBG_STRUCT)) {
		ipclite_dbg_struct->dbg_info_host[core_id].prev_tx_wr_index[1] =
				ipclite_dbg_struct->dbg_info_host[core_id].prev_tx_wr_index[0];
		ipclite_dbg_struct->dbg_info_host[core_id].prev_tx_wr_index[0] =
				ipclite_dbg_struct->dbg_info_host[core_id].tx_wr_index;
		ipclite_dbg_struct->dbg_info_host[core_id].tx_wr_index = *tx_fifo->head;

		ipclite_dbg_struct->dbg_info_host[core_id].prev_tx_rd_index[1] =
				ipclite_dbg_struct->dbg_info_host[core_id].prev_tx_rd_index[0];
		ipclite_dbg_struct->dbg_info_host[core_id].prev_tx_rd_index[0] =
				ipclite_dbg_struct->dbg_info_host[core_id].tx_rd_index;
		ipclite_dbg_struct->dbg_info_host[core_id].tx_rd_index = *tx_fifo->tail;

		ipclite_dbg_struct->dbg_info_overall.total_numsig_sent++;
		ipclite_dbg_struct->dbg_info_host[core_id].numsig_sent++;
		ipclite_dbg_struct->dbg_info_overall.last_sent_host_id = core_id;
		ipclite_dbg_struct->dbg_info_overall.last_sigid_sent = signal_id;
	}
}

static size_t ipclite_rx_avail(struct ipclite_channel *channel)
{
	return channel->rx_fifo->avail(channel->rx_fifo);
}

static void ipclite_rx_peak(struct ipclite_channel *channel,
			       void *data, size_t count)
{
	channel->rx_fifo->peak(channel->rx_fifo, data, count);
}

static void ipclite_rx_advance(struct ipclite_channel *channel,
					size_t count)
{
	channel->rx_fifo->advance(channel->rx_fifo, count, channel->remote_pid);
}

static size_t ipclite_tx_avail(struct ipclite_channel *channel)
{
	return channel->tx_fifo->avail(channel->tx_fifo);
}

static int ipclite_rx_data(struct ipclite_channel *channel, u32 signal)
{
	struct ipclite_client *client;
	unsigned long flags;
	u64 data;

	spin_lock_irqsave(&channel->rx_lock, flags);
	if (ipclite_rx_avail(channel) < sizeof(data)) {
		spin_unlock_irqrestore(&channel->rx_lock, flags);
		return -EAGAIN;
	}

	rmb();
	ipclite_rx_peak(channel, &data, sizeof(data));
	mb();
	ipclite_rx_advance(channel, sizeof(data));
	spin_unlock_irqrestore(&channel->rx_lock, flags);

	rcu_read_lock();
	if (signal == IPCLITE_MSG_SIGNAL)
		client = rcu_dereference(synx_client);
	else
		client = rcu_dereference(test_client);
	if (client)
		client->callback(channel->remote_pid, data, client->priv_data);
	rcu_read_unlock();
	return 0;
}

static irqreturn_t ipclite_intr(int irq, void *data)
{
	struct ipclite_irq_info *info = data;
	struct ipclite_channel *channel = info->channel;
	u32 signal = info->signal_id;

	if (IS_DEBUG_CONFIG(IPCLITE_DBG_STRUCT)) {
		ipclite_dbg_struct->dbg_info_host[channel->remote_pid].num_intr++;
		ipclite_dbg_struct->dbg_info_overall.last_recv_host_id = channel->remote_pid;
		ipclite_dbg_struct->dbg_info_overall.last_sigid_recv = signal;
	}

	if (signal == IPCLITE_MSG_SIGNAL || signal == IPCLITE_TEST_SIGNAL) {
		while (!ipclite_rx_data(channel, signal))
			cpu_relax();
	}
	return IRQ_HANDLED;
}

static int ipclite_send(struct ipclite_channel *channel, u32 signal, const u64 *data)
{
	struct mbox_chan *mbox;
	unsigned long flags;
	int ret;

	if (signal >= MAX_CHANNEL_SIGNALS)
		return -EINVAL;
	mbox = channel->irq_info[signal].mbox_chan;
	if (IS_ERR_OR_NULL(mbox))
		return -ENODEV;

	spin_lock_irqsave(&channel->tx_lock, flags);
	if (channel->status == IN_PROGRESS && READ_ONCE(*channel->gstatus_ptr) == ACTIVE)
		channel->status = ACTIVE;
	if (channel->status != ACTIVE) {
		ret = -EOPNOTSUPP;
		goto out;
	}
	if (data) {
		if (ipclite_tx_avail(channel) < sizeof(*data)) {
			ret = -EAGAIN;
			goto out;
		}
		/* Signal selection is per send, never part of the incoming IRQ identity. */
		channel->tx_fifo->write(channel->tx_fifo, data, sizeof(*data),
					channel->remote_pid, signal);
	}
	ret = mbox_send_message(mbox, NULL);
	if (ret >= 0) {
		mbox_client_txdone(mbox, 0);
		ret = 0;
	}
out:
	spin_unlock_irqrestore(&channel->tx_lock, flags);
	return ret;
}

static int ipclite_notify_core(int32_t proc_id, int32_t signal_id)
{
	if (proc_id < 0 || proc_id >= IPCMEM_NUM_HOSTS)
		return -EINVAL;
	return ipclite_send(&ipclite->channel[proc_id], signal_id, NULL);
}

static int map_ipcmem(struct ipclite_info *ipclite, const char *name)
{
	int ret = 0;
	struct device *dev;
	struct device_node *np;
	struct resource r;

	dev = ipclite->dev;

	np = of_parse_phandle(dev->of_node, name, 0);
	if (!np) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "No %s specified\n", name);
		return -EINVAL;
	}

	ret = of_address_to_resource(np, 0, &r);
	of_node_put(np);
	if (ret)
		return ret;

	if (!resource_size(&r) || resource_size(&r) > U32_MAX)
		return -EINVAL;
	ipclite->ipcmem.mem.aux_base = (u64)r.start;
	ipclite->ipcmem.mem.size = resource_size(&r);
	ipclite->ipcmem.mem.virt_base = devm_ioremap_wc(dev, r.start,
					resource_size(&r));
	if (!ipclite->ipcmem.mem.virt_base)
		return -ENOMEM;

	IPCLITE_OS_LOG(IPCLITE_DBG, "aux_base = %llu, size=%d,virt_base=%p\n",
			ipclite->ipcmem.mem.aux_base, ipclite->ipcmem.mem.size,
			ipclite->ipcmem.mem.virt_base);

	return ret;
}

/**
 * insert_magic_number() - Inserts the magic number in toc header
 *
 * Function computes a simple checksum of the contents in toc header
 * and stores the result in magic_number field in the toc header
 */
static void insert_magic_number(void)
{
	uint32_t *block = ipclite->ipcmem.mem.virt_base;
	size_t size = sizeof(struct ipcmem_toc_header) / sizeof(uint32_t);
	u32 checksum = IPCMEM_INIT_COMPLETED;

	/* Include the final ready bit, but publish it only after the layout is complete. */
	for (int i = 2; i < size; i++)
		checksum ^= block[i];
	WRITE_ONCE(block[0], ~checksum);
	wmb();
	WRITE_ONCE(ipclite->ipcmem.toc->hdr.init_done, IPCMEM_INIT_COMPLETED);
	wmb();
}

static int32_t setup_toc(struct ipclite_mem *ipcmem)
{
	size_t offset = 0;
	void *virt_base = ipcmem->mem.virt_base;
	struct ipcmem_offsets *offsets = &ipcmem->toc->offsets;
	struct ipcmem_toc_data *toc_data = &ipcmem->toc_data;

	/* Setup Offsets */
	offsets->host_info		= offset += IPCMEM_TOC_VAR_OFFSET;
	offsets->global_entry		= offset += sizeof(struct ipcmem_host_info);
	offsets->partition_info		= offset += sizeof(struct ipcmem_partition_entry);
	offsets->partition_entry	= offset += sizeof(struct ipcmem_partition_info);
	// offsets->debug		= virt_base + size - 64K;
	/* Offset to be used for any new structure added in toc (after partition_entry) */
	// offsets->new_struct	= offset += sizeof(struct ipcmem_partition_entry)*IPCMEM_NUM_HOSTS;

	IPCLITE_OS_LOG(IPCLITE_DBG, "toc_data offsets:");
	IPCLITE_OS_LOG(IPCLITE_DBG, "host_info = 0x%X", offsets->host_info);
	IPCLITE_OS_LOG(IPCLITE_DBG, "global_entry = 0x%X", offsets->global_entry);
	IPCLITE_OS_LOG(IPCLITE_DBG, "partition_info = 0x%X", offsets->partition_info);
	IPCLITE_OS_LOG(IPCLITE_DBG, "partition_entry = 0x%X", offsets->partition_entry);

	/* Point structures to the appropriate offset in TOC */
	toc_data->host_info		= ADD_OFFSET(virt_base, offsets->host_info);
	toc_data->global_entry		= ADD_OFFSET(virt_base, offsets->global_entry);
	toc_data->partition_info	= ADD_OFFSET(virt_base, offsets->partition_info);
	toc_data->partition_entry	= ADD_OFFSET(virt_base, offsets->partition_entry);

	return 0;
}

static void setup_global_partition(struct ipclite_mem *ipcmem, uint32_t base_offset)
{
	/*Fill in global partition details*/
	ipcmem->toc_data.global_entry->base_offset = base_offset;
	ipcmem->toc_data.global_entry->size = GLOBAL_PARTITION_SIZE;
	ipcmem->toc_data.global_entry->flags = GLOBAL_PARTITION_FLAGS;
	ipcmem->toc_data.global_entry->host0 = IPCMEM_GLOBAL_HOST;
	ipcmem->toc_data.global_entry->host1 = IPCMEM_GLOBAL_HOST;

	ipcmem->global_partition = ADD_OFFSET(ipcmem->mem.virt_base, base_offset);

	IPCLITE_OS_LOG(IPCLITE_DBG, "base_offset =%x,ipcmem->global_partition = %p\n",
				base_offset,
				ipcmem->global_partition);

	ipcmem->global_partition->hdr = global_partition_hdr;

	IPCLITE_OS_LOG(IPCLITE_DBG, "hdr.type = %x,hdr.offset = %x,hdr.size = %d\n",
				ipcmem->global_partition->hdr.partition_type,
				ipcmem->global_partition->hdr.region_offset,
				ipcmem->global_partition->hdr.region_size);
}

static void update_partition(struct ipclite_mem *ipcmem, uint32_t p)
{
	int host0 = ipcmem->toc_data.partition_entry[p].host0;
	int host1 = ipcmem->toc_data.partition_entry[p].host1;

	IPCLITE_OS_LOG(IPCLITE_DBG, "host0 = %d, host1=%d\n", host0, host1);

	ipcmem->partition[p] = ADD_OFFSET(ipcmem->mem.virt_base,
					ipcmem->toc_data.partition_entry[p].base_offset);

	IPCLITE_OS_LOG(IPCLITE_DBG, "partition[%d] = %p,partition_base_offset[%d]= %u ",
				p, ipcmem->partition[p],
				p, ipcmem->toc_data.partition_entry[p].base_offset);

	if (host0 == host1)
		ipcmem->partition[p]->hdr = loopback_partition_hdr;
	else
		ipcmem->partition[p]->hdr = default_partition_hdr;

	IPCLITE_OS_LOG(IPCLITE_DBG, "hdr.type = %x,hdr.offset = %x,hdr.size = %d",
				ipcmem->partition[p]->hdr.type,
				ipcmem->partition[p]->hdr.desc_offset,
				ipcmem->partition[p]->hdr.desc_size);
}

static int32_t setup_partitions(struct ipclite_mem *ipcmem, uint32_t base_offset)
{
	uint32_t p, host0, host1;
	uint32_t num_entry = 0;

	/*Fill in each valid ipcmem partition table entry*/
	for (host0 = 0; host0 < IPCMEM_NUM_HOSTS; host0++) {
		if (!is_host_enabled(host0))
			continue;
		for (host1 = host0; host1 < IPCMEM_NUM_HOSTS; host1++) {
			if (!is_host_enabled(host1) || is_loopback_except_apps(host0, host1))
				continue;
			ipcmem->toc_data.partition_entry[num_entry].base_offset = base_offset;
			ipcmem->toc_data.partition_entry[num_entry].size = DEFAULT_PARTITION_SIZE;
			ipcmem->toc_data.partition_entry[num_entry].flags = DEFAULT_PARTITION_FLAGS;
			ipcmem->toc_data.partition_entry[num_entry].host0 = host0;
			ipcmem->toc_data.partition_entry[num_entry].host1 = host1;

			base_offset += DEFAULT_PARTITION_SIZE;
			num_entry++;
		}
	}
	IPCLITE_OS_LOG(IPCLITE_DBG, "total partitions = %u", num_entry);

	ipcmem->partition = devm_kcalloc(ipclite->dev, num_entry, sizeof(*ipcmem->partition),
					 GFP_KERNEL);
	if (!ipcmem->partition) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Partition Allocation failed");
		return -ENOMEM;
	}

	/*Update appropriate partition based on partition entries*/
	for (p = 0; p < num_entry; p++)
		update_partition(ipcmem, p);

	/*Set up info to parse partition entries*/
	ipcmem->toc_data.partition_info->num_entries = partitions = num_entry;
	ipcmem->toc_data.partition_info->entry_size = sizeof(struct ipcmem_partition_entry);

	return 0;
}

static int ipclite_validate_layout(struct device_node *root, u32 size, u32 *host_mask)
{
	u32 hosts = 0, count, entries;

	for_each_available_child_of_node_scoped(root, channel) {
		u32 host, signals = 0;

		if (of_property_read_u32(channel, "qcom,remote-pid", &host) ||
		    host >= IPCMEM_NUM_HOSTS || (hosts & BIT(host)))
			return -EINVAL;
		hosts |= BIT(host);
		for_each_available_child_of_node_scoped(channel, irq) {
			u32 index;

			if (of_property_read_u32(irq, "index", &index) ||
			    index >= MAX_CHANNEL_SIGNALS || (signals & BIT(index)))
				return -EINVAL;
			signals |= BIT(index);
		}
		if (!(signals & BIT(IPCLITE_MSG_SIGNAL)) ||
		    (host == IPCMEM_APPS && !(signals & BIT(IPCLITE_MEM_INIT_SIGNAL))))
			return -EINVAL;
	}
	if (!(hosts & BIT(IPCMEM_APPS)))
		return -EINVAL;

	/* One APSS loopback, then a partition for each unordered pair of hosts. */
	count = hweight32(hosts);
	entries = 1 + count * (count - 1) / 2;
	if (IPCMEM_TOC_VAR_OFFSET + sizeof(struct ipcmem_host_info) +
	    sizeof(struct ipcmem_partition_info) +
	    (entries + 1) * sizeof(struct ipcmem_partition_entry) > IPCMEM_TOC_SIZE ||
	    IPCMEM_TOC_SIZE + GLOBAL_PARTITION_SIZE + entries * DEFAULT_PARTITION_SIZE +
	    DEBUG_PARTITION_SIZE > size)
		return -ENOSPC;

	*host_mask = hosts;
	return 0;
}

static int32_t ipcmem_init(struct ipclite_mem *ipcmem, struct device_node *pn)
{
	u32 gmem_offset = 0;
	int ret;

	ret = ipclite_validate_layout(pn, ipcmem->mem.size, &enabled_hosts);
	if (ret)
		return ret;
	memset_io(ipcmem->mem.virt_base, 0, ipcmem->mem.size);
	ipcmem->toc = ipcmem->mem.virt_base;
	IPCLITE_OS_LOG(IPCLITE_DBG, "toc_base = %p\n", ipcmem->toc);

	ret = setup_toc(ipcmem);
	if (ret) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Failed to set up toc");
		return ret;
	}

	/*Set up host related info*/
	ipcmem->toc_data.host_info->hwlock_owner = IPCMEM_INVALID_HOST;
	ipcmem->toc_data.host_info->configured_host = enabled_hosts;

	gmem_offset += IPCMEM_TOC_SIZE;
	setup_global_partition(ipcmem, gmem_offset);

	gmem_offset += GLOBAL_PARTITION_SIZE;
	ret = setup_partitions(ipcmem, gmem_offset);
	if (ret) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Failed to set up partitions");
		return ret;
	}

	return 0;
}

static void ipclite_device_release(struct device *dev)
{
	of_node_put(dev->of_node);
	kfree(dev);
}

static void ipclite_unregister_device(void *data)
{
	device_unregister(data);
}

static struct device *ipclite_add_child(struct device *parent, struct device_node *node)
{
	struct device *dev;
	int ret;

	dev = kzalloc(sizeof(*dev), GFP_KERNEL);
	if (!dev)
		return ERR_PTR(-ENOMEM);

	device_initialize(dev);
	dev->parent = parent;
	dev->release = ipclite_device_release;
	device_set_node(dev, of_fwnode_handle(of_node_get(node)));
	ret = dev_set_name(dev, "%s:%pOFn", dev_name(parent->parent ?: parent), node);
	if (!ret)
		ret = device_add(dev);
	if (ret) {
		put_device(dev);
		return ERR_PTR(ret);
	}

	/* Root devres releases IRQ, mailbox and signal device before the channel. */
	ret = devm_add_action_or_reset(ipclite->dev, ipclite_unregister_device, dev);
	return ret ? ERR_PTR(ret) : dev;
}

static void ipclite_free_mbox(void *data)
{
	mbox_free_channel(data);
}

static int ipclite_channel_irq_init(struct device *parent, struct device_node *node,
				     struct ipclite_channel *channel)
{
	static const char * const labels[] = { "msg", "mem-init", "version", "test", "ssr", "debug" };
	struct ipclite_irq_info *info;
	struct device *dev;
	u32 index;
	int ret;

	ret = of_property_read_u32(node, "index", &index);
	if (ret || index >= ARRAY_SIZE(labels) || index >= ARRAY_SIZE(channel->irq_info))
		return -EINVAL;
	info = &channel->irq_info[index];
	if (info->mbox_chan)
		return -EEXIST;

	dev = ipclite_add_child(parent, node);
	if (IS_ERR(dev))
		return PTR_ERR(dev);
	info->irq = of_irq_get(node, 0);
	if (info->irq <= 0)
		return info->irq ?: -EINVAL;

	info->mbox_client.dev = dev;
	info->mbox_client.knows_txdone = true;
	info->mbox_chan = mbox_request_channel(&info->mbox_client, 0);
	if (IS_ERR(info->mbox_chan))
		return PTR_ERR(info->mbox_chan);
	ret = devm_add_action_or_reset(ipclite->dev, ipclite_free_mbox, info->mbox_chan);
	if (ret)
		return ret;

	snprintf(info->irqname, sizeof(info->irqname), "ipclite-signal-%s", labels[index]);
	info->signal_id = index;
	info->channel = channel;
	return devm_request_irq(ipclite->dev, info->irq, ipclite_intr,
				IRQF_NO_SUSPEND | IRQF_SHARED, info->irqname, info);
}

static int ipclite_channel_init(struct device *parent, struct device_node *node)
{
	struct ipcmem_partition_header *partition;
	const struct ipcmem_partition_header *layout;
	struct ipclite_channel *channel;
	struct ipclite_fifo *rx, *tx;
	struct device *dev;
	u32 remote, p, *descs;
	int ret;

	ret = of_property_read_u32(node, "qcom,remote-pid", &remote);
	if (ret || remote >= IPCMEM_NUM_HOSTS)
		return -EINVAL;
	channel = &ipclite->channel[remote];
	if (channel->rx_fifo)
		return -EEXIST;

	dev = ipclite_add_child(parent, node);
	if (IS_ERR(dev))
		return PTR_ERR(dev);

	rx = devm_kzalloc(parent, sizeof(*rx), GFP_KERNEL);
	tx = devm_kzalloc(parent, sizeof(*tx), GFP_KERNEL);
	if (!rx || !tx)
		return -ENOMEM;

	/* APSS owns the first partition for each enabled host in ascending host order. */
	p = hweight32(enabled_hosts & (BIT(remote) - 1));
	if (p >= partitions)
		return -EINVAL;
	partition = &ipclite->ipcmem.partition[p]->hdr;
	layout = remote == LOCAL_HOST ? &loopback_partition_hdr : &default_partition_hdr;
	descs = ADD_OFFSET(partition, layout->desc_offset);
	tx->fifo = ADD_OFFSET(partition, layout->fifo0_offset);
	tx->length = layout->fifo0_size;
	tx->tail = &descs[0];
	tx->head = &descs[1];
	rx->fifo = ADD_OFFSET(partition, layout->fifo1_offset);
	rx->length = layout->fifo1_size;
	rx->tail = remote == LOCAL_HOST ? tx->tail : &descs[2];
	rx->head = remote == LOCAL_HOST ? tx->head : &descs[3];

	rx->avail = ipcmem_rx_avail;
	rx->peak = ipcmem_rx_peak;
	rx->advance = ipcmem_rx_advance;
	tx->avail = ipcmem_tx_avail;
	tx->write = ipcmem_tx_write;

	channel->remote_pid = remote;
	channel->tx_fifo = tx;
	channel->rx_fifo = rx;
	channel->gstatus_ptr = &partition->status;
	spin_lock_init(&channel->tx_lock);
	spin_lock_init(&channel->rx_lock);

	for_each_available_child_of_node_scoped(node, child) {
		ret = ipclite_channel_irq_init(dev, child, channel);
		if (ret)
			return ret;
	}
	if (!channel->irq_info[IPCLITE_MSG_SIGNAL].mbox_chan ||
	    (remote == IPCMEM_APPS && !channel->irq_info[IPCLITE_MEM_INIT_SIGNAL].mbox_chan))
		return -EINVAL;

	WRITE_ONCE(channel->status, remote == IPCMEM_APPS ? ACTIVE : IN_PROGRESS);
	return 0;
}

static ssize_t ipclite_dbg_lvl_write(struct kobject *kobj,
				struct kobj_attribute *attr, const char *buf, size_t count)
{
	int ret = 0, host = 0;

	/* Parse the string from Sysfs Interface */
	ret = kstrtou32(buf, 0, &ipclite_debug_level);
	if (ret < 0) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Error parsing the sysfs value");
		return ret;
	}

	/* Check if debug structure is initialized */
	if (!ipclite_dbg_info) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Debug structures not initialized\n");
		return -ENOMEM;
	}

	/* Update the Global Debug variable for FW cores */
	ipclite_dbg_info->debug_level = ipclite_debug_level;

	/* Memory Barrier to make sure all writes are completed */
	wmb();

	/* Signal other cores for updating the debug information */
	for (host = 1; host < IPCMEM_NUM_HOSTS; host++) {
		if (!is_host_enabled(host))
			continue;
		ret = ipclite_notify_core(host, IPCLITE_DEBUG_SIGNAL);
		if (ret < 0)
			IPCLITE_OS_LOG(IPCLITE_ERR, "Failed to send the debug info %d\n", host);
		else
			IPCLITE_OS_LOG(IPCLITE_DBG, "Debug info sent to host %d\n", host);
	}

	return count;
}

static ssize_t ipclite_dbg_ctrl_write(struct kobject *kobj,
				struct kobj_attribute *attr, const char *buf, size_t count)
{
	int ret = 0, host = 0;

	/* Parse the string from Sysfs Interface */
	ret = kstrtou32(buf, 0, &ipclite_debug_control);
	if (ret < 0) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Error parsing the sysfs value");
		return ret;
	}

	/* Check if debug structures are initialized */
	if (!ipclite_dbg_info || !ipclite_dbg_struct || !ipclite_dbg_inmem) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Debug structures not initialized\n");
		return -ENOMEM;
	}

	/* Update the Global Debug variable for FW cores */
	ipclite_dbg_info->debug_control = ipclite_debug_control;

	/* Memory Barrier to make sure all writes are completed */
	wmb();

	/* Signal other cores for updating the debug information */
	for (host = 1; host < IPCMEM_NUM_HOSTS; host++) {
		if (!is_host_enabled(host))
			continue;
		ret = ipclite_notify_core(host, IPCLITE_DEBUG_SIGNAL);
		if (ret < 0)
			IPCLITE_OS_LOG(IPCLITE_ERR, "Failed to send the debug info %d\n", host);
		else
			IPCLITE_OS_LOG(IPCLITE_DBG, "Debug info sent to host %d\n", host);
	}

	return count;
}

static ssize_t ipclite_dbg_dump_write(struct kobject *kobj,
				struct kobj_attribute *attr, const char *buf, size_t count)
{
	int ret = 0;

	/* Parse the string from Sysfs Interface */
	ret = kstrtou32(buf, 0, &ipclite_debug_dump);
	if (ret < 0) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Error parsing the sysfs value");
		return ret;
	}

	/* Check if debug structures are initialized */
	if (!ipclite_dbg_info || !ipclite_dbg_struct || !ipclite_dbg_inmem) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Debug structures not initialized\n");
		return -ENOMEM;
	}

	/* Dump the debug information */
	if (ipclite_debug_dump & IPCLITE_DUMP_DBG_STRUCT)
		ipclite_dump_debug_struct();

	if (ipclite_debug_dump & IPCLITE_DUMP_INMEM_LOG)
		ipclite_dump_inmem_logs();

	return count;
}

static struct kobj_attribute sysfs_dbg_lvl = __ATTR(ipclite_debug_level, 0660,
					NULL, ipclite_dbg_lvl_write);
static struct kobj_attribute sysfs_dbg_ctrl = __ATTR(ipclite_debug_control, 0660,
					NULL, ipclite_dbg_ctrl_write);
static struct kobj_attribute sysfs_dbg_dump = __ATTR(ipclite_debug_dump, 0660,
					NULL, ipclite_dbg_dump_write);

static struct attribute *ipclite_attrs[] = {
	&sysfs_dbg_lvl.attr,
	&sysfs_dbg_ctrl.attr,
	&sysfs_dbg_dump.attr,
	NULL,
};

static const struct attribute_group ipclite_group = {
	.attrs = ipclite_attrs,
};

static void ipclite_debug_remove(void *data)
{
	struct kobject *kobj = data;

	sysfs_remove_group(kobj, &ipclite_group);
	kobject_put(kobj);
}

static int ipclite_debug_sysfs_setup(void)
{
	struct kobject *kobj;
	int ret;

	kobj = kobject_create_and_add("ipclite", kernel_kobj);
	if (!kobj)
		return -ENOMEM;
	ret = sysfs_create_group(kobj, &ipclite_group);
	if (ret) {
		kobject_put(kobj);
		return ret;
	}
	return devm_add_action_or_reset(ipclite->dev, ipclite_debug_remove, kobj);
}

static void ipclite_debug_mem_setup(void)
{
	u8 *base = (u8 *)ipclite->ipcmem.mem.virt_base;
	size_t offset = IPCLITE_DEBUG_INFO_SIZE + sizeof(*ipclite_dbg_struct) * IPCMEM_NUM_HOSTS;

	BUILD_BUG_ON(IPCLITE_DEBUG_INFO_SIZE + sizeof(*ipclite_dbg_struct) * IPCMEM_NUM_HOSTS +
		     sizeof(*ipclite_dbg_inmem) > DEBUG_PARTITION_SIZE);
	base += ipclite->ipcmem.mem.size - DEBUG_PARTITION_SIZE;
	ipclite_dbg_info = (struct ipclite_debug_info *)base;
	ipclite_dbg_struct = (struct ipclite_debug_struct *)(base + IPCLITE_DEBUG_INFO_SIZE);
	ipclite_dbg_inmem = (struct ipclite_debug_inmem_buf *)(base + offset);
	ipclite_dbg_info->debug_level = ipclite_debug_level;
	ipclite_dbg_info->debug_control = ipclite_debug_control;
}

/* IPCLite Debug related functions end */

/* IPCLite Features setup related functions start */
static int ipclite_feature_setup(struct device_node *pn)
{
	int ret = 0;
	uint32_t feature_mask_l = 0, feature_mask_h = 0;

	/* Parse the feature related DT entries and store the values locally */
	ret = of_property_read_u32(pn, "feature_mask_low", &feature_mask_l);
	if (ret != 0) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "failed to parse feature_mask_low\n");
		return ret;
	}

	ret = of_property_read_u32(pn, "feature_mask_high", &feature_mask_h);
	if (ret != 0) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "failed to parse feature_mask_high\n");
		return ret;
	}

	/* Combine feature_mask_low and feature_mask_high into 64-bit feature_mask */
	feature_mask = (uint64_t) feature_mask_h << 32 | feature_mask_l;

	/* Update the feature mask to TOC for FW */
	ipclite->ipcmem.toc->hdr.feature_mask = feature_mask;

	/* Set up Global Atomics Feature*/
	if (!(IS_FEATURE_CONFIG(IPCLITE_GLOBAL_ATOMIC)))
		IPCLITE_OS_LOG(IPCLITE_INFO, "IPCLite Global Atomic Support Disabled\n");

	/* Set up Test Suite Feature*/
	if (!(IS_FEATURE_CONFIG(IPCLITE_TEST_SUITE)))
		IPCLITE_OS_LOG(IPCLITE_INFO, "IPCLite Test Suite Disabled\n");

	return ret;
}
/* IPCLite Features setup related functions end */

/* API Definition Start - Minor Version 0*/
static void ipclite_clear_state(void *data)
{
	ipclite_dbg_info = NULL;
	ipclite_dbg_struct = NULL;
	ipclite_dbg_inmem = NULL;
	ipclite_debug_control = IPCLITE_DMESG_LOG;
	ipclite_debug_level = IPCLITE_ERR | IPCLITE_WARN | IPCLITE_INFO;
	ipclite_debug_dump = 0;
	enabled_hosts = 0;
	partitions = 0;
	feature_mask = 0;
	mutex_destroy(&ssr_mutex);
	ipclite = NULL;
}

static void ipclite_unpublish(void *data)
{
	struct ipcmem_toc *toc = data;

	WRITE_ONCE(toc->hdr.init_done, 0);
	wmb();
}

static int ipclite_init_v0(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct device_node *pn = dev->of_node;
	struct ipcmem_toc *toc;
	int ret, id;

	id = of_hwspin_lock_get_id(pn, 0);
	if (id < 0)
		return id;

	ipclite = devm_kzalloc(dev, sizeof(*ipclite), GFP_KERNEL);
	if (!ipclite)
		return -ENOMEM;
	ipclite->dev = dev;
	mutex_init(&ssr_mutex);
	ret = devm_add_action_or_reset(dev, ipclite_clear_state, NULL);
	if (ret)
		return ret;

	ipclite->hwlock = devm_hwspin_lock_request_specific(dev, id);
	if (!ipclite->hwlock)
		return -ENXIO;

	ret = map_ipcmem(ipclite, "memory-region");
	if (ret)
		return ret;
	ret = ipcmem_init(&ipclite->ipcmem, pn);
	if (ret)
		return ret;
	ret = ipclite_feature_setup(pn);
	if (ret)
		return ret;
	ipclite_debug_mem_setup();

	for_each_available_child_of_node_scoped(pn, cn) {
		ret = ipclite_channel_init(dev, cn);
		if (ret)
			return dev_err_probe(dev, ret, "failed to initialize %pOFn\n", cn);
	}

	toc = ipclite->ipcmem.toc;
	ret = devm_add_action_or_reset(dev, ipclite_unpublish, toc);
	if (ret)
		return ret;
	toc->hdr.major_version = major_ver;
	toc->hdr.minor_version = minor_ver;
	insert_magic_number();
	ret = ipclite_notify_core(IPCMEM_APPS, IPCLITE_MEM_INIT_SIGNAL);
	if (ret)
		return ret;

	ret = ipclite_debug_sysfs_setup();
	if (ret)
		dev_warn(dev, "debug controls unavailable: %d\n", ret);
	return 0;
}

static int ipclite_update_client(struct ipclite_client __rcu **slot,
				 IPCLite_Client cb, void *priv)
{
	struct ipclite_client *old, *client = NULL;

	if (cb) {
		client = kzalloc(sizeof(*client), GFP_KERNEL);
		if (!client)
			return -ENOMEM;
		client->callback = cb;
		client->priv_data = priv;
	}

	mutex_lock(&synx_client_lock);
	old = rcu_replace_pointer(*slot, client, lockdep_is_held(&synx_client_lock));
	if (old) {
		synchronize_rcu();
		kfree(old);
	}
	mutex_unlock(&synx_client_lock);
	return 0;
}

static int ipclite_register_client_v0(IPCLite_Client cb_func_ptr, void *priv)
{
	return ipclite_update_client(&synx_client, cb_func_ptr, priv);
}

static int ipclite_register_test_client_v0(IPCLite_Client cb_func_ptr, void *priv)
{
	return ipclite_update_client(&test_client, cb_func_ptr, priv);
}

static int ipclite_msg_send_v0(int32_t proc_id, uint64_t data)
{
	int ret = 0;

	/* Check for valid core id */
	if (proc_id < 0 || proc_id >= IPCMEM_NUM_HOSTS) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Invalid proc_id : %d\n", proc_id);
		return -EINVAL;
	}

	/* Send the data to the core */
	ret = ipclite_send(&ipclite->channel[proc_id], IPCLITE_MSG_SIGNAL, &data);
	if (ret < 0) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Message send failed to core : %d signal:%d ret:%d\n",
								proc_id, IPCLITE_MSG_SIGNAL, ret);
		return ret;
	}

	IPCLITE_OS_LOG(IPCLITE_DBG, "Message send complete to core : %d signal : %d ret : %d\n",
								proc_id, IPCLITE_MSG_SIGNAL, ret);
	return ret;
}

static int ipclite_test_msg_send_v0(int32_t proc_id, uint64_t data)
{
	int ret = 0;

	/* Check for valid core id */
	if (proc_id < 0 || proc_id >= IPCMEM_NUM_HOSTS) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Invalid proc_id : %d\n", proc_id);
		return -EINVAL;
	}

	/* Send the data to the core */
	ret = ipclite_send(&ipclite->channel[proc_id], IPCLITE_TEST_SIGNAL, &data);
	if (ret < 0) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Message send failed to core : %d signal:%d ret:%d\n",
								proc_id, IPCLITE_TEST_SIGNAL, ret);
		return ret;
	}

	IPCLITE_OS_LOG(IPCLITE_DBG, "Test Msg send complete to core : %d signal : %d ret : %d\n",
								proc_id, IPCLITE_TEST_SIGNAL, ret);
	return ret;
}

static int32_t get_global_partition_info_v0(struct global_region_info *global_ipcmem)
{
	struct ipcmem_global_partition *global_partition;

	if (!ipclite) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "IPCLite not initialized\n");
		return -ENOMEM;
	}

	if (!global_ipcmem)
		return -EINVAL;

	global_partition = ipclite->ipcmem.global_partition;
	if (!global_partition ||
	    ipclite->ipcmem.mem.size < IPCMEM_TOC_SIZE + GLOBAL_PARTITION_SIZE ||
	    READ_ONCE(global_partition->hdr.partition_type) != GLOBAL_PARTITION_TYPE ||
	    READ_ONCE(global_partition->hdr.region_offset) != GLOBAL_REGION_OFFSET ||
	    READ_ONCE(global_partition->hdr.region_size) != GLOBAL_REGION_SIZE)
		return -EINVAL;

	global_ipcmem->virt_base = (u8 *)global_partition + GLOBAL_REGION_OFFSET;
	global_ipcmem->size = GLOBAL_REGION_SIZE;
	return 0;
}

static void ipclite_recover_v0(enum ipcmem_host_type core_id)
{
	int ret = 0, host = 0, host0 = 0, host1 = 0;
	uint32_t p = 0;
	struct ipclite_channel *channel;
	unsigned long flags;

	if (!ipclite || core_id <= IPCMEM_APPS || core_id >= IPCMEM_NUM_HOSTS ||
	    !is_host_enabled(core_id))
		return;
	channel = &ipclite->channel[core_id];
	if (!channel->tx_fifo || !channel->rx_fifo || !channel->gstatus_ptr)
		return;

	IPCLITE_OS_LOG(IPCLITE_DBG, "IPCLite Recover - Crashed Core : %d\n", core_id);

	/* verify and reset the hw mutex lock */
	if (core_id == ipclite->ipcmem.toc_data.host_info->hwlock_owner) {
		ipclite->ipcmem.toc_data.host_info->hwlock_owner = IPCMEM_INVALID_HOST;
		hwspin_unlock_raw(ipclite->hwlock);
		IPCLITE_OS_LOG(IPCLITE_DBG, "HW Lock Reset\n");
	}

	mutex_lock(&ssr_mutex);
	spin_lock_irqsave(&channel->tx_lock, flags);
	channel->status = INACTIVE;
	spin_unlock_irqrestore(&channel->tx_lock, flags);

	/* Set the Global Channel Status to 0 to avoid Race condition */
	for (p = 0; p < partitions; p++) {
		host0 = ipclite->ipcmem.toc_data.partition_entry[p].host0;
		host1 = ipclite->ipcmem.toc_data.partition_entry[p].host1;
		if (host0 != core_id && host1 != core_id)
			continue;

		ipclite_global_atomic_store_i32((ipclite_atomic_int32_t *)
			(&(ipclite->ipcmem.partition[p]->hdr.status)), 0);

		IPCLITE_OS_LOG(IPCLITE_DBG, "Global Channel Status : [%d][%d] : %d\n",
					host0, host1, ipclite->ipcmem.partition[p]->hdr.status);
	}

	/* Stop sends until the peer advertises ACTIVE again and serialize with RX. */
	spin_lock_irqsave(&channel->rx_lock, flags);
	WRITE_ONCE(*channel->tx_fifo->head, 0);
	WRITE_ONCE(*channel->rx_fifo->tail, 0);
	wmb();
	spin_unlock_irqrestore(&channel->rx_lock, flags);
	ipclite_global_atomic_inc((ipclite_atomic_int32_t *)channel->gstatus_ptr);
	spin_lock_irqsave(&channel->tx_lock, flags);
	channel->status = IN_PROGRESS;
	spin_unlock_irqrestore(&channel->tx_lock, flags);

	/* Update other cores about SSR */
	for (host = 1; host < IPCMEM_NUM_HOSTS; host++) {
		if (!is_host_enabled(host) || host == core_id)
			continue;
		ret = ipclite_notify_core(host, IPCLITE_SSR_SIGNAL);
		if (ret < 0)
			IPCLITE_OS_LOG(IPCLITE_ERR, "Failed to send SSR update to core %d\n", host);
		else
			IPCLITE_OS_LOG(IPCLITE_DBG, "SSR update sent to core %d\n", host);
	}

	mutex_unlock(&ssr_mutex);

	/* Dump the debug information */
	if (ipclite_debug_dump & IPCLITE_DUMP_SSR) {
		ipclite_dump_debug_struct();
		ipclite_dump_inmem_logs();
	}
}
/* API Definition End - Minor Version 0*/

/* Versioned Functions Start */
static int ipclite_init(struct platform_device *pdev)
{
	if (api_list_t.init == NULL) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Unassigned function : %s", __func__);
		return -EINVAL;
	}

	return api_list_t.init(pdev);
}

int ipclite_register_client(IPCLite_Client cb_func_ptr, void *priv)
{
	if (!smp_load_acquire(&ipclite_online))
		return -ENODEV;
	if (api_list_t.register_client == NULL) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Unassigned function : %s", __func__);
		return -EINVAL;
	}

	return api_list_t.register_client(cb_func_ptr, priv);
}
EXPORT_SYMBOL(ipclite_register_client);

int ipclite_register_test_client(IPCLite_Client cb_func_ptr, void *priv)
{
	if (!smp_load_acquire(&ipclite_online))
		return -ENODEV;
	if (api_list_t.register_test_client == NULL) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Unassigned function : %s", __func__);
		return -EINVAL;
	}

	return api_list_t.register_test_client(cb_func_ptr, priv);
}
EXPORT_SYMBOL(ipclite_register_test_client);

int ipclite_msg_send(int32_t proc_id, uint64_t data)
{
	if (!smp_load_acquire(&ipclite_online))
		return -ENODEV;
	if (api_list_t.msg_send == NULL) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Unassigned function : %s", __func__);
		return -EINVAL;
	}

	return api_list_t.msg_send(proc_id, data);
}
EXPORT_SYMBOL(ipclite_msg_send);

int ipclite_test_msg_send(int32_t proc_id, uint64_t data)
{
	if (!smp_load_acquire(&ipclite_online))
		return -ENODEV;
	if (api_list_t.test_msg_send == NULL) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Unassigned function : %s", __func__);
		return -EINVAL;
	}

	return api_list_t.test_msg_send(proc_id, data);
}
EXPORT_SYMBOL(ipclite_test_msg_send);

void ipclite_recover(enum ipcmem_host_type core_id)
{
	if (!smp_load_acquire(&ipclite_online))
		return;
	if (api_list_t.recover == NULL) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Unassigned function : %s", __func__);
		return;
	}

	api_list_t.recover(core_id);
}
EXPORT_SYMBOL(ipclite_recover);

int32_t get_global_partition_info(struct global_region_info *global_ipcmem)
{
	if (!smp_load_acquire(&ipclite_online))
		return -ENODEV;
	if (api_list_t.partition_info == NULL) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "Unassigned function : %s", __func__);
		return -EINVAL;
	}

	return api_list_t.partition_info(global_ipcmem);
}
EXPORT_SYMBOL(get_global_partition_info);
/* Versioned Functions End */

/* List of APIs  based on the version */
struct ipclite_api_list api_list_version[] = {
	/* Minor Version 0 */
	{
		.init = ipclite_init_v0,
		.register_client = ipclite_register_client_v0,
		.register_test_client = ipclite_register_test_client_v0,
		.msg_send = ipclite_msg_send_v0,
		.test_msg_send = ipclite_test_msg_send_v0,
		.partition_info = get_global_partition_info_v0,
		.recover = ipclite_recover_v0,
	},
};

/* IPCLite Version setup related functions start */
static int ipclite_update_version_api(struct ipclite_api_list *res_str,
						struct ipclite_api_list *ver_str)
{
	if (res_str == NULL || ver_str == NULL)
		return -EINVAL;

	/* Register APIs based on the version */
	res_str->init = (ver_str->init != NULL) ?
		ver_str->init : res_str->init;

	res_str->register_client = (ver_str->register_client != NULL) ?
		ver_str->register_client : res_str->register_client;
	res_str->register_test_client = (ver_str->register_test_client != NULL) ?
		ver_str->register_test_client : res_str->register_test_client;

	res_str->msg_send = (ver_str->msg_send != NULL) ?
		ver_str->msg_send : res_str->msg_send;
	res_str->test_msg_send = (ver_str->test_msg_send != NULL) ?
		ver_str->test_msg_send : res_str->test_msg_send;

	res_str->partition_info = (ver_str->partition_info != NULL) ?
		ver_str->partition_info : res_str->partition_info;
	res_str->recover = (ver_str->recover != NULL) ?
		ver_str->recover : res_str->recover;

	return 0;
}

static int ipclite_register_api(void)
{
	int ret = 0, ver_itr = 0;

	/* Register APIs based on the version */
	for (ver_itr = 0; ver_itr <= minor_ver; ver_itr++) {
		ret = ipclite_update_version_api(&api_list_t, &api_list_version[ver_itr]);
		if (ret != 0)
			return ret;
	}

	return ret;
}

static int ipclite_version_setup(struct device_node *pn)
{
	int ret = 0;

	/* Parse the version related DT entries and store the values locally */
	ret = of_property_read_u32(pn, "major_version", &major_ver);
	if (ret != 0) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "failed to parse major_vesion\n");
		return ret;
	}

	ret = of_property_read_u32(pn, "minor_version", &minor_ver);
	if (ret != 0) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "failed to parse minor_vesion\n");
		return ret;
	}

	if (major_ver != MAJOR_VERSION || minor_ver > MINOR_VERSION ||
	    minor_ver >= ARRAY_SIZE(api_list_version))
		return -EINVAL;

	return ret;
}
/* IPCLite Version setup related functions end */

/* Start of IPCLite Init*/
static int ipclite_probe(struct platform_device *pdev)
{
	int ret = 0;

	if (ipclite)
		return -EBUSY;

	/* Version Setup */
	ret = ipclite_version_setup(pdev->dev.of_node);
	if (ret != 0) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "IPCLite Version Setup Failed\n");
		goto error;
	}

	/* Register API Setup */
	ret = ipclite_register_api();
	if (ret != 0) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "IPCLite API Registration Failed\n");
		goto error;
	}

	/* IPCLite Init */
	ret = ipclite_init(pdev);
	if (ret != 0) {
		IPCLITE_OS_LOG(IPCLITE_ERR, "IPCLite Init Failed\n");
		goto error;
	}

	smp_store_release(&ipclite_online, true);
	return 0;

error:
	IPCLITE_OS_LOG(IPCLITE_ERR, "IPCLite probe failed\n");
	return ret;
}

static void ipclite_remove(struct platform_device *pdev)
{
	smp_store_release(&ipclite_online, false);
	ipclite_register_client_v0(NULL, NULL);
	ipclite_register_test_client_v0(NULL, NULL);
}

static const struct of_device_id ipclite_of_match[] = {
	{ .compatible = "qcom,ipclite"},
	{}
};
MODULE_DEVICE_TABLE(of, ipclite_of_match);

static struct platform_driver ipclite_driver = {
	.probe = ipclite_probe,
	.remove = ipclite_remove,
	.driver = {
		/* Synx retains a pointer to shared RAM for the lifetime of the provider. */
		.suppress_bind_attrs = true,
		.name = "ipclite",
		.of_match_table = ipclite_of_match,
	},
};

module_platform_driver(ipclite_driver);

MODULE_DESCRIPTION("IPCLite Driver");
MODULE_LICENSE("GPL v2");
MODULE_SOFTDEP("pre: qcom_hwspinlock");
