# border-router

Python **3.15** service connecting a Raspberry Pi 4B and Seeed Wio-SX1262 to an HTTP backend. It receives raw LoRa fragments, assembles and CRC32-checks complete messages, sends whole-message ACK/NACK feedback, and retries HTTP delivery independently. This is a custom point-to-point protocol, not LoRaWAN.

This directory is the `border-router/` component of the larger [basement-surveillance project](../README.md). Run the container through the repository-root [`docker-compose.yml`](../docker-compose.yml), one directory above this README. The stack includes the backend, database and frontend; the router is enabled through the optional `hardware` profile.

> **Current status:** the router receives, reassembles, CRC-checks messages, answers ACK/NACK and **forwards** them to
> the backend over HTTP (`forwarder.py`, in-memory queue; the SQLite outbox is not implemented yet, see "Next steps").
> Message kind `7 DEMO` (raw text, used by the nRF "Hello world" demo) is only logged, never forwarded.

## Wiring (Wio-SX1262 → Raspberry Pi 4B)

| Wio signal | Raspberry Pi signal | Physical header pin |
|---|---|---:|
| VCC | 3.3 V | 1 |
| GND | Ground | 6 |
| SCK | GPIO11 / SPI0 SCLK | 23 |
| MOSI | GPIO10 / SPI0 MOSI | 19 |
| MISO | GPIO9 / SPI0 MISO | 21 |
| NSS | GPIO8 / SPI0 CE0 | 24 |
| NRST | GPIO22 | 15 |
| BUSY | GPIO23 | 16 |
| RF_SW | GPIO24 | 18 |

DIO1 is not wired, so the driver polls the radio's IRQ register. `RF_SW` is the RX-enable pin of the RF switch
(high while receiving); DIO2 switches the TX side. Always attach the antenna before transmitting.

## Run

On the Pi, enable SPI once (`dtparam=spi=on` in `/boot/firmware/config.txt`, reboot; `/dev/spidev0.0` must exist).

```bash
# from the repository root
docker compose --profile hardware build border-router
docker compose --profile hardware run --rm border-router python -m border_router --selfcheck   # wiring test
docker compose --profile hardware run --rm border-router python -m border_router --diag        # clock/RX-mode test
docker compose --profile hardware up -d border-router
docker compose logs -f border-router
```

If the `python:3.15-slim` tag is not available for your architecture yet, build with
`docker compose --profile hardware build --build-arg PYTHON_VERSION=3.14 border-router`
(the code runs on Python 3.11+).

`--selfcheck` resets the radio, programs it and reads back the sync word; it exits 0 when SPI, BUSY and NRST work.
Other Pi models: set `GPIO_CHIP` (Pi 5: `/dev/gpiochip4`) and adjust the `devices:` entry in `docker-compose.yml`.

### Expected log for the nRF demo

```
INFO router: RX DATA  dev=1 kind=DEMO msg=0x5a3c91e2 frag 1/1 len=11 rssi=-58dBm snr=9.8dB -> complete: 11 B, crc32 0x8bd69e52 OK
INFO router: MESSAGE OK   dev=1 kind=DEMO msg=0x5a3c91e2  11 B  crc32 OK  text='Hello world'
INFO router: RX END   dev=1 kind=DEMO msg=0x5a3c91e2 (complete) rssi=-58dBm snr=9.5dB -> feedback queued
INFO router: TX ACK  dev=1 kind=DEMO msg=0x5a3c91e2
```

With a corrupted fragment (`CONFIG_APP_LORA_DEMO_CORRUPT_EVERY=3` on the nRF) you additionally see
`WARNING router: CRC BAD ...` and `TX NACK 1 missing, listing [0]`, then the retransmission and ACK.

## Configuration (environment, see `.env`)

LoRa values **must equal** the firmware's `CONFIG_APP_LORA_*` (`master-node/Kconfig`).

| Variable | Default | Firmware option |
|---|---|---|
| `LORA_FREQUENCY_HZ` | `869525000` | `APP_LORA_FREQ_HZ` |
| `LORA_SF` | `7` | `APP_LORA_SF` |
| `LORA_BW_KHZ` | `250` | `APP_LORA_BW_KHZ` |
| `LORA_CR` | `5` (4/5) | fixed 4/5 |
| `LORA_PREAMBLE` | `8` | `APP_LORA_PREAMBLE` |
| `LORA_TX_POWER_DBM` | `14` | `APP_LORA_TX_POWER_DBM` (own, need not match) |
| `LORA_SYNC_WORD` | `0x1424` (private) | `APP_LORA_PUBLIC_NETWORK=n` (`0x3444` = public) |
| `LORA_DUTY_PERCENT` | `10` | `APP_LORA_DUTY_PERMILLE` (own limit) |
| `ROUTER_RX_QUIET_MS` | `250` | `APP_LORA_RX_QUIET_MS` (sender timeout derives from it) |
| `LORA_REGULATOR` | `dcdc` | — |
| `LORA_TCXO_VOLTAGE` / `LORA_TCXO_DELAY_MS` | `1.8` / `5` | `dio3-tcxo-voltage` / `tcxo-power-startup-delay-ms` in `boards/xiao_ble.overlay` (`none` = crystal module) |
| `MAX_BODY_BYTES` / `MAX_PARTS` | `1000000` / `10000` | receiver limits |
| `GPIO_CHIP`, `PIN_RESET/BUSY/RF_SW`, `SPI_BUS/DEVICE/HZ` | `/dev/gpiochip0`, 22/23/24, 0/0/2 MHz | — |
| `EVENT_LINK_TIMEOUT_S` | `3600` | how long an ENTRY waits for its IMAGE (and vice versa) |
| `BATTERY_LOW_PERCENT` | `20` | battery reports at/below this are logged as WARNING |
| `BACKEND_URL` | `http://backend:8000` | set in `docker-compose.yml` from `PORT` |
| `HTTP_TIMEOUT_S` | `15` | per-request timeout |
| `LOG_LEVEL` | `INFO` | — |

EU868 note: 869.4–869.65 MHz allows 10 % duty cycle, 868.0–868.6 MHz only 1 %. Both sides enforce their own limit.

## What the router does with the messages (not only logging)

One PIR detection on the master node produces two messages with the **same `message_id`**:
`ENTRY` (small JSON, sent first) and, minutes later, `IMAGE` (raw JPEG). `events.py` (`EventLinker`) joins
them by `(device_id, message_id)` and appends one line per visit to `<LOG_DIR>/events.jsonl`:

| `status` | Meaning |
|---|---|
| `complete` | ENTRY and IMAGE received; `image_file` is a label `dev<ID>_<msgid>.jpg` (the router stores no pictures) |
| `entry_only` | ENTRY without picture: written at once if the master said `image_expected:false` (previous picture still on air), otherwise after `EVENT_LINK_TIMEOUT_S` |
| `image_only` | IMAGE whose ENTRY never arrived within `EVENT_LINK_TIMEOUT_S` |

The order of arrival does not matter. `events.jsonl` is a local diagnostic log only; the backend does its own
joining on `entrance_id` (= `message_id`). Every ENTRY/TELEMETRY JSON is also appended to `<LOG_DIR>/telemetry.jsonl`.

Battery report (TELEMETRY, sent once a day at the time set in the master's menuconfig):

```json
{"type":"battery","status":"ok","master":{"percent":87,"battery_mv":4012,"adc_mv":1190},"camera":{"percent":73,"battery_mv":7620,"adc_mv":1905}}
{"type":"battery_error","status":"error","master":{"percent":87,"battery_mv":4012,"adc_mv":1190},"camera":{"error":"no_report"}}
```

A level at or below `BATTERY_LOW_PERCENT` and every `"error"` entry is logged as a WARNING.

## Message delivery contract

1. The sender transmits DATA fragments followed by **one END** for the entire message.
2. Every new fragment is stored. Once all fragments arrive, the router checks body length and CRC32 and commits the complete body (today: the `on_message` hook / log; later: SQLite HTTP outbox).
3. **Only END queues feedback.** DATA and radio silence never independently trigger ACK/NACK.
4. After the RX quiet period and airtime allowance, the router sends ACK for a complete message, or NACK containing up to 32 missing indices.
5. On NACK, the sender retransmits the listed DATA and sends END again. Repeat for further batches of missing fragments.
6. If END or feedback is lost, the sender retries END with bounded attempts and an airtime-aware timeout. Duplicate END produces another response.

```text
sender                              border router
  DATA #0 --------------------------> persist
  DATA #1 -- lost
  DATA #2 --------------------------> persist
  END ------------------------------>
       <----------------------------- NACK [1]
  DATA #1 --------------------------> assemble + commit complete body
  END ------------------------------>
       <----------------------------- ACK
                                      HTTP outbox retries independently
```

ACK means local receipt, independent of backend availability. If full-body length/CRC fails, stored fragments for that message are discarded; the next END requests fragments from the beginning using the same message ID. If every DATA was lost, END still creates a NACK starting at index zero.

The sender must stop transmitting while waiting for feedback. Nodes must coordinate access to this single half-duplex radio.

## Wire protocol 1

All numbers are unsigned big endian. Each radio frame has a **22-byte header**, defined by `struct.Struct("!2sBBHIHHII")`:

| Offset | Bytes | Field | Meaning |
|---|---:|---|---|
| 0 | 2 | `magic` | ASCII `BS` |
| 2 | 1 | `version` | `1` |
| 3 | 1 | `kind` | `1` ENTRY, `2` IMAGE, `3` TELEMETRY, `4` ACK, `5` NACK, `6` END, `7` DEMO (raw text, test only) |
| 4 | 2 | `device_id` | Sender identifier |
| 6 | 4 | `message_id` | Identifier unique per device and DATA kind within retention |
| 10 | 2 | `part_index` | Zero-based DATA index; zero for control frames |
| 12 | 2 | `part_count` | Total DATA fragments |
| 14 | 4 | `total_size` | Full application body size, bytes |
| 18 | 4 | `crc32` | Full-body CRC32/ISO-HDLC, equivalent to `zlib.crc32(body)` |

Frame bodies:

- DATA: 1–233 bytes; 200 bytes per fragment is the reference default. ENTRY/TELEMETRY reassemble into UTF-8 JSON objects. IMAGE reassembles into raw JPEG bytes. DEMO is raw UTF-8 text.
- END/ACK: one byte containing the original DATA kind.
- NACK: original DATA kind, then 1–32 ascending, unique `uint16` missing indices.

All frames repeat the same `(device_id, original_kind, message_id, part_count, total_size, crc32)` metadata. Conflicting metadata and conflicting duplicate fragments are rejected. Default receiver limits are **1,000,000 body bytes** and **10,000 fragments** per message.

## Code map

| File | Role |
|---|---|
| `protocol.py` | header, strict decode, frame builders (mirrors `master-node/src/lora/lora_proto.*`) |
| `assembler.py` | fragment store, length/CRC check, ACK/NACK construction (no I/O, injected time) |
| `router.py` | rules: only END queues feedback, RX quiet period, duty-cycle gate |
| `airtime.py` | time-on-air (identical integer math as the C side) and duty cycle |
| `sx1262.py` | SX1262 driver (spidev + libgpiod v2) |
| `events.py` | links ENTRY + IMAGE of one visit by message_id -> `events.jsonl` |
| `storage.py` | forwards every complete message, logs JSON records, feeds the linker, checks battery reports |
| `forwarder.py` | HTTP POSTs to the backend from a worker thread, FIFO, retries with backoff |
| `__main__.py` | radio loop, `--selfcheck` |

## Tests

```bash
make -C master-node/test/host          # host build of the real nRF sender (needs a C compiler)
python -m pytest border-router/tests   # unit tests + C-sender-vs-Python-router over a lossy simulated channel
```

## Next steps

SQLite fragment store + persistent HTTP outbox (the current queue is lost on restart), frame authentication (HMAC).


## Forwarding to the backend

Each complete, CRC-checked message is queued at once and POSTed by one worker thread, in arrival order:

| Message | Request |
|---|---|
| ENTRY | `POST {BACKEND_URL}/entrance/<message_id>` (no body; the backend's receive time is the event time) |
| IMAGE | `POST {BACKEND_URL}/images/<message_id>`, `Content-Type: image/jpeg`, raw JPEG |
| TELEMETRY (battery) | `POST {BACKEND_URL}/telemetry`, `{"id":"dev<ID>-master","battery":87}`, one per node with a `percent` |

`message_id` is sent in decimal. Network errors, timeouts, 5xx, 408 and 429 are retried with backoff (1 s doubling to
60 s); any other 4xx is logged and dropped. Pictures are not stored on the router; ENTRY/TELEMETRY JSON is still
appended to `<LOG_DIR>/telemetry.jsonl` (`telemetry-logs` volume) for diagnostics.
