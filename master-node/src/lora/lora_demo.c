/* SPDX-License-Identifier: Apache-2.0
 *
 * Demo: "Hello world" -> border router -> ACK (CRC ok) / NACK (CRC bad -> resend).
 */
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <zephyr/kernel.h>
#include <zephyr/logging/log.h>
#include <zephyr/random/random.h>

#include "lora_demo.h"
#include "lora_link.h"
#include "lora_radio.h"

LOG_MODULE_REGISTER(lora_demo, LOG_LEVEL_DBG);

#define HELLO "Hello world"
#define BODY_MAX (sizeof(HELLO) + CONFIG_APP_LORA_DEMO_EXTRA_BYTES)

static struct lora_link demo_link;

static void build_body(uint8_t *out, size_t *len)
{
	memcpy(out, HELLO, sizeof(HELLO) - 1);
	*len = sizeof(HELLO) - 1;
	/* optional filler to exercise multi-fragment messages */
#if CONFIG_APP_LORA_DEMO_EXTRA_BYTES > 0
	for (size_t i = 0; i < CONFIG_APP_LORA_DEMO_EXTRA_BYTES; i++) {
		out[(*len)++] = (uint8_t)('a' + (i % 26));
	}
#endif
}

void lora_demo_run(void)
{
	static uint8_t body[BODY_MAX];

	LOG_INF("=== LoRa demo: '%s' every %d s after ACK ===", HELLO, CONFIG_APP_LORA_DEMO_PERIOD_S);
	LOG_INF("waiting %d ms so the USB console can be opened", CONFIG_APP_LORA_DEMO_START_DELAY_MS);
	k_msleep(CONFIG_APP_LORA_DEMO_START_DELAY_MS);

	struct lora_phy phy;

	if (lora_radio_init(&demo_link.radio, &phy) != 0) {
		LOG_ERR("radio init failed, demo stopped");
		return;
	}

	demo_link.cfg = (struct lora_link_cfg){
		.device_id = CONFIG_APP_LORA_DEVICE_ID,
		.frag_size = CONFIG_APP_LORA_FRAG_SIZE,
		.phy = phy,
		.rx_quiet_ms = CONFIG_APP_LORA_RX_QUIET_MS,
		.margin_ms = CONFIG_APP_LORA_FEEDBACK_MARGIN_MS,
		.max_end_tries = CONFIG_APP_LORA_MAX_END_TRIES,
		.max_rounds = CONFIG_APP_LORA_MAX_ROUNDS,
	};

	LOG_INF("radio: %u Hz, SF%u, BW%u kHz, CR4/5, %d dBm, device_id %u",
		CONFIG_APP_LORA_FREQ_HZ, phy.sf, phy.bw_khz, CONFIG_APP_LORA_TX_POWER_DBM,
		CONFIG_APP_LORA_DEVICE_ID);
	LOG_INF("airtime: 255 B frame %u ms, feedback wait %u ms",
		lora_airtime_ms(&phy, LORA_MAX_FRAME), lora_link_feedback_wait_ms(&demo_link.cfg));

	/* Random start: the router remembers finished message ids, so a counter that
	 * restarts at 0 after every reset would be mistaken for old duplicates. */
	uint32_t msg_id = sys_rand32_get();
	uint32_t n = 0;

	while (true) {
		size_t len;

		build_body(body, &len);
		n++;
		demo_link.cfg.fault_corrupt_first = CONFIG_APP_LORA_DEMO_CORRUPT_EVERY > 0 &&
					       (n % CONFIG_APP_LORA_DEMO_CORRUPT_EVERY) == 0;

		LOG_INF("--- message #%u ---", n);
		int err = lora_link_send(&demo_link, LORA_KIND_DEMO, msg_id++, body, len);

		if (err == 0) {
			LOG_INF("#%u delivered: ACK (data frames %u, END %u, NACKs %u, airtime ~%u ms)",
				n, demo_link.stats.data_tx, demo_link.stats.end_tx, demo_link.stats.nacks,
				demo_link.stats.airtime_ms);
		} else {
			LOG_ERR("#%u FAILED (%d): %s", n, err,
				err == -ETIMEDOUT ? "no feedback from router" : "radio error / too many NACKs");
		}
		k_sleep(K_SECONDS(CONFIG_APP_LORA_DEMO_PERIOD_S));
	}
}
