/* SPDX-License-Identifier: Apache-2.0 */
#ifndef LORA_DEMO_H_
#define LORA_DEMO_H_

/* LoRa link demo: sends "Hello world" every CONFIG_APP_LORA_DEMO_PERIOD_S seconds
 * after the previous ACK, repeating on NACK. Never returns. */
void lora_demo_run(void);

#endif
