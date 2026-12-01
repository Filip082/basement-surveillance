/* SPDX-License-Identifier: Apache-2.0 */
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <zephyr/kernel.h>
#include <zephyr/logging/log.h>
#include <zephyr/random/random.h>
#include <zephyr/sys/atomic.h>

#include "lora_link.h"
#include "lora_radio.h"
#include "lora_uplink.h"

LOG_MODULE_REGISTER(lora_uplink, LOG_LEVEL_DBG);

enum up_type { UP_IMAGE, UP_BATTERY };

struct up_item {
	enum up_type type;
	struct battery_info bat; /* only for UP_BATTERY; the picture stays in the image store */
};

K_MSGQ_DEFINE(up_q, sizeof(struct up_item), CONFIG_APP_LORA_UPLINK_QUEUE, 4);
K_THREAD_STACK_DEFINE(up_stack, CONFIG_APP_LORA_UPLINK_STACK);

static struct k_thread up_thread;
static struct lora_link up_link;
static struct lora_phy phy;
static struct stored_image img_slot; /* copy of the descriptor; .data still points into the store */
static atomic_t image_busy;
static atomic_t radio_failed;
static uint32_t next_id;

/* ---- helpers --------------------------------------------------------------------- */

static const char *status_name(enum image_status s)
{
	switch (s) {
	case IMAGE_NO_HUMAN:
		return "no_human";
	case IMAGE_HUMAN:
		return "human";
	case IMAGE_FACE:
		return "face";
	}
	return "unknown";
}

/* One complete message with retries. The retry reuses the message id: the router keeps
 * the fragments it already has, so it only has to ask for what is still missing. */
static int send_message(uint8_t kind, uint32_t id, const uint8_t *body, size_t len, const char *what)
{
	int err = -EIO;

	for (int attempt = 1; attempt <= 1 + CONFIG_APP_LORA_UPLINK_RETRIES; attempt++) {
		err = lora_link_send(&up_link, kind, id, body, len);
		if (err == 0) {
			LOG_INF("%s delivered: ACK (data frames %u, END %u, NACKs %u, ~%u s airtime)", what,
				up_link.stats.data_tx, up_link.stats.end_tx, up_link.stats.nacks,
				up_link.stats.airtime_ms / 1000);
			return 0;
		}
		LOG_ERR("%s attempt %d failed (%d): %s", what, attempt, err,
			err == -ETIMEDOUT ? "no feedback from router" : "radio error / too many NACKs");
		if (err == -EINVAL) {
			break; /* will never fit */
		}
		if (attempt <= CONFIG_APP_LORA_UPLINK_RETRIES) {
			k_sleep(K_SECONDS(CONFIG_APP_LORA_UPLINK_RETRY_DELAY_S));
		}
	}
	return err;
}

static void handle_image(void)
{
	const struct stored_image *img = &img_slot;
	const uint32_t frag = CONFIG_APP_LORA_FRAG_SIZE;
	const uint32_t frames = (img->len + frag - 1) / frag;
	const uint32_t air_s = frames * lora_airtime_ms(&phy, LORA_HDR_LEN + frag) / 1000;
	const uint32_t id = next_id++;

	LOG_INF("picture: %u B (%ux%u, %s) = %u fragments, ~%u s airtime%s", img->len, img->width,
		img->height, status_name(img->status), frames, air_s,
		CONFIG_APP_LORA_DUTY_PERMILLE > 0 ? " + duty-cycle pauses" : "");
	if (CONFIG_APP_LORA_DUTY_PERMILLE > 0) {
		LOG_INF("with the %d.%d %% duty limit the transfer takes about %u min",
			CONFIG_APP_LORA_DUTY_PERMILLE / 10, CONFIG_APP_LORA_DUTY_PERMILLE % 10,
			air_s * 1000 / CONFIG_APP_LORA_DUTY_PERMILLE / 60);
	}

	if (send_message(LORA_KIND_IMAGE, id, img->data, img->len, "picture") != 0) {
		LOG_ERR("picture msg 0x%08x lost", id);
		return;
	}

	/* Detection result as a small JSON ENTRY that points at the picture */
	char json[200];
	int n = snprintf(json, sizeof(json),
			 "{\"image_message_id\":%u,\"status\":\"%s\",\"human_count\":%u,"
			 "\"face_count\":%u,\"width\":%u,\"height\":%u,\"image_bytes\":%u}",
			 (unsigned int)id, status_name(img->status), img->human_count, img->face_count,
			 img->width, img->height, (unsigned int)img->len);

	if (n <= 0 || n >= (int)sizeof(json) || n > LORA_MAX_BODY) {
		LOG_ERR("entry JSON too long");
		return;
	}
	(void)send_message(LORA_KIND_ENTRY, next_id++, (const uint8_t *)json, (size_t)n, "entry info");
}

static void handle_battery(const struct battery_info *b)
{
	char json[120];
	int n = snprintf(json, sizeof(json),
			 "{\"type\":\"battery\",\"battery_percent\":%u,\"battery_mv\":%u,\"adc_mv\":%u}",
			 b->percent, b->battery_mv, b->adc_mv);

	if (n <= 0 || n >= (int)sizeof(json)) {
		LOG_ERR("battery JSON too long");
		return;
	}
	LOG_INF("battery report: %u %% (%u mV)", b->percent, b->battery_mv);
	(void)send_message(LORA_KIND_TELEMETRY, next_id++, (const uint8_t *)json, (size_t)n, "battery");
}

/* ---- thread ---------------------------------------------------------------------- */

static void uplink_thread(void *a, void *b, void *c)
{
	ARG_UNUSED(a);
	ARG_UNUSED(b);
	ARG_UNUSED(c);

	if (lora_radio_init(&up_link.radio, &phy) != 0) {
		LOG_ERR("radio init failed: nothing will be sent over LoRa");
		atomic_set(&radio_failed, 1);
	} else {
		up_link.cfg = (struct lora_link_cfg){
			.device_id = CONFIG_APP_LORA_DEVICE_ID,
			.frag_size = CONFIG_APP_LORA_FRAG_SIZE,
			.phy = phy,
			.rx_quiet_ms = CONFIG_APP_LORA_RX_QUIET_MS,
			.margin_ms = CONFIG_APP_LORA_FEEDBACK_MARGIN_MS,
			.max_end_tries = CONFIG_APP_LORA_MAX_END_TRIES,
			.max_rounds = CONFIG_APP_LORA_MAX_ROUNDS,
		};
		LOG_INF("uplink ready: %u Hz, SF%u, BW%u kHz, %d dBm, device_id %u, %d B fragments",
			CONFIG_APP_LORA_FREQ_HZ, phy.sf, phy.bw_khz, CONFIG_APP_LORA_TX_POWER_DBM,
			CONFIG_APP_LORA_DEVICE_ID, CONFIG_APP_LORA_FRAG_SIZE);
	}

	struct up_item it;

	while (true) {
		k_msgq_get(&up_q, &it, K_FOREVER);

		if (atomic_get(&radio_failed)) { /* drain so the image slot is released */
			LOG_WRN("dropping %s: radio not available", it.type == UP_IMAGE ? "picture" : "battery");
		} else if (it.type == UP_IMAGE) {
			handle_image();
		} else {
			handle_battery(&it.bat);
		}
		if (it.type == UP_IMAGE) {
			atomic_set(&image_busy, 0);
		}
	}
}

/* ---- public API ------------------------------------------------------------------ */

int lora_uplink_init(void)
{
	/* Random start: the router remembers finished message ids, so a counter restarting
	 * at 0 after every reset would be mistaken for old duplicates. */
	next_id = sys_rand32_get();

	k_thread_create(&up_thread, up_stack, K_THREAD_STACK_SIZEOF(up_stack), uplink_thread, NULL, NULL,
			NULL, K_PRIO_PREEMPT(8), 0, K_NO_WAIT);
	k_thread_name_set(&up_thread, "lora_uplink");
	return 0;
}

bool lora_uplink_image_busy(void)
{
	return atomic_get(&image_busy) != 0;
}

int lora_uplink_submit_image(const struct stored_image *img)
{
	if (img == NULL || img->data == NULL || img->len == 0) {
		return -EINVAL;
	}
	if (atomic_get(&radio_failed)) {
		return -ENODEV;
	}
	if (!atomic_cas(&image_busy, 0, 1)) {
		return -EBUSY;
	}
	img_slot = *img;

	struct up_item it = {.type = UP_IMAGE};

	if (k_msgq_put(&up_q, &it, K_NO_WAIT) != 0) {
		atomic_set(&image_busy, 0);
		return -ENOMEM;
	}
	LOG_INF("picture queued for LoRa (%u B)", img->len);
	return 0;
}

int lora_uplink_submit_battery(const struct battery_info *bat)
{
	if (bat == NULL) {
		return -EINVAL;
	}
	if (atomic_get(&radio_failed)) {
		return -ENODEV;
	}

	struct up_item it = {.type = UP_BATTERY, .bat = *bat};

	if (k_msgq_put(&up_q, &it, K_NO_WAIT) != 0) {
		LOG_WRN("uplink queue full: battery report dropped");
		return -ENOMEM;
	}
	return 0;
}
