"""Configuration from environment variables (see .env / docker-compose.yml).

LoRa settings MUST equal the firmware's CONFIG_APP_LORA_* values.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from .airtime import Phy
from .assembler import Limits


# DIO3 TCXO supply voltages (SetDio3AsTCXOCtrl). 'none' = module has a crystal, not a TCXO.
TCXO_CODES = {"none": None, "1.6": 0, "1.7": 1, "1.8": 2, "2.2": 3, "2.4": 4, "2.7": 5, "3.0": 6, "3.3": 7}


def _int(name: str, default: int) -> int:
    return int(str(os.environ.get(name, default)), 0)


def _float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


@dataclass(frozen=True)
class Config:
    # radio / modulation
    frequency_hz: int
    sf: int
    bw_khz: int
    cr: int                 # 5..8  (4/5..4/8)
    preamble: int
    tx_power_dbm: int
    sync_word: int          # 0x1424 private, 0x3444 public
    regulator: str          # "dcdc" | "ldo"
    tcxo_code: int | None   # DIO3 TCXO voltage code (2 = 1.8 V); None = crystal, no TCXO
    tcxo_delay_ms: float
    # router behaviour
    duty_percent: float
    rx_quiet_s: float
    limits: Limits
    # hardware (Raspberry Pi 4B, Wio-SX1262 wiring from the README)
    spi_bus: int
    spi_dev: int
    spi_hz: int
    gpio_chip: str
    pin_reset: int
    pin_busy: int
    pin_rf_sw: int
    log_level: str
    event_link_timeout_s: float   # ENTRY without IMAGE (or vice versa) is closed after this
    battery_low_percent: int
    backend_url: str              # e.g. http://backend:8000 (compose service name)
    http_timeout_s: float

    @property
    def phy(self) -> Phy:
        return Phy(self.sf, self.bw_khz, self.cr - 4, self.preamble)

    @classmethod
    def from_env(cls) -> "Config":
        cfg = cls(
            frequency_hz=_int("LORA_FREQUENCY_HZ", 869_525_000),
            sf=_int("LORA_SF", 7),
            bw_khz=_int("LORA_BW_KHZ", 250),
            cr=_int("LORA_CR", 5),
            preamble=_int("LORA_PREAMBLE", 8),
            tx_power_dbm=_int("LORA_TX_POWER_DBM", 14),
            sync_word=_int("LORA_SYNC_WORD", 0x1424),
            regulator=os.environ.get("LORA_REGULATOR", "ldo").lower(),
            tcxo_code=TCXO_CODES[os.environ.get("LORA_TCXO_VOLTAGE", "1.8").lower()],
            tcxo_delay_ms=_float("LORA_TCXO_DELAY_MS", 21.5),
            duty_percent=_float("LORA_DUTY_PERCENT", 10),
            rx_quiet_s=_int("ROUTER_RX_QUIET_MS", 250) / 1000,
            limits=Limits(max_body_bytes=_int("MAX_BODY_BYTES", 1_000_000),
                          max_parts=_int("MAX_PARTS", 10_000)),
            spi_bus=_int("SPI_BUS", 0),
            spi_dev=_int("SPI_DEVICE", 0),
            spi_hz=_int("SPI_HZ", 1_000_000),
            gpio_chip=os.environ.get("GPIO_CHIP", "/dev/gpiochip0"),
            pin_reset=_int("PIN_RESET", 22),
            pin_busy=_int("PIN_BUSY", 23),
            pin_rf_sw=_int("PIN_RF_SW", 24),
            log_level=os.environ.get("LOG_LEVEL", "INFO").upper(),
            event_link_timeout_s=_float("EVENT_LINK_TIMEOUT_S", 3600),
            battery_low_percent=_int("BATTERY_LOW_PERCENT", 20),
            backend_url=os.environ.get("BACKEND_URL", "http://backend:8000"),
            http_timeout_s=_float("HTTP_TIMEOUT_S", 15),
        )
        if cfg.bw_khz not in (125, 250, 500) or not 7 <= cfg.sf <= 12 or not 5 <= cfg.cr <= 8:
            raise ValueError("LORA_BW_KHZ must be 125/250/500, LORA_SF 7..12, LORA_CR 5..8")
        return cfg
