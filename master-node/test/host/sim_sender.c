/* Host build of the REAL sender (lora_proto.c + lora_link.c) for the interop test.
 *
 * The radio is replaced by a text protocol on stdin/stdout driven by
 * border-router/tests/test_interop_c.py, which plays the channel + the Python router
 * on a virtual clock:
 *   C -> py:  "TX <t_us> <hex>"            frame transmitted at virtual time t
 *             "RX <t_us> <timeout_ms>"     C starts listening
 *             "RESULT <rc> <data_tx> <end_tx> <nacks> <end_timeouts> <airtime_ms>"
 *   py -> C:  "FRAME <hex> <elapsed_us>"   or   "TIMEOUT"
 *
 * usage: sim_sender <kind> <device_id> <message_id> <size> <frag_size> <corrupt_first 0|1>
 *                   [sf bw_khz]
 */
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lora_link.h"

static uint64_t vnow_us;
static struct lora_phy phy;

static int sim_tx(void *ctx, const uint8_t *buf, size_t len)
{
	(void)ctx;
	printf("TX %llu ", (unsigned long long)vnow_us);
	for (size_t i = 0; i < len; i++) {
		printf("%02x", buf[i]);
	}
	printf("\n");
	fflush(stdout);
	vnow_us += lora_airtime_us(&phy, len);
	return 0;
}

static int sim_rx(void *ctx, uint8_t *buf, size_t max, uint32_t timeout_ms, int16_t *rssi)
{
	(void)ctx;
	char line[1024];

	printf("RX %llu %u\n", (unsigned long long)vnow_us, timeout_ms);
	fflush(stdout);
	if (!fgets(line, sizeof(line), stdin)) {
		return -EIO;
	}
	if (strncmp(line, "FRAME ", 6) != 0) {
		vnow_us += (uint64_t)timeout_ms * 1000;
		return -EAGAIN;
	}
	char *hex = line + 6;
	size_t n = 0;

	while (hex[0] && hex[1] && hex[0] != ' ' && n < max) {
		unsigned int v;

		sscanf(hex, "%2x", &v);
		buf[n++] = (uint8_t)v;
		hex += 2;
	}
	vnow_us += strtoull(hex, NULL, 10);
	*rssi = -70;
	return (int)n;
}

static uint32_t sim_now(void *ctx)
{
	(void)ctx;
	return (uint32_t)(vnow_us / 1000);
}

int main(int argc, char **argv)
{
	if (argc < 7) {
		fprintf(stderr, "usage: %s kind device msgid size frag corrupt [sf bw]\n", argv[0]);
		return 2;
	}
	static struct lora_link lk;
	const size_t size = strtoul(argv[4], NULL, 0);
	static uint8_t body[200000];

	phy = (struct lora_phy){ .sf = argc > 7 ? atoi(argv[7]) : 9,
				 .bw_khz = argc > 8 ? atoi(argv[8]) : 125, .cr = 1, .preamble = 8 };
	lk.cfg = (struct lora_link_cfg){
		.device_id = (uint16_t)strtoul(argv[2], NULL, 0),
		.frag_size = (uint16_t)strtoul(argv[5], NULL, 0),
		.phy = phy,
		.rx_quiet_ms = 250,
		.margin_ms = 1500,
		.max_end_tries = 5,
		.max_rounds = 20,
		.fault_corrupt_first = atoi(argv[6]) != 0,
	};
	lk.radio = (struct lora_radio_ops){ .tx = sim_tx, .rx = sim_rx, .now_ms = sim_now };
	for (size_t i = 0; i < size; i++) {
		body[i] = (uint8_t)(i * 7 + 3);
	}
	if (size >= 11 && atoi(argv[1]) == LORA_KIND_DEMO) {
		memcpy(body, "Hello world", 11);
	}
	int rc = lora_link_send(&lk, (uint8_t)atoi(argv[1]), (uint32_t)strtoul(argv[3], NULL, 0), body, size);

	printf("RESULT %d %u %u %u %u %u\n", rc, lk.stats.data_tx, lk.stats.end_tx, lk.stats.nacks,
	       lk.stats.end_timeouts, lk.stats.airtime_ms);
	fflush(stdout);
	return 0;
}
