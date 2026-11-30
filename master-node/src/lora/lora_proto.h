/* SPDX-License-Identifier: Apache-2.0
 *
 * "BS" wire protocol 1 (basement-surveillance), sender side.
 * Must stay byte-compatible with border-router/src/border_router/protocol.py.
 *
 * Frame = 22-byte big-endian header + body, at most 255 bytes (LoRa limit):
 *
 *   off len field
 *    0   2  magic 'B' 'S'
 *    2   1  version (1)
 *    3   1  kind  1 ENTRY 2 IMAGE 3 TELEMETRY 4 ACK 5 NACK 6 END 7 DEMO
 *    4   2  device_id
 *    6   4  message_id
 *   10   2  part_index   (0 for control frames)
 *   12   2  part_count
 *   14   4  total_size
 *   18   4  crc32 of the full body (zlib.crc32 / CRC-32 ISO-HDLC)
 *
 * DATA body: 1..233 bytes.  END/ACK body: 1 byte (original DATA kind).
 * NACK body: original DATA kind + 1..32 ascending uint16 missing indices.
 *
 * Portable C: no Zephyr dependency except crc32_ieee() when built inside Zephyr.
 */
#ifndef LORA_PROTO_H_
#define LORA_PROTO_H_

#include <stddef.h>
#include <stdint.h>

#define LORA_PROTO_VERSION    1
#define LORA_HDR_LEN          22
#define LORA_MAX_FRAME        255
#define LORA_MAX_BODY         (LORA_MAX_FRAME - LORA_HDR_LEN) /* 233 */
#define LORA_MAX_NACK_INDICES 32
#define LORA_MAX_PARTS        10000

enum lora_kind {
	LORA_KIND_ENTRY = 1,
	LORA_KIND_IMAGE = 2,
	LORA_KIND_TELEMETRY = 3,
	LORA_KIND_ACK = 4,
	LORA_KIND_NACK = 5,
	LORA_KIND_END = 6,
	/* Not part of the original table: raw UTF-8 text for radio tests. The router
	 * only logs it and never forwards it to the backend. */
	LORA_KIND_DEMO = 7,
};

struct lora_hdr {
	uint8_t kind;
	uint16_t device_id;
	uint32_t message_id;
	uint16_t part_index;
	uint16_t part_count;
	uint32_t total_size;
	uint32_t crc32;
};

/* Writes LORA_HDR_LEN bytes. */
void lora_hdr_pack(uint8_t *out, const struct lora_hdr *h);

/* 0 on success; -EBADMSG if too short / bad magic / bad version. */
int lora_hdr_unpack(const uint8_t *in, size_t len, struct lora_hdr *h);

uint32_t lora_crc32(const uint8_t *data, size_t len);

/* LoRa physical parameters, only used to estimate airtime (timeouts, duty cycle). */
struct lora_phy {
	uint8_t sf;        /* 7..12 */
	uint16_t bw_khz;   /* 125, 250, 500 */
	uint8_t cr;        /* 1..4 = coding rate 4/5..4/8 */
	uint16_t preamble; /* symbols */
};

/* Time on air of one frame (explicit header, payload CRC on), microseconds.
 * Same integer arithmetic as airtime.py so both sides agree to the microsecond. */
uint32_t lora_airtime_us(const struct lora_phy *phy, size_t frame_len);

static inline uint32_t lora_airtime_ms(const struct lora_phy *phy, size_t frame_len)
{
	return (lora_airtime_us(phy, frame_len) + 999u) / 1000u;
}

#endif /* LORA_PROTO_H_ */
