/* SPDX-License-Identifier: Apache-2.0
 *
 * LoRa uplink: tells the border router about every visitor and about the batteries.
 *
 *   PIR  -> lora_uplink_send_entry()      ENTRY message (JSON) with a fresh message_id N
 *           take_image()
 *        -> lora_uplink_submit_image(N)   IMAGE message (raw JPEG) with the SAME id N
 *   RTC alarm -> lora_uplink_submit_battery()   TELEMETRY message (JSON): master + camera battery
 *
 * The border router links ENTRY and IMAGE by (device_id, message_id).
 *
 * All sending happens in the uplink thread, so BLE/PIR handling is never blocked by a
 * transfer that takes minutes (only send_entry() may wait, briefly, for its own ENTRY).
 *
 * The picture is NOT copied: it stays in the image store. While it is being sent
 * lora_uplink_image_busy() is true and the caller must not call take_image() (it would
 * overwrite the buffer). Battery reports are small and copied into a queue.
 */
#ifndef LORA_UPLINK_H_
#define LORA_UPLINK_H_

#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <zephyr/sys/util_macro.h>   /* IS_ENABLED */

#include "../camera_node.h"
#include "../image_store.h"

/* Result of one battery job. A node that could not be read has *_ok / master_err set. */
struct battery_report {
	int master_err;                 /* 0 = master battery read; else negative errno */
	struct battery_info master;
	bool camera_ok;                 /* camera node answered */
	struct battery_info camera;
};

#if IS_ENABLED(CONFIG_APP_LORA_UPLINK)

/* Start the uplink thread (it initialises the radio itself). Call once from main(). */
int lora_uplink_init(void);

/*
 * A visitor was detected: allocate a message_id (always written to *id_out) and queue the
 * ENTRY message. `image_expected` tells the router whether a picture will follow.
 * With wait_s > 0 it blocks until the ENTRY was delivered / given up (at most wait_s).
 * Returns 0 (queued, or delivered when waiting), -ETIMEDOUT (still pending after wait_s),
 * the send error if the ENTRY was given up, -ENOMEM (queue full), -ENODEV (no radio).
 * In every case the caller may go on and take the picture.
 */
int lora_uplink_send_entry(uint32_t *id_out, bool image_expected, uint32_t wait_s);

/* Queue the picture for ENTRY `message_id`. 0 on success, -EBUSY if the previous picture is
 * still being sent, -ENODEV if the radio failed to start, -EINVAL for an empty picture. */
int lora_uplink_submit_image(const struct stored_image *img, uint32_t message_id);

/* True from a successful submit until the picture has been delivered or given up. */
bool lora_uplink_image_busy(void);

/* Queue a battery report. 0 on success, -ENOMEM if the queue is full (report dropped),
 * -ENODEV if the radio failed to start. */
int lora_uplink_submit_battery(const struct battery_report *rep);

#else /* uplink not built: no-op stubs so main.c needs no #ifdefs */

static inline int lora_uplink_init(void) { return 0; }
static inline int lora_uplink_send_entry(uint32_t *id_out, bool image_expected, uint32_t wait_s)
{
	(void)image_expected; (void)wait_s;
	if (id_out) { *id_out = 0; }
	return -ENOTSUP;
}
static inline int lora_uplink_submit_image(const struct stored_image *img, uint32_t message_id)
{
	(void)img; (void)message_id; return -ENOTSUP;
}
static inline bool lora_uplink_image_busy(void) { return false; }
static inline int lora_uplink_submit_battery(const struct battery_report *rep) { (void)rep; return -ENOTSUP; }

#endif

#endif /* LORA_UPLINK_H_ */
