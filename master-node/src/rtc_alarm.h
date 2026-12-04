/* SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include <zephyr/kernel.h>
#include <zephyr/sys/atomic.h>

/* Register the event to raise in the main thread (sets bit `alarm_bit` in *requests and
 * gives *wake_sem). The alarm time is CONFIG_APP_BATTERY_ALARM_HOUR/MINUTE/SECOND. */
int rtc_alarm_init(struct k_sem *wake_sem, atomic_t *requests, int alarm_bit);

/*
 * Tell the software clock the current LOCAL time (24-hour clock). The alarm then fires at
 * the next HH:MM:SS configured in menuconfig and every 24 h after that, waking the nRF from
 * idle (Zephyr System ON; the k_timer runs from the low-frequency RTC).
 *
 * The nRF52840 RTC counts time but has no calendar clock: call this after every cold boot
 * from a real time source (CONFIG_APP_RTC_BOOT_* for a fixed boot time, an RTC chip, USB...).
 * DST changes and drift need another synchronisation. The callback never touches I2C/BLE.
 */
int rtc_alarm_set_local_time(int hour, int minute, int second);
