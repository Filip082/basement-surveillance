# SPDX-License-Identifier: Apache-2.0

cmake_minimum_required(VERSION 3.20.0)

# Console (printf/logs) is already over USB CDC ACM: the xiao_ble board enables
# CONFIG_BOARD_SERIAL_BACKEND_CDC_ACM by default. Don't add the cdc-acm-console
# snippet on top: it creates a second, unexposed CDC ACM port and steals
# zephyr,console from the one the host actually sees.

find_package(Zephyr REQUIRED HINTS $ENV{ZEPHYR_BASE})
project(master_node)

target_sources(app PRIVATE
    src/main.c
    src/camera_node.c
    src/camera_link.c
    src/image_store.c
    src/cam_wake.c
    src/rtc_alarm.c
    src/battery.c
)

# LoRa link + demo (needs the lora0 devicetree alias, i.e. the XIAO overlay)
target_sources_ifdef(CONFIG_APP_LORA app PRIVATE
    src/lora/lora_proto.c
    src/lora/lora_link.c
    src/lora/lora_radio.c
)
target_sources_ifdef(CONFIG_APP_LORA_DEMO app PRIVATE src/lora/lora_demo.c)
target_sources_ifdef(CONFIG_APP_LORA_UPLINK app PRIVATE src/lora/lora_uplink.c)
