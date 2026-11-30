/* SPDX-License-Identifier: Apache-2.0 */
#include <errno.h>
#include <string.h>

#include "lora_link.h"
#include "lora_log.h"

LORA_LOG_REGISTER(lora_link);

enum fb_result { FB_ACK, FB_NACK, FB_NONE, FB_ERR };

static inline bool bit_get(const uint8_t *m, unsigned int i)
{
	return (m[i >> 3] >> (i & 7)) & 1u;
}

static inline void bit_set(uint8_t *m, unsigned int i)
{
	m[i >> 3] |= (uint8_t)(1u << (i & 7));
}

uint32_t lora_link_feedback_wait_ms(const struct lora_link_cfg *cfg)
{
	/* Worst case NACK: header + kind byte + 32 * uint16 */
	const size_t max_fb = LORA_HDR_LEN + 1 + 2 * LORA_MAX_NACK_INDICES;

	return cfg->rx_quiet_ms + lora_airtime_ms(&cfg->phy, max_fb) + cfg->margin_ms;
}

static int send_frame(struct lora_link *lk, size_t len)
{
	int err = lk->radio.tx(lk->radio.ctx, lk->frame, len);

	lk->stats.airtime_ms += lora_airtime_ms(&lk->cfg.phy, len);
	return err;
}

/* Wait for ACK/NACK that matches this message. Non-matching frames (other
 * devices, stale feedback of an older message) are ignored until the deadline. */
static enum fb_result wait_feedback(struct lora_link *lk, const struct lora_hdr *want, uint8_t kind,
				    uint32_t wait_ms, uint16_t *missing, uint8_t *n_missing)
{
	uint8_t buf[LORA_MAX_FRAME];
	const uint32_t t0 = lk->radio.now_ms(lk->radio.ctx);

	for (;;) {
		const uint32_t elapsed = lk->radio.now_ms(lk->radio.ctx) - t0;

		if (elapsed >= wait_ms) {
			return FB_NONE;
		}

		int16_t rssi = 0;
		int n = lk->radio.rx(lk->radio.ctx, buf, sizeof(buf), wait_ms - elapsed, &rssi);

		if (n == -EAGAIN) {
			return FB_NONE;
		}
		if (n < 0) {
			LL_ERR("radio rx error %d", n);
			return FB_ERR;
		}

		struct lora_hdr h;

		if (lora_hdr_unpack(buf, (size_t)n, &h) != 0) {
			LL_DBG("ignored %d-byte frame (not BS protocol)", n);
			continue;
		}
		if (h.device_id != want->device_id || h.message_id != want->message_id ||
		    h.part_count != want->part_count || h.total_size != want->total_size ||
		    h.crc32 != want->crc32 || n < LORA_HDR_LEN + 1 || buf[LORA_HDR_LEN] != kind) {
			LL_DBG("ignored feedback for another message (kind %u, dev %u, msg 0x%08x)",
			       h.kind, h.device_id, (unsigned int)h.message_id);
			continue;
		}

		if (h.kind == LORA_KIND_ACK && n == LORA_HDR_LEN + 1) {
			LL_INF("ACK  (rssi %d dBm)", rssi);
			return FB_ACK;
		}

		if (h.kind == LORA_KIND_NACK) {
			const size_t cnt_bytes = (size_t)n - LORA_HDR_LEN - 1;
			const size_t cnt = cnt_bytes / 2;
			int32_t prev = -1;
			bool ok = (cnt_bytes % 2 == 0) && cnt >= 1 && cnt <= LORA_MAX_NACK_INDICES;

			for (size_t i = 0; ok && i < cnt; i++) {
				const uint8_t *p = &buf[LORA_HDR_LEN + 1 + 2 * i];
				const uint16_t idx = (uint16_t)((p[0] << 8) | p[1]);

				if ((int32_t)idx <= prev || idx >= want->part_count) {
					ok = false;
				}
				prev = idx;
				missing[i] = idx;
			}
			if (ok) {
				*n_missing = (uint8_t)cnt;
				LL_WRN("NACK (rssi %d dBm): %u fragment(s) missing, first #%u", rssi,
				       (unsigned int)cnt, missing[0]);
				return FB_NACK;
			}
			LL_WRN("ignored malformed NACK");
		}
	}
}

int lora_link_send(struct lora_link *lk, uint8_t kind, uint32_t message_id,
		   const uint8_t *body, size_t len)
{
	const struct lora_link_cfg *cfg = &lk->cfg;

	memset(&lk->stats, 0, sizeof(lk->stats));

	if (body == NULL || len == 0 || cfg->frag_size == 0 || cfg->frag_size > LORA_MAX_BODY ||
	    kind == LORA_KIND_ACK || kind == LORA_KIND_NACK || kind == LORA_KIND_END) {
		return -EINVAL;
	}

	const size_t parts = (len + cfg->frag_size - 1) / cfg->frag_size;

	if (parts > LORA_LINK_MAX_FRAGMENTS || parts > LORA_MAX_PARTS || len > UINT32_MAX) {
		LL_ERR("message of %u bytes needs %u fragments: too many", (unsigned int)len,
		       (unsigned int)parts);
		return -EINVAL;
	}

	struct lora_hdr hdr = {
		.kind = kind,
		.device_id = cfg->device_id,
		.message_id = message_id,
		.part_count = (uint16_t)parts,
		.total_size = (uint32_t)len,
		.crc32 = lora_crc32(body, len),
	};

	memset(lk->pending, 0, sizeof(lk->pending));
	for (size_t i = 0; i < parts; i++) {
		bit_set(lk->pending, (unsigned int)i);
	}

	const uint32_t wait_ms = lora_link_feedback_wait_ms(cfg);
	bool send_data = true;
	bool corrupt = cfg->fault_corrupt_first;
	uint8_t end_tries = 0;
	uint8_t rounds = 0;

	LL_INF("send msg 0x%08x: %u byte(s) in %u fragment(s), crc32 0x%08x",
	       (unsigned int)message_id, (unsigned int)len, (unsigned int)parts,
	       (unsigned int)hdr.crc32);

	for (;;) {
		int err;

		if (send_data) {
			for (size_t i = 0; i < parts; i++) {
				if (!bit_get(lk->pending, (unsigned int)i)) {
					continue;
				}
				const size_t off = i * cfg->frag_size;
				size_t chunk = len - off;

				if (chunk > cfg->frag_size) {
					chunk = cfg->frag_size;
				}

				hdr.kind = kind;
				hdr.part_index = (uint16_t)i;
				lora_hdr_pack(lk->frame, &hdr);
				memcpy(lk->frame + LORA_HDR_LEN, body + off, chunk);
				if (corrupt && i == 0) {
					lk->frame[LORA_HDR_LEN] ^= 0x01;
					corrupt = false;
					LL_WRN("TEST FAULT: fragment 0 corrupted on air");
				}
				LL_DBG("DATA %u/%u (%u B)", (unsigned int)i + 1u, (unsigned int)parts,
				       (unsigned int)chunk);
				err = send_frame(lk, LORA_HDR_LEN + chunk);
				if (err) {
					LL_ERR("tx DATA failed: %d", err);
					return -EIO;
				}
				lk->stats.data_tx++;
			}
		}

		hdr.kind = LORA_KIND_END;
		hdr.part_index = 0;
		lora_hdr_pack(lk->frame, &hdr);
		lk->frame[LORA_HDR_LEN] = kind;
		LL_DBG("END (try %u)", end_tries + 1u);
		err = send_frame(lk, LORA_HDR_LEN + 1);
		if (err) {
			LL_ERR("tx END failed: %d", err);
			return -EIO;
		}
		lk->stats.end_tx++;

		uint16_t missing[LORA_MAX_NACK_INDICES];
		uint8_t n_missing = 0;

		switch (wait_feedback(lk, &hdr, kind, wait_ms, missing, &n_missing)) {
		case FB_ACK:
			return 0;

		case FB_NACK:
			lk->stats.nacks++;
			if (++rounds > cfg->max_rounds) {
				LL_ERR("giving up after %u NACK rounds", rounds - 1u);
				return -EIO;
			}
			memset(lk->pending, 0, sizeof(lk->pending));
			for (uint8_t i = 0; i < n_missing; i++) {
				bit_set(lk->pending, missing[i]);
			}
			send_data = true;
			end_tries = 0;
			break;

		case FB_ERR:
			return -EIO;

		case FB_NONE:
		default:
			lk->stats.end_timeouts++;
			if (++end_tries >= cfg->max_end_tries) {
				LL_ERR("no feedback after %u END attempts", end_tries);
				return -ETIMEDOUT;
			}
			LL_WRN("no feedback within %u ms: repeating END only", (unsigned int)wait_ms);
			send_data = false; /* nothing was NACKed: DATA is not re-sent, only END */
			break;
		}
	}
}
