/* SPDX-License-Identifier: Apache-2.0
 *
 * Tiny logging shim so lora_link.c / lora_proto.c build both in Zephyr
 * (real LOG_xxx) and on a PC (host interop test, prints to stderr).
 */
#ifndef LORA_LOG_H_
#define LORA_LOG_H_

#ifdef __ZEPHYR__
#include <zephyr/logging/log.h>
#define LORA_LOG_REGISTER(name)  LOG_MODULE_REGISTER(name, LOG_LEVEL_DBG)
#define LL_DBG(...) LOG_DBG(__VA_ARGS__)
#define LL_INF(...) LOG_INF(__VA_ARGS__)
#define LL_WRN(...) LOG_WRN(__VA_ARGS__)
#define LL_ERR(...) LOG_ERR(__VA_ARGS__)
#else
#include <stdio.h>
#define LORA_LOG_REGISTER(name)
#define LL_LOG_(lvl, ...) do { fprintf(stderr, "[" lvl "] "); fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } while (0)
#define LL_DBG(...) LL_LOG_("DBG", __VA_ARGS__)
#define LL_INF(...) LL_LOG_("INF", __VA_ARGS__)
#define LL_WRN(...) LL_LOG_("WRN", __VA_ARGS__)
#define LL_ERR(...) LL_LOG_("ERR", __VA_ARGS__)
#endif

#endif /* LORA_LOG_H_ */
