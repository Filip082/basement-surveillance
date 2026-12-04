/*
 * SPDX-License-Identifier: Apache-2.0
 *
 * PIR is connected to PCF8575 P04, and the expander /INT line wakes the nRF.
 * Camera image reception remains in camera_node.c.
 *
 * Two kinds of events wake main():
 *
 *  PIR   -> ENTRY over LoRa (new message_id N), THEN take_image(), then the picture over
 *           LoRa with the same id N. The border router links both by N.
 *  RTC   -> at the time set in menuconfig (APP_BATTERY_ALARM_*): read the master's own
 *           battery and the camera node's battery (read_battery()); when both are known one
 *           telemetry message goes out, if one failed a "reading problem" message goes out.
 */

#include <errno.h>
#include <zephyr/drivers/gpio.h>
#include <zephyr/kernel.h>
#include <zephyr/logging/log.h>

#include "battery.h"
#include "camera_node.h"
#include "rtc_alarm.h"

#include "lora/lora_uplink.h"   /* no-op stubs when the uplink is not built */
#if IS_ENABLED(CONFIG_APP_LORA_DEMO)
#include "lora/lora_demo.h"
#endif

LOG_MODULE_REGISTER(master_node, LOG_LEVEL_DBG);

/* ------------------------------------------------------------------------
 * MAIN LOGIC (PIR / camera / battery / RTC). It is disabled only while the LoRa
 * demo is on (CONFIG_APP_LORA_DEMO=y, default n).
 * ------------------------------------------------------------------------ */
#if !IS_ENABLED(CONFIG_APP_LORA_DEMO)

/* Existing on-board LED (active-low physically on the XIAO). */
static const struct gpio_dt_spec status_led = GPIO_DT_SPEC_GET(DT_ALIAS(led0), gpios);

/* A short LED indication without delaying the camera request. */
static void status_led_off(struct k_work *work)
{
    ARG_UNUSED(work);
    (void)gpio_pin_set_dt(&status_led, 0);
}

K_WORK_DELAYABLE_DEFINE(status_led_off_work, status_led_off);

BUILD_ASSERT(DT_NODE_HAS_PROP(DT_PATH(zephyr_user), pir_gpios),
             "the board overlay must define zephyr,user pir-gpios");

/* Real PIR input on PCF8575 P04; /INT is wired to XIAO D0. */
static const struct gpio_dt_spec pir = GPIO_DT_SPEC_GET(DT_PATH(zephyr_user), pir_gpios);
static struct gpio_callback pir_cb_data;
static K_SEM_DEFINE(event_sem, 0, 1);

#define REQ_IMAGE   0
#define REQ_BATTERY 1
static atomic_t requests;

#define PIR_DEBOUNCE_MS 300

/* PIR input change callback: debounced; wakes the main thread. */
static void trigger_isr(const struct device *port, struct gpio_callback *cb, uint32_t pins)
{
	static int64_t last_ms;
	int64_t now = k_uptime_get();

	if (now - last_ms < PIR_DEBOUNCE_MS) {
		return;
	}
	last_ms = now;
	atomic_set_bit(&requests, REQ_IMAGE);
	k_sem_give(&event_sem);
}

static int input_init(const struct gpio_dt_spec *spec, struct gpio_callback *cb,
		      gpio_callback_handler_t isr)
{
	if (!gpio_is_ready_dt(spec)) {
        LOG_ERR("input GPIO controller not ready");
        return -ENODEV;
    }

    // PCF8575: nie konfigurujemy GPIO_INPUT
    // ze wzgledu na blad sterownika w Zephyr 4.4.2.

    gpio_init_callback(cb, isr, BIT(spec->pin));

    int err = gpio_add_callback(spec->port, cb);
    if (err) {
        return err;
    }

    return gpio_pin_interrupt_configure_dt(
        spec, GPIO_INT_EDGE_TO_ACTIVE
    );
}

/* PIR detected: ENTRY first (message_id N), only then the picture, sent with the same N. */
static void handle_visit(void)
{
	uint32_t id;
	const bool busy = lora_uplink_image_busy();

	/* While the previous picture is still on air (minutes) the camera is left alone:
	 * take_image() would overwrite it. The visit is still reported, without a picture. */
	int err = lora_uplink_send_entry(&id, !busy, busy ? 0 : CONFIG_APP_ENTRY_WAIT_S);

	if (err != 0 && err != -ENOTSUP) {
		LOG_WRN("ENTRY 0x%08x not confirmed by the router (%d), taking the picture anyway", id, err);
	}
	if (busy) {
		LOG_WRN("previous picture is still being sent over LoRa: no picture for ENTRY 0x%08x", id);
		return;
	}

	if (!take_image()) {
		LOG_WRN("no picture for ENTRY 0x%08x", id);
		return;
	}
	const struct stored_image *img = get_image();

	if (img == NULL) {
		return;
	}
	LOG_DBG("image ready: %u bytes, %s", img->len, image_status_str(img->status));

	err = lora_uplink_submit_image(img, id);
	if (err != 0 && err != -ENOTSUP) {
		LOG_ERR("picture for ENTRY 0x%08x not queued for LoRa: %d", id, err);
	}
}

/* RTC alarm: both batteries, one report. A node that cannot be read is reported as a problem. */
static void handle_battery_alarm(void)
{
	struct battery_report rep = {0};

	rep.master_err = read_own_battery(&rep.master);
	if (rep.master_err != 0) {
		LOG_ERR("master battery not read: %d", rep.master_err);
	}

	for (int attempt = 1; attempt <= CONFIG_APP_BATTERY_CAMERA_ATTEMPTS && !rep.camera_ok; attempt++) {
		rep.camera_ok = read_battery(&rep.camera);
		if (!rep.camera_ok) {
			LOG_WRN("camera battery not read (attempt %d/%d)", attempt,
				CONFIG_APP_BATTERY_CAMERA_ATTEMPTS);
		}
	}

	int err = lora_uplink_submit_battery(&rep);

	if (err != 0 && err != -ENOTSUP) {
		LOG_ERR("battery report not queued for LoRa: %d", err);
	}
}

#endif /* !CONFIG_APP_LORA_DEMO */

int main(void)
{
#if IS_ENABLED(CONFIG_APP_LORA_DEMO)
    /* ---- LoRa demo: "Hello world" -> router -> ACK/NACK, logs on the USB console ---- */
    LOG_INF("master-node up on %s (LORA DEMO build)", CONFIG_BOARD_TARGET);
    lora_demo_run();   /* never returns unless the radio fails to initialise */
    return 0;
#else
    LOG_INF("master-node up on %s", CONFIG_BOARD_TARGET);

    /* PCF8575 is initialized by Zephyr. Its /INT line is on XIAO D0. */
    if (!gpio_is_ready_dt(&status_led) ||
        gpio_pin_configure_dt(&status_led, GPIO_OUTPUT_INACTIVE) != 0) {
        LOG_ERR("status LED not ready");
        return -ENODEV;
    }

    /* No changes to BLE initialization or camera_node_* functions. */
    if (camera_node_init() || input_init(&pir, &pir_cb_data, trigger_isr)) {
        LOG_ERR("setup failed - check the board overlay / PCF INT on D0");
        return -ENODEV;
    }

    /* LoRa uplink thread (does nothing unless CONFIG_APP_LORA_UPLINK=y) */
    (void)lora_uplink_init();

    /* Clear any pending PCF8575 change and establish an initial PIR state. */
    int initial_pir = gpio_pin_get_dt(&pir);
    if (initial_pir < 0) {
        LOG_ERR("PIR initial read over I2C failed: %d", initial_pir);
        return initial_pir;
    }

    if (rtc_alarm_init(&event_sem, &requests, REQ_BATTERY) != 0) {
        LOG_ERR("RTC alarm initialization failed");
        return -EINVAL;
    }

#if CONFIG_APP_RTC_BOOT_HOUR >= 0
    /* Requires an actually known local time at power-on. */
    (void)rtc_alarm_set_local_time(CONFIG_APP_RTC_BOOT_HOUR,
                                   CONFIG_APP_RTC_BOOT_MINUTE,
                                   CONFIG_APP_RTC_BOOT_SECOND);
#else
    LOG_WRN("No wall clock: battery alarm unarmed; sync with rtc_alarm_set_local_time()");
#endif

    while (true) {
        LOG_INF("sleeping until PIR / RTC event");
        k_sem_take(&event_sem, K_FOREVER);

        /* The alarm callback does not touch I2C/BLE/LoRa; the work is done here. */
        if (atomic_test_and_clear_bit(&requests, REQ_BATTERY)) {
            LOG_INF("RTC alarm: battery report (master + camera node)");
            handle_battery_alarm();
        }

        if (atomic_test_and_clear_bit(&requests, REQ_IMAGE)) {
            /* Zephyr 4.4 PCF857x callbacks signal BOTH edges regardless
             * of requested trigger. Only PIR HIGH may request an image. */
            int pir_state = gpio_pin_get_dt(&pir);
            if (pir_state < 0) {
                LOG_ERR("PIR read failed: %d", pir_state);
            } else if (pir_state == 1) {
                LOG_DBG("PIR detected.");
                /* Preserve the LED indication on a valid interrupt. */
                (void)gpio_pin_set_dt(&status_led, 1);
                (void)k_work_reschedule(&status_led_off_work, K_SECONDS(2));

                handle_visit();
            } else {
                LOG_DBG("PCF interrupt ignored: PIR is LOW");
            }
        }
    }
    return 0;
#endif /* CONFIG_APP_LORA_DEMO */
}
