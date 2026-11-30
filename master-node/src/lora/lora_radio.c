/* SPDX-License-Identifier: Apache-2.0 */
#include <errno.h>
#include <zephyr/device.h>
#include <zephyr/devicetree.h>
#include <zephyr/drivers/lora.h>
#include <zephyr/kernel.h>
#include <zephyr/logging/log.h>

#include "lora_radio.h"

LOG_MODULE_REGISTER(lora_radio, LOG_LEVEL_DBG);

BUILD_ASSERT(DT_NODE_EXISTS(DT_ALIAS(lora0)), "board needs the lora0 alias (boards/xiao_ble.overlay)");
BUILD_ASSERT(CONFIG_APP_LORA_BW_KHZ == 125 || CONFIG_APP_LORA_BW_KHZ == 250 ||
		     CONFIG_APP_LORA_BW_KHZ == 500,
	     "APP_LORA_BW_KHZ must be 125, 250 or 500");

static const struct device *const lora_dev = DEVICE_DT_GET(DT_ALIAS(lora0));

static struct {
	bool configured;
	bool tx_mode;
	int64_t tx_allowed_at; /* duty-cycle gate, k_uptime ms */
	struct lora_phy phy;
} st;

static enum lora_signal_bandwidth bw_enum(void)
{
	switch (CONFIG_APP_LORA_BW_KHZ) {
	case 250:
		return BW_250_KHZ;
	case 500:
		return BW_500_KHZ;
	default:
		return BW_125_KHZ;
	}
}

/* The Zephyr driver applies the modem settings for either TX or RX, so the
 * mode has to be re-sent whenever we switch direction. */
static int set_mode(bool tx)
{
	if (st.configured && st.tx_mode == tx) {
		return 0;
	}

	struct lora_modem_config cfg = {
		.frequency = CONFIG_APP_LORA_FREQ_HZ,
		.bandwidth = bw_enum(),
		.datarate = (enum lora_datarate)CONFIG_APP_LORA_SF, /* SF_n == n */
		.coding_rate = CR_4_5,
		.preamble_len = CONFIG_APP_LORA_PREAMBLE,
		.tx_power = CONFIG_APP_LORA_TX_POWER_DBM,
		.tx = tx,
		.iq_inverted = false,
		.public_network = IS_ENABLED(CONFIG_APP_LORA_PUBLIC_NETWORK),
	};
	int err = lora_config(lora_dev, &cfg);

	if (err) {
		LOG_ERR("lora_config(%s) failed: %d", tx ? "tx" : "rx", err);
		st.configured = false;
		return err;
	}
	st.configured = true;
	st.tx_mode = tx;
	return 0;
}

static int radio_tx(void *ctx, const uint8_t *buf, size_t len)
{
	ARG_UNUSED(ctx);

	if (CONFIG_APP_LORA_DUTY_PERMILLE > 0) {
		const int64_t wait = st.tx_allowed_at - k_uptime_get();

		if (wait > 0) {
			LOG_INF("duty-cycle limit: waiting %lld ms before TX", (long long)wait);
			k_sleep(K_MSEC(wait));
		}
	}

	int err = set_mode(true);

	if (err) {
		return err;
	}

	const int64_t t0 = k_uptime_get();

	err = lora_send(lora_dev, (uint8_t *)buf, len);
	if (err) {
		LOG_ERR("lora_send failed: %d", err);
		st.configured = false;
		return err;
	}

	if (CONFIG_APP_LORA_DUTY_PERMILLE > 0) {
		const int64_t air = lora_airtime_ms(&st.phy, len);

		/* off-time = airtime * (1/duty - 1) */
		st.tx_allowed_at = t0 + air + air * (1000 - CONFIG_APP_LORA_DUTY_PERMILLE) /
						      CONFIG_APP_LORA_DUTY_PERMILLE;
	}
	return 0;
}

static int radio_rx(void *ctx, uint8_t *buf, size_t max, uint32_t timeout_ms, int16_t *rssi)
{
	ARG_UNUSED(ctx);

	int err = set_mode(false);

	if (err) {
		return err;
	}

	int8_t snr = 0;
	int n = lora_recv(lora_dev, buf, max > 255 ? 255 : (uint8_t)max, K_MSEC(timeout_ms), rssi, &snr);

	if (n > 0) {
		LOG_DBG("rx %d B, rssi %d dBm, snr %d dB", n, *rssi, snr);
	}
	return n; /* <0: timeout (-EAGAIN) or error */
}

static uint32_t radio_now(void *ctx)
{
	ARG_UNUSED(ctx);
	return k_uptime_get_32();
}

int lora_radio_init(struct lora_radio_ops *ops, struct lora_phy *phy_out)
{
	if (!device_is_ready(lora_dev)) {
		LOG_ERR("LoRa device %s not ready (SPI/pins? see boards/xiao_ble.overlay)", lora_dev->name);
		return -ENODEV;
	}

	st.phy = (struct lora_phy){
		.sf = CONFIG_APP_LORA_SF,
		.bw_khz = CONFIG_APP_LORA_BW_KHZ,
		.cr = 1,
		.preamble = CONFIG_APP_LORA_PREAMBLE,
	};
	st.configured = false;
	st.tx_allowed_at = 0;

	int err = set_mode(false);

	if (err) {
		return err;
	}

	ops->ctx = NULL;
	ops->tx = radio_tx;
	ops->rx = radio_rx;
	ops->now_ms = radio_now;
	*phy_out = st.phy;
	return 0;
}
