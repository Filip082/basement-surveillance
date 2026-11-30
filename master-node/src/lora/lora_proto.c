/* SPDX-License-Identifier: Apache-2.0 */
#include <errno.h>

#include "lora_proto.h"

#ifdef __ZEPHYR__
#include <zephyr/sys/crc.h>
#endif

static void put16(uint8_t *p, uint16_t v)
{
	p[0] = (uint8_t)(v >> 8);
	p[1] = (uint8_t)v;
}

static void put32(uint8_t *p, uint32_t v)
{
	p[0] = (uint8_t)(v >> 24);
	p[1] = (uint8_t)(v >> 16);
	p[2] = (uint8_t)(v >> 8);
	p[3] = (uint8_t)v;
}

static uint16_t get16(const uint8_t *p)
{
	return (uint16_t)((p[0] << 8) | p[1]);
}

static uint32_t get32(const uint8_t *p)
{
	return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
}

void lora_hdr_pack(uint8_t *out, const struct lora_hdr *h)
{
	out[0] = 'B';
	out[1] = 'S';
	out[2] = LORA_PROTO_VERSION;
	out[3] = h->kind;
	put16(out + 4, h->device_id);
	put32(out + 6, h->message_id);
	put16(out + 10, h->part_index);
	put16(out + 12, h->part_count);
	put32(out + 14, h->total_size);
	put32(out + 18, h->crc32);
}

int lora_hdr_unpack(const uint8_t *in, size_t len, struct lora_hdr *h)
{
	if (len < LORA_HDR_LEN || in[0] != 'B' || in[1] != 'S' || in[2] != LORA_PROTO_VERSION) {
		return -EBADMSG;
	}
	h->kind = in[3];
	h->device_id = get16(in + 4);
	h->message_id = get32(in + 6);
	h->part_index = get16(in + 10);
	h->part_count = get16(in + 12);
	h->total_size = get32(in + 14);
	h->crc32 = get32(in + 18);
	return 0;
}

uint32_t lora_crc32(const uint8_t *data, size_t len)
{
#ifdef __ZEPHYR__
	/* CRC-32 ISO-HDLC (poly 0x04C11DB7 reflected, init/xorout 0xFFFFFFFF) == zlib.crc32 */
	return crc32_ieee(data, len);
#else
	uint32_t crc = 0xFFFFFFFFu;

	for (size_t i = 0; i < len; i++) {
		crc ^= data[i];
		for (int b = 0; b < 8; b++) {
			crc = (crc >> 1) ^ (0xEDB88320u & (uint32_t)-(int32_t)(crc & 1u));
		}
	}
	return ~crc;
#endif
}

uint32_t lora_airtime_us(const struct lora_phy *phy, size_t frame_len)
{
	const uint64_t sf = phy->sf;
	const uint64_t tsym_us = ((1ull << sf) * 1000ull) / phy->bw_khz;
	/* low data rate optimisation when the symbol lasts longer than 16 ms */
	const uint64_t de = ((1ull << sf) > 16ull * phy->bw_khz) ? 1u : 0u;
	const uint64_t pre_us = tsym_us * (4ull * phy->preamble + 17ull) / 4ull;
	/* explicit header (IH=0), payload CRC on (CRC=1) */
	const int64_t num = 8 * (int64_t)frame_len - 4 * (int64_t)sf + 28 + 16;
	const int64_t den = 4 * ((int64_t)sf - 2 * (int64_t)de);
	int64_t n = 0;

	if (num > 0) {
		n = ((num + den - 1) / den) * ((int64_t)phy->cr + 4);
	}
	n += 8;
	return (uint32_t)(pre_us + (uint64_t)n * tsym_us);
}
