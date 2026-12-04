/* SPDX-License-Identifier: Apache-2.0
 *
 * Battery of the master node itself (XIAO nRF52840: LiPo on the BAT pads, voltage divider
 * 1 MOhm / 510 kOhm to P0.31 = AIN7, divider enabled by driving P0.14 LOW).
 * Wiring lives in boards/xiao_ble.overlay (zephyr,user: io-channels, vbat-enable-gpios).
 *
 * The camera node's battery comes from read_battery() in camera_node.h; both use the same
 * struct battery_info.
 */
#pragma once

#include "camera_node.h"

/*
 * Measure the master's own battery. Returns 0 and fills *out, or a negative errno:
 *   -ENOTSUP  no battery measurement on this board (e.g. nRF5340 DK)
 *   -EIO      ADC / GPIO error
 *   -ERANGE   voltage implausible for a LiPo (< 2.5 V or > 4.6 V): battery missing?
 * out->adc_mv is the voltage at the ADC pin, out->battery_mv the battery voltage.
 */
int read_own_battery(struct battery_info *out);
