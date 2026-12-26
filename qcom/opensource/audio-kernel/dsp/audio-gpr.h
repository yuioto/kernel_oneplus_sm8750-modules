/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef __AUDIO_GPR_H__
#define __AUDIO_GPR_H__

#include <linux/completion.h>
#include <ipc/gpr-lite.h>

/* The caller serializes commands. RX and disconnect can interrupt the wait. */
struct audio_gpr_xfer {
	spinlock_t lock;
	struct completion done;
	u32 token;
	u32 opcode;
	u32 param;
	int result;
};

#define AUDIO_GPR_XFER_INIT(x) { \
	.lock = __SPIN_LOCK_UNLOCKED(x.lock), \
	.done = COMPLETION_INITIALIZER(x.done), \
}

static inline void audio_gpr_finish(struct audio_gpr_xfer *x, int result)
{
	x->opcode = 0;
	x->result = result;
	complete(&x->done);
}

static inline void audio_gpr_abort(struct audio_gpr_xfer *x)
{
	guard(spinlock_irqsave)(&x->lock);
	if (x->opcode)
		audio_gpr_finish(x, -ENETRESET);
}

static inline void audio_gpr_reply(struct audio_gpr_xfer *x, const struct gpr_hdr *hdr,
				   u32 opcode, u32 param, int result)
{
	guard(spinlock_irqsave)(&x->lock);
	if (x->opcode && x->token == hdr->token && x->opcode == opcode &&
	    (hdr->opcode == GPR_IBASIC_RSP_RESULT || x->param == param))
		audio_gpr_finish(x, result);
}

static inline int audio_gpr_send(struct audio_gpr_xfer *x, struct gpr_device *adev,
				 struct gpr_pkt *pkt, u32 param, unsigned long timeout)
{
	int ret;

	scoped_guard(spinlock_irqsave, &x->lock) {
		reinit_completion(&x->done);
		pkt->hdr.token = ++x->token;
		x->opcode = pkt->hdr.opcode;
		x->param = param;
		x->result = -ETIMEDOUT;
	}

	ret = gpr_send_pkt(adev, pkt);
	if (ret >= 0)
		wait_for_completion_timeout(&x->done, timeout);

	guard(spinlock_irqsave)(&x->lock);
	x->opcode = 0;
	return ret < 0 ? ret : x->result;
}

#endif
