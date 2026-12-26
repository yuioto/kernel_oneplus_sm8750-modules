/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef __QCOM_GLINK_FIFO_H__
#define __QCOM_GLINK_FIFO_H__

#include <linux/io.h>
#include <linux/kernel.h>
#include "qcom_glink_native.h"

static inline bool glink_fifo_valid(size_t length)
{
	return length > GLINK_TX_RESERVE && length <= U32_MAX &&
	       IS_ALIGNED(length, GLINK_ALIGNMENT);
}

static inline bool glink_fifo_indices(size_t length, u32 head, u32 tail)
{
	return head < length && tail < length && IS_ALIGNED(head | tail, GLINK_ALIGNMENT);
}

static inline size_t glink_fifo_used(size_t length, u32 head, u32 tail)
{
	return head < tail ? length - (tail - head) : head - tail;
}

static inline size_t glink_fifo_avail(size_t length, u32 head, u32 tail, bool tx)
{
	size_t used, space;

	if (!glink_fifo_indices(length, head, tail))
		return 0;
	used = glink_fifo_used(length, head, tail);
	if (!tx)
		return used;
	space = length - used;
	return space > GLINK_TX_RESERVE ? space - GLINK_TX_RESERVE : 0;
}

static inline void glink_fifo_peek(const void *fifo, size_t length, u32 tail, void *data,
				   size_t offset, size_t count)
{
	size_t first, pos;

	if (!count)
		return;
	if (!fifo || tail >= length || offset > length || count > length - offset) {
		memset(data, 0, count);
		return;
	}

	pos = (size_t)tail + offset;
	if (pos >= length)
		pos -= length;
	first = min(count, length - pos);
	rmb();
	memcpy_fromio(data, fifo + pos, first);
	if (first != count)
		memcpy_fromio(data + first, fifo, count - first);
}

static inline void glink_fifo_advance(__le32 *tail, size_t length, size_t count)
{
	size_t pos = le32_to_cpu(READ_ONCE(*tail));

	if (pos >= length || count > length || !IS_ALIGNED(count, GLINK_ALIGNMENT))
		return;
	pos += count;
	if (pos >= length)
		pos -= length;
	mb();
	WRITE_ONCE(*tail, cpu_to_le32(pos));
}

static inline size_t glink_fifo_append(void *fifo, size_t length, size_t pos,
				       const void *data, size_t count)
{
	size_t first = min(count, length - pos);

	if (first)
		memcpy(fifo + pos, data, first);
	if (first != count)
		memcpy(fifo, data + first, count - first);
	pos += count;
	return pos < length ? pos : pos - length;
}

static inline void glink_fifo_write(void *fifo, size_t length, __le32 *head, __le32 *tail,
				    const void *hdr, size_t hlen, const void *data, size_t dlen)
{
	u32 write = le32_to_cpu(READ_ONCE(*head));
	u32 read = le32_to_cpu(READ_ONCE(*tail));
	size_t space, pos;

	if (!glink_fifo_indices(length, write, read))
		return;
	space = length - glink_fifo_used(length, write, read);
	/* The read notification itself may consume one of the two reserved slots. */
	if (space < GLINK_ALIGNMENT || hlen > space - GLINK_ALIGNMENT ||
	    dlen > space - GLINK_ALIGNMENT - hlen)
		return;

	pos = glink_fifo_append(fifo, length, write, hdr, hlen);
	pos = glink_fifo_append(fifo, length, pos, data, dlen);
	pos = ALIGN(pos, GLINK_ALIGNMENT);
	if (pos == length)
		pos = 0;
	wmb();
	WRITE_ONCE(*head, cpu_to_le32(pos));
}

#endif
