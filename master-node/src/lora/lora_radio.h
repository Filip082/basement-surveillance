/* SPDX-License-Identifier: Apache-2.0
 *
 * Zephyr glue: Wio-SX1262 (devicetree alias lora0) -> struct lora_radio_ops.
 */
#ifndef LORA_RADIO_H_
#define LORA_RADIO_H_

#include "lora_link.h"

/* Checks the device and returns ops bound to a static radio instance.
 * Returns 0 or a negative errno. */
int lora_radio_init(struct lora_radio_ops *ops, struct lora_phy *phy_out);

#endif /* LORA_RADIO_H_ */
