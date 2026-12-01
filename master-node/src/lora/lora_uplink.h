/* SPDX-License-Identifier: Apache-2.0
 *
 * LoRa uplink: sends the camera node's picture and battery report to the border router.
 *
 *   main thread                         uplink thread (this module)
 *   take_image() -> submit_image()  ->  IMAGE message (raw JPEG), then ENTRY message (JSON:
 *                                       detection status, size, id of the image message)
 *   read_battery() -> submit_battery()-> TELEMETRY message (JSON)
 *
 * Both submit functions return immediately; the (slow) radio work happens in the uplink
 * thread, so BLE/PIR handling is never blocked by a transfer that takes minutes.
 *
 * The picture is NOT copied: it stays in the image store. While it is being sent
 * lora_uplink_image_busy() is true and the caller must not call take_image() (it would
 * overwrite the buffer). Battery reports are small and copied into a queue.
 */
#ifndef LORA_UPLINK_H_
#define LORA_UPLINK_H_

#include <errno.h>
#include <stdbool.h>
#include <zephyr/sys/util_macro.h>   /* IS_ENABLED */

#include "../camera_node.h"
#include "../image_store.h"

#if IS_ENABLED(CONFIG_APP_LORA_UPLINK)

/* Start the uplink thread (it initialises the radio itself). Call once from main(). */
int lora_uplink_init(void);

/* Queue a picture. 0 on success, -EBUSY if the previous picture is still being sent,
 * -ENODEV if the radio failed to start, -EINVAL for an empty picture. */
int lora_uplink_submit_image(const struct stored_image *img);

/* True from a successful submit until the picture has been delivered or given up. */
bool lora_uplink_image_busy(void);

/* Queue a battery report. 0 on success, -ENOMEM if the queue is full (report dropped),
 * -ENODEV if the radio failed to start. */
int lora_uplink_submit_battery(const struct battery_info *bat);

#else /* uplink not built: no-op stubs so main.c needs no #ifdefs */

static inline int lora_uplink_init(void) { return 0; }
static inline int lora_uplink_submit_image(const struct stored_image *img) { (void)img; return -ENOTSUP; }
static inline bool lora_uplink_image_busy(void) { return false; }
static inline int lora_uplink_submit_battery(const struct battery_info *bat) { (void)bat; return -ENOTSUP; }

#endif

#endif /* LORA_UPLINK_H_ */
