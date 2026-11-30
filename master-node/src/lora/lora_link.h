/* SPDX-License-Identifier: Apache-2.0
 *
 * Sender side of the message delivery contract:
 *
 *   DATA #0..#n-1, then ONE END  ->  wait for feedback
 *     ACK            -> done
 *     NACK [missing] -> resend only those DATA, then END again
 *     nothing        -> resend END only (bounded), airtime-aware timeout
 *
 * The sender never transmits while it waits for feedback (half-duplex radio).
 * The radio is hidden behind lora_radio_ops so this file runs unchanged in Zephyr
 * and in the PC interop test.
 */
#ifndef LORA_LINK_H_
#define LORA_LINK_H_

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "lora_proto.h"

/* Bitmap size for pending fragments; 1024 * 200 B = 200 KB per message. */
#ifndef LORA_LINK_MAX_FRAGMENTS
#define LORA_LINK_MAX_FRAGMENTS 1024
#endif

struct lora_radio_ops {
	void *ctx;
	/* Blocking transmit of one frame. 0 on success, negative errno otherwise. */
	int (*tx)(void *ctx, const uint8_t *buf, size_t len);
	/* Receive one frame, waiting at most timeout_ms.
	 * Returns frame length (>0), -EAGAIN on timeout, other negative errno on error. */
	int (*rx)(void *ctx, uint8_t *buf, size_t max, uint32_t timeout_ms, int16_t *rssi);
	/* Monotonic milliseconds (wraps at 2^32, wrap-safe use only). */
	uint32_t (*now_ms)(void *ctx);
};

struct lora_link_cfg {
	uint16_t device_id;
	uint16_t frag_size;        /* DATA body bytes per fragment, 1..233 (reference: 200) */
	struct lora_phy phy;       /* for airtime estimates */
	uint32_t rx_quiet_ms;      /* router's RX quiet period before it answers (mirror router) */
	uint32_t margin_ms;        /* extra slack: router loop latency + its duty-cycle gate */
	uint8_t max_end_tries;     /* END attempts in a row without any answer */
	uint8_t max_rounds;        /* NACK rounds before giving up */
	bool fault_corrupt_first;  /* TEST ONLY: flip a bit in fragment 0, first transmission.
	                            * The header CRC stays that of the real body, so the router
	                            * must answer NACK and the retransmission must fix it. */
};

struct lora_link_stats {
	uint32_t data_tx;      /* DATA frames sent (incl. retransmissions) */
	uint32_t end_tx;       /* END frames sent */
	uint32_t nacks;        /* NACK feedback frames received */
	uint32_t end_timeouts; /* END attempts that got no (valid) answer */
	uint32_t airtime_ms;   /* estimated own airtime of this message */
};

struct lora_link {
	struct lora_link_cfg cfg;
	struct lora_radio_ops radio;
	struct lora_link_stats stats;
	uint8_t pending[LORA_LINK_MAX_FRAGMENTS / 8];
	uint8_t frame[LORA_MAX_FRAME];
};

/* Send one complete message. Returns:
 *   0           ACK received
 *   -EINVAL     bad arguments / message does not fit the protocol limits
 *   -EIO        radio error, or too many NACK rounds
 *   -ETIMEDOUT  no usable feedback after max_end_tries END attempts
 * lk->stats is filled in either way. */
int lora_link_send(struct lora_link *lk, uint8_t kind, uint32_t message_id,
		   const uint8_t *body, size_t len);

/* How long the sender listens after END for a worst-case feedback frame. */
uint32_t lora_link_feedback_wait_ms(const struct lora_link_cfg *cfg);

#endif /* LORA_LINK_H_ */
