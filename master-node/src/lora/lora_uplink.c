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

enum up_type { UP_ENTRY, UP_IMAGE, UP_BATTERY };

struct up_item {
	enum up_type type;
	uint32_t id;                  /* UP_ENTRY / UP_IMAGE: the shared message_id */
	bool image_expected;          /* UP_ENTRY */
	struct battery_report report; /* UP_BATTERY; the picture stays in the image store */
};

K_MSGQ_DEFINE(up_q, sizeof(struct up_item), CONFIG_APP_LORA_UPLINK_QUEUE, 4);
K_THREAD_STACK_DEFINE(up_stack, CONFIG_APP_LORA_UPLINK_STACK);

static struct k_thread up_thread;
static struct lora_link up_link;
static struct lora_phy phy;
static struct stored_image img_slot; /* copy of the descriptor; .data still points into the store */
static uint32_t img_slot_id;
static atomic_t image_busy;
static atomic_t radio_failed;
static atomic_t next_id;

/* send_entry() waits on these: the thread reports the result of the ENTRY it was waited for */
static K_SEM_DEFINE(entry_done, 0, 1);
static atomic_t entry_wait_id;   /* id the caller waits for (0 = nobody) */
static int entry_result;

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
static int send_message(uint8_t kind, uint32_t id, const uint8_t *body, size_t len, const char *what,
			int retries, int retry_delay_s)
{
	int err = -EIO;

	for (int attempt = 1; attempt <= 1 + retries; attempt++) {
		err = lora_link_send(&up_link, kind, id, body, len);
		if (err == 0) {
			LOG_INF("%s (msg 0x%08x) delivered: ACK (data frames %u, END %u, NACKs %u, ~%u s airtime)",
				what, id, up_link.stats.data_tx, up_link.stats.end_tx, up_link.stats.nacks,
				up_link.stats.airtime_ms / 1000);
			return 0;
		}
		LOG_ERR("%s (msg 0x%08x) attempt %d failed (%d): %s", what, id, attempt, err,
			err == -ETIMEDOUT ? "no feedback from router" : "radio error / too many NACKs");
		if (err == -EINVAL) {
			break; /* will never fit */
		}
		if (attempt <= retries) {
			k_sleep(K_SECONDS(retry_delay_s));
		}
	}
	return err;
}

static int send_text(uint8_t kind, uint32_t id, const char *json, int n, const char *what, int retries,
		     int retry_delay_s)
{
	if (n <= 0 || n >= LORA_MAX_BODY) { /* keep every JSON message in ONE radio frame */
		LOG_ERR("%s JSON too long (%d B)", what, n);
		return -EINVAL;
	}
	return send_message(kind, id, (const uint8_t *)json, (size_t)n, what, retries, retry_delay_s);
}

static int handle_entry(const struct up_item *it)
{
	char json[96];
	int n = snprintf(json, sizeof(json), "{\"type\":\"entry\",\"message_id\":%u,\"image_expected\":%s}",
			 (unsigned int)it->id, it->image_expected ? "true" : "false");

	LOG_INF("ENTRY msg 0x%08x (picture %s)", it->id, it->image_expected ? "follows" : "NOT taken");
	return send_text(LORA_KIND_ENTRY, it->id, json, n, "entry", CONFIG_APP_LORA_ENTRY_RETRIES,
			 CONFIG_APP_LORA_ENTRY_RETRY_DELAY_S);
}

static void handle_image(void)
{
	const struct stored_image *img = &img_slot;
	const uint32_t frag = CONFIG_APP_LORA_FRAG_SIZE;
	const uint32_t frames = (img->len + frag - 1) / frag;
	const uint32_t air_s = frames * lora_airtime_ms(&phy, LORA_HDR_LEN + frag) / 1000;
	const uint32_t id = img_slot_id;

	LOG_INF("picture for msg 0x%08x: %u B (%ux%u, %s) = %u fragments, ~%u s airtime%s", id, img->len,
		img->width, img->height, status_name(img->status), frames, air_s,
		CONFIG_APP_LORA_DUTY_PERMILLE > 0 ? " + duty-cycle pauses" : "");
	if (CONFIG_APP_LORA_DUTY_PERMILLE > 0) {
		LOG_INF("with the %d.%d %% duty limit the transfer takes about %u min",
			CONFIG_APP_LORA_DUTY_PERMILLE / 10, CONFIG_APP_LORA_DUTY_PERMILLE % 10,
			air_s * 1000 / CONFIG_APP_LORA_DUTY_PERMILLE / 60);
	}

	if (send_message(LORA_KIND_IMAGE, id, img->data, img->len, "picture", CONFIG_APP_LORA_UPLINK_RETRIES,
			 CONFIG_APP_LORA_UPLINK_RETRY_DELAY_S) != 0) {
		LOG_ERR("picture msg 0x%08x lost", id);
	}
}

/* One node of the battery report: {"percent":..,"battery_mv":..,"adc_mv":..} or {"error":".."} */
static int node_json(char *buf, size_t size, bool ok, const struct battery_info *b, const char *err)
{
	if (ok) {
		return snprintf(buf, size, "{\"percent\":%u,\"battery_mv\":%u,\"adc_mv\":%u}", b->percent,
				b->battery_mv, b->adc_mv);
	}
	return snprintf(buf, size, "{\"error\":\"%s\"}", err);
}

static const char *master_error_name(int err)
{
	switch (err) {
	case -ENOTSUP:
		return "not_supported";
	case -ERANGE:
		return "voltage_out_of_range";
	default:
		return "adc_failed";
	}
}

static void handle_battery(const struct battery_report *r)
{
	char m[64], c[64], json[256];
	bool master_ok = (r->master_err == 0);
	bool all_ok = master_ok && r->camera_ok;

	int mn = node_json(m, sizeof(m), master_ok, &r->master, master_error_name(r->master_err));
	int cn = node_json(c, sizeof(c), r->camera_ok, &r->camera, "no_report");

	if (mn <= 0 || mn >= (int)sizeof(m) || cn <= 0 || cn >= (int)sizeof(c)) {
		LOG_ERR("battery JSON too long");
		return;
	}
	int n = snprintf(json, sizeof(json), "{\"type\":\"%s\",\"status\":\"%s\",\"master\":%s,\"camera\":%s}",
			 all_ok ? "battery" : "battery_error", all_ok ? "ok" : "error", m, c);

	if (all_ok) {
		LOG_INF("battery report: master %u %% (%u mV), camera %u %% (%u mV)", r->master.percent,
			r->master.battery_mv, r->camera.percent, r->camera.battery_mv);
	} else {
		LOG_WRN("battery reading problem: master %s, camera %s",
			master_ok ? "ok" : master_error_name(r->master_err), r->camera_ok ? "ok" : "no_report");
	}
	(void)send_text(LORA_KIND_TELEMETRY, (uint32_t)atomic_inc(&next_id), json, n, "battery",
			CONFIG_APP_LORA_UPLINK_RETRIES, CONFIG_APP_LORA_UPLINK_RETRY_DELAY_S);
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
		bool radio_ok = !atomic_get(&radio_failed); /* else drain, so the image slot is released */

		switch (it.type) {
		case UP_ENTRY: {
			int res = -ENODEV;

			if (radio_ok) {
				res = handle_entry(&it);
			} else {
				LOG_WRN("dropping entry 0x%08x: radio not available", it.id);
			}
			if ((uint32_t)atomic_get(&entry_wait_id) == it.id) { /* send_entry() is waiting */
				entry_result = res;
				k_sem_give(&entry_done);
			}
			break;
		}
		case UP_IMAGE:
			if (radio_ok) {
				handle_image();
			} else {
				LOG_WRN("dropping picture 0x%08x: radio not available", it.id);
			}
			atomic_set(&image_busy, 0);
			break;
		case UP_BATTERY:
			if (radio_ok) {
				handle_battery(&it.report);
			} else {
				LOG_WRN("dropping battery report: radio not available");
			}
			break;
		}
	}
}

/* ---- public API ------------------------------------------------------------------ */

int lora_uplink_init(void)
{
	/* Random start: the router remembers finished message ids, so a counter restarting
	 * at 0 after every reset would be mistaken for old duplicates. */
	atomic_set(&next_id, (atomic_val_t)sys_rand32_get());

	k_thread_create(&up_thread, up_stack, K_THREAD_STACK_SIZEOF(up_stack), uplink_thread, NULL, NULL,
			NULL, K_PRIO_PREEMPT(8), 0, K_NO_WAIT);
	k_thread_name_set(&up_thread, "lora_uplink");
	return 0;
}

bool lora_uplink_image_busy(void)
{
	return atomic_get(&image_busy) != 0;
}

int lora_uplink_send_entry(uint32_t *id_out, bool image_expected, uint32_t wait_s)
{
	const uint32_t id = (uint32_t)atomic_inc(&next_id);

	if (id_out) {
		*id_out = id;
	}
	if (atomic_get(&radio_failed)) {
		return -ENODEV;
	}

	struct up_item it = {.type = UP_ENTRY, .id = id, .image_expected = image_expected};

	if (wait_s > 0) {
		k_sem_reset(&entry_done);
		atomic_set(&entry_wait_id, (atomic_val_t)id);
	}
	if (k_msgq_put(&up_q, &it, K_NO_WAIT) != 0) {
		atomic_set(&entry_wait_id, 0);
		LOG_WRN("uplink queue full: entry 0x%08x dropped", id);
		return -ENOMEM;
	}
	if (wait_s == 0) {
		return 0;
	}

	int rc = k_sem_take(&entry_done, K_SECONDS(wait_s));

	atomic_set(&entry_wait_id, 0);
	return rc == 0 ? entry_result : -ETIMEDOUT;
}

int lora_uplink_submit_image(const struct stored_image *img, uint32_t message_id)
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
	img_slot_id = message_id;

	struct up_item it = {.type = UP_IMAGE, .id = message_id};

	if (k_msgq_put(&up_q, &it, K_NO_WAIT) != 0) {
		atomic_set(&image_busy, 0);
		return -ENOMEM;
	}
	LOG_INF("picture queued for LoRa (%u B, msg 0x%08x)", img->len, message_id);
	return 0;
}

int lora_uplink_submit_battery(const struct battery_report *rep)
{
	if (rep == NULL) {
		return -EINVAL;
	}
	if (atomic_get(&radio_failed)) {
		return -ENODEV;
	}

	struct up_item it = {.type = UP_BATTERY, .report = *rep};

	if (k_msgq_put(&up_q, &it, K_NO_WAIT) != 0) {
		LOG_WRN("uplink queue full: battery report dropped");
		return -ENOMEM;
	}
	return 0;
}
