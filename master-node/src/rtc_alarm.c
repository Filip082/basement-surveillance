/* SPDX-License-Identifier: Apache-2.0 */
#include "rtc_alarm.h"

#include <errno.h>
#include <zephyr/logging/log.h>

LOG_MODULE_REGISTER(rtc_alarm, LOG_LEVEL_INF);

#define DAY_SECONDS 86400
#define ALARM_SECONDS (CONFIG_APP_BATTERY_ALARM_HOUR * 3600 + CONFIG_APP_BATTERY_ALARM_MINUTE * 60 + \
		       CONFIG_APP_BATTERY_ALARM_SECOND)

static struct k_sem *notification_sem;
static atomic_t *request_word;
static int request_bit;

/* Timer context: only set the flag and wake main(). */
static void alarm_expired(struct k_timer *timer)
{
	ARG_UNUSED(timer);

	if (notification_sem != NULL && request_word != NULL) {
		atomic_set_bit(request_word, request_bit);
		k_sem_give(notification_sem);
	}
}

K_TIMER_DEFINE(alarm_timer, alarm_expired, NULL);

int rtc_alarm_init(struct k_sem *wake_sem, atomic_t *requests, int alarm_bit)
{
	if (wake_sem == NULL || requests == NULL || alarm_bit < 0 ||
	    alarm_bit >= (int)(sizeof(atomic_val_t) * 8U)) {
		return -EINVAL;
	}
	notification_sem = wake_sem;
	request_word = requests;
	request_bit = alarm_bit;
	return 0;
}

int rtc_alarm_set_local_time(int hour, int minute, int second)
{
	if (notification_sem == NULL || request_word == NULL) {
		return -EAGAIN;
	}
	if (hour < 0 || hour > 23 || minute < 0 || minute > 59 || second < 0 || second > 59) {
		return -EINVAL;
	}

	int until_alarm = ALARM_SECONDS - (hour * 3600 + minute * 60 + second);

	if (until_alarm <= 0) {   /* already passed today (or exactly now): next occurrence */
		until_alarm += DAY_SECONDS;
	}

	k_timer_start(&alarm_timer, K_SECONDS(until_alarm), K_SECONDS(DAY_SECONDS));

	LOG_INF("clock set to %02d:%02d:%02d; battery alarm at %02d:%02d:%02d, first in %d s, then every 24 h",
		hour, minute, second, CONFIG_APP_BATTERY_ALARM_HOUR, CONFIG_APP_BATTERY_ALARM_MINUTE,
		CONFIG_APP_BATTERY_ALARM_SECOND, until_alarm);
	return 0;
}
