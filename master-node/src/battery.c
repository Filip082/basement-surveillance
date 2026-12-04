/* SPDX-License-Identifier: Apache-2.0 */
#include "battery.h"

#include <errno.h>
#include <zephyr/device.h>
#include <zephyr/devicetree.h>
#include <zephyr/drivers/adc.h>
#include <zephyr/drivers/gpio.h>
#include <zephyr/kernel.h>
#include <zephyr/logging/log.h>

LOG_MODULE_REGISTER(own_battery, LOG_LEVEL_DBG);

#if DT_NODE_HAS_PROP(DT_PATH(zephyr_user), vbat_enable_gpios) && \
	DT_NODE_HAS_PROP(DT_PATH(zephyr_user), io_channels)

#define SAMPLES 8

static const struct adc_dt_spec vbat_adc = ADC_DT_SPEC_GET_BY_IDX(DT_PATH(zephyr_user), 0);
static const struct gpio_dt_spec vbat_en = GPIO_DT_SPEC_GET(DT_PATH(zephyr_user), vbat_enable_gpios);

/* Typical single-cell LiPo at light load: millivolts -> percent (piecewise linear). */
static const struct {
	uint16_t mv;
	uint8_t pct;
} curve[] = {
	{3270, 0},  {3610, 5},  {3690, 10}, {3730, 20}, {3770, 30}, {3800, 40},
	{3840, 50}, {3870, 60}, {3950, 70}, {4020, 80}, {4110, 90}, {4200, 100},
};

static uint8_t mv_to_percent(uint32_t mv)
{
	if (mv <= curve[0].mv) {
		return 0;
	}
	for (size_t i = 1; i < ARRAY_SIZE(curve); i++) {
		if (mv <= curve[i].mv) {
			uint32_t span_mv = curve[i].mv - curve[i - 1].mv;
			uint32_t span_pct = curve[i].pct - curve[i - 1].pct;

			return curve[i - 1].pct + (mv - curve[i - 1].mv) * span_pct / span_mv;
		}
	}
	return 100;
}

int read_own_battery(struct battery_info *out)
{
	int16_t raw;
	struct adc_sequence seq = {.buffer = &raw, .buffer_size = sizeof(raw)};
	int32_t sum_mv = 0;
	int err;

	if (!adc_is_ready_dt(&vbat_adc) || !gpio_is_ready_dt(&vbat_en)) {
		LOG_ERR("ADC or divider-enable GPIO not ready");
		return -EIO;
	}
	err = adc_channel_setup_dt(&vbat_adc);
	if (err == 0) {
		err = adc_sequence_init_dt(&vbat_adc, &seq);
	}
	if (err == 0) {
		err = gpio_pin_configure_dt(&vbat_en, GPIO_OUTPUT_INACTIVE);
	}
	if (err) {
		LOG_ERR("setup failed: %d", err);
		return -EIO;
	}

	(void)gpio_pin_set_dt(&vbat_en, 1);   /* P0.14 LOW: connect the divider to the battery */
	k_msleep(10);                         /* let the divider and the ADC input settle */
	for (int i = 0; i < SAMPLES && err == 0; i++) {
		int32_t mv;

		err = adc_read_dt(&vbat_adc, &seq);
		if (err == 0) {
			mv = raw;
			err = adc_raw_to_millivolts_dt(&vbat_adc, &mv);
			sum_mv += mv;
		}
	}
	(void)gpio_pin_set_dt(&vbat_en, 0);   /* divider off again: no standby drain */
	if (err) {
		LOG_ERR("ADC read failed: %d", err);
		return -EIO;
	}

	uint32_t adc_mv = sum_mv / SAMPLES;
	uint32_t bat_mv = adc_mv * (CONFIG_APP_VBAT_R_TOP_OHMS + CONFIG_APP_VBAT_R_BOTTOM_OHMS) /
			  CONFIG_APP_VBAT_R_BOTTOM_OHMS;

	if (bat_mv < 2500 || bat_mv > 4600) {
		LOG_ERR("battery voltage %u mV is not plausible (battery missing?)", bat_mv);
		return -ERANGE;
	}
	out->adc_mv = adc_mv;
	out->battery_mv = bat_mv;
	out->percent = mv_to_percent(bat_mv);
	LOG_INF("own battery: %u %% (%u mV, %u mV at the ADC pin)", out->percent, out->battery_mv,
		out->adc_mv);
	return 0;
}

#else /* board without battery measurement */

int read_own_battery(struct battery_info *out)
{
	ARG_UNUSED(out);
	return -ENOTSUP;
}

#endif
