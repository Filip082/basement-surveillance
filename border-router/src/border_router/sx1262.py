"""Minimal SX1262 driver for the Wio-SX1262 on a Raspberry Pi (spidev + libgpiod v2).

Wiring (see README): NSS = SPI0 CE0 (hardware chip select), NRST, BUSY and RF_SW are
plain GPIOs. DIO1 is NOT wired, so reception is detected by polling the IRQ status
register. RF_SW is the module's RX-enable pin (high while receiving); DIO2 drives
the TX side of the RF switch (SetDio2AsRfSwitchCtrl). The TCXO is powered from DIO3.

Sequence follows the SX1261/2 datasheet (rev 2.1) section 14.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from .airtime import Phy, airtime_s
from .config import Config

log = logging.getLogger("sx1262")

# opcodes
GET_STATUS, SET_STANDBY, SET_TX, SET_RX = 0xC0, 0x80, 0x83, 0x82
SET_RF_FREQ, SET_PKT_TYPE, SET_MOD_PARAMS, SET_PKT_PARAMS = 0x86, 0x8A, 0x8B, 0x8C
SET_BUF_BASE, SET_PA_CFG, SET_TX_PARAMS, SET_REGULATOR = 0x8F, 0x95, 0x8E, 0x96
SET_DIO_IRQ, GET_IRQ, CLR_IRQ = 0x08, 0x12, 0x02
SET_DIO2_RFSW, SET_DIO3_TCXO, CALIBRATE, CALIBRATE_IMG = 0x9D, 0x97, 0x89, 0x98
GET_RX_BUF, GET_PKT_STATUS, GET_DEV_ERRORS, CLR_DEV_ERRORS = 0x13, 0x14, 0x17, 0x07
WRITE_REG, READ_REG, WRITE_BUF, READ_BUF = 0x0D, 0x1D, 0x0E, 0x1E

REG_SYNC_WORD, REG_TX_CLAMP, REG_BW500_FIX, REG_RX_GAIN = 0x0740, 0x08D8, 0x0889, 0x08AC

IRQ_TX_DONE, IRQ_RX_DONE, IRQ_HDR_ERR, IRQ_CRC_ERR, IRQ_TIMEOUT = 0x01, 0x02, 0x20, 0x40, 0x200
BW_CODE = {125: 0x04, 250: 0x05, 500: 0x06}
IRQ_VALID_MASK = 0x03FF   # bits 10..15 are reserved: anything else on the bus is noise
GARBAGE_LIMIT = 20


@dataclass
class RxFrame:
    data: bytes
    rssi: float
    snr: float


class RadioError(RuntimeError):
    pass


class SX1262:
    def __init__(self, cfg: Config) -> None:
        import gpiod  # imported lazily so tests/dev machines need neither lib
        import spidev
        from gpiod.line import Direction, Value

        self._cfg, self._phy = cfg, cfg.phy
        self._Value = Value
        self._spi = spidev.SpiDev()
        self._spi.open(cfg.spi_bus, cfg.spi_dev)
        self._spi.max_speed_hz = cfg.spi_hz
        self._spi.mode = 0
        S = gpiod.LineSettings
        self._gpio = gpiod.request_lines(cfg.gpio_chip, consumer="lora-border-router", config={
            cfg.pin_reset: S(direction=Direction.OUTPUT, output_value=Value.ACTIVE),
            cfg.pin_rf_sw: S(direction=Direction.OUTPUT, output_value=Value.INACTIVE),
            cfg.pin_busy: S(direction=Direction.INPUT),
        })
        self._rx_on = False
        self._garbage = 0
        self.busy_works = True   # measured in reset(); if False we use fixed delays instead
        self._init_radio()

    # ---- low level --------------------------------------------------------
    def _wait_busy(self, timeout: float = 1.0) -> None:
        end = time.monotonic() + timeout
        while self._gpio.get_value(self._cfg.pin_busy) == self._Value.ACTIVE:
            if time.monotonic() > end:
                raise RadioError("BUSY stuck high (wiring / power / reset?)")
            time.sleep(0.0002)

    def _cmd(self, opcode: int, args: bytes = b"", read: int = 0) -> bytes:
        """Send opcode+args; if read>0 also clock out `read` bytes and return them."""
        if not self.busy_works:
            time.sleep(0.003)   # BUSY unusable: give the chip time instead
        self._wait_busy()
        out = self._spi.xfer2([opcode, *args, *([0] * read)])
        return bytes(out[1 + len(args):]) if read else b""

    def _write_reg(self, addr: int, data: bytes) -> None:
        self._cmd(WRITE_REG, bytes([addr >> 8, addr & 0xFF]) + data)

    def _read_reg(self, addr: int, n: int = 1) -> bytes:
        # opcode, addr(2), NOP(status) then data
        return self._cmd(READ_REG, bytes([addr >> 8, addr & 0xFF, 0]), n)[:n]

    def _rf_sw(self, rx: bool) -> None:
        self._gpio.set_value(self._cfg.pin_rf_sw, self._Value.ACTIVE if rx else self._Value.INACTIVE)

    # ---- init ------------------------------------------------------------
    def reset(self) -> None:
        pin = self._cfg.pin_reset
        self._gpio.set_value(pin, self._Value.INACTIVE)
        time.sleep(0.01)
        self._gpio.set_value(pin, self._Value.ACTIVE)
        # After a reset the chip holds BUSY high for a few ms: proves the BUSY wire works.
        t0, seen = time.monotonic(), False
        while time.monotonic() - t0 < 0.1:
            if self._gpio.get_value(self._cfg.pin_busy) == self._Value.ACTIVE:
                seen = True
            elif seen:
                break
        self.busy_works = seen
        if not seen:
            log.warning("BUSY never went high after reset: the BUSY wire (Wio BUSY -> Pi pin 16 / GPIO%d) "
                        "is not connected or wrong. Continuing with fixed delays; fix the wire for "
                        "reliable operation.", self._cfg.pin_busy)
        time.sleep(0.02)
        self._wait_busy(2.0)

    def _init_radio(self) -> None:
        c, phy = self._cfg, self._phy
        # Order mirrors RadioLib's begin(), which is known to start this module's TCXO:
        # TCXO first, calibrate, and only THEN the DC-DC regulator.
        self.reset()
        self._spi.xfer2([0x00])                                       # NOP: wake-up after reset
        self._wait_busy(2.0)
        self._cmd(SET_STANDBY, b"\x00")                               # STDBY_RC
        self._cmd(GET_DEV_ERRORS, b"\x00", 2)
        if c.tcxo_code is not None:
            ticks = int(c.tcxo_delay_ms * 64)                         # unit = 15.625 us
            self._cmd(SET_DIO3_TCXO, bytes([c.tcxo_code, (ticks >> 16) & 0xFF, (ticks >> 8) & 0xFF, ticks & 0xFF]))
        self._cmd(SET_BUF_BASE, b"\x00\x00")
        self._cmd(SET_PKT_TYPE, b"\x01")                              # LoRa
        self._cmd(0x93, b"\x20")                                      # fallback mode = STDBY_RC
        self._cmd(0x88, bytes([0x03, 0x16, 0x0A, 0x00, 0x00, 0x00, 0x00]))  # SetCadParams
        self._cmd(CLR_IRQ, b"\x43\xFF")
        self._cmd(SET_DIO_IRQ, b"\x00" * 8)
        self._cmd(CALIBRATE, b"\x7F")
        time.sleep(0.005)
        self._wait_busy(2.0)
        err = self.device_errors()
        if err & 0x20:
            log.warning("clock did not start during calibration (device errors 0x%04x)", err)
        self._cmd(CLR_DEV_ERRORS, b"\x00\x00")
        self._cmd(SET_REGULATOR, b"\x01" if c.regulator == "dcdc" else b"\x00")
        self._probe()
        err = self.device_errors()
        if err:
            log.warning("radio device errors after init: 0x%04x", err)
        self._cmd(SET_DIO2_RFSW, b"\x01")
        self._cmd(SET_PKT_TYPE, b"\x01")                              # LoRa
        self._set_frequency(c.frequency_hz)
        self._cmd(SET_PA_CFG, bytes([0x04, 0x07, 0x00, 0x01]))        # +22 dBm capable PA
        self._cmd(SET_TX_PARAMS, bytes([c.tx_power_dbm & 0xFF, 0x04]))  # 200 us ramp
        self._write_reg(REG_TX_CLAMP, bytes([self._read_reg(REG_TX_CLAMP)[0] | 0x1E]))  # errata 15.2
        ldro = 1 if phy.low_data_rate_optimize else 0
        self._cmd(SET_MOD_PARAMS, bytes([phy.sf, BW_CODE[phy.bw_khz], phy.cr, ldro]))
        bw = self._read_reg(REG_BW500_FIX)[0]
        self._write_reg(REG_BW500_FIX, bytes([(bw & 0xFB) if phy.bw_khz == 500 else (bw | 0x04)]))
        self._write_reg(REG_SYNC_WORD, bytes([c.sync_word >> 8, c.sync_word & 0xFF]))
        self._write_reg(REG_RX_GAIN, b"\x96")                         # RX boosted gain
        self._expect_reg(REG_SYNC_WORD, c.sync_word, "sync word")
        self._set_packet_params(255)
        mask = IRQ_TX_DONE | IRQ_RX_DONE | IRQ_HDR_ERR | IRQ_CRC_ERR | IRQ_TIMEOUT
        self._cmd(SET_DIO_IRQ, bytes([mask >> 8, mask & 0xFF]) + b"\x00" * 6)
        log.info("SX1262 ready: %.3f MHz SF%d BW%d CR4/%d %d dBm sync 0x%04x",
                 c.frequency_hz / 1e6, phy.sf, phy.bw_khz, phy.cr + 4, c.tx_power_dbm, c.sync_word)

    def _set_frequency(self, hz: int) -> None:
        if 863_000_000 <= hz <= 870_000_000:
            img = b"\xD7\xDB"
        elif 902_000_000 <= hz <= 928_000_000:
            img = b"\xE1\xE9"
        elif 430_000_000 <= hz <= 440_000_000:
            img = b"\x6B\x6F"
        else:
            img = None
        if img:
            self._cmd(CALIBRATE_IMG, img)
        reg = (hz << 25) // 32_000_000
        self._cmd(SET_RF_FREQ, reg.to_bytes(4, "big"))

    def _set_packet_params(self, payload_len: int) -> None:
        p = self._phy.preamble
        self._cmd(SET_PKT_PARAMS, bytes([p >> 8, p & 0xFF, 0x00, payload_len, 0x01, 0x00]))
        # explicit header, CRC on, standard IQ

    # ---- wiring checks ----------------------------------------------------
    WIRING_HELP = ("SPI is not talking to the SX1262. Check: SPI enabled (/dev/spidev0.0), "
                   "MOSI/MISO not swapped, NSS on pin 24 (CE0), SCK on pin 23, VCC 3.3 V on pin 1, "
                   "GND, antenna, firm contacts.")

    def _expect_reg(self, addr: int, value: int, what: str) -> None:
        got = int.from_bytes(self._read_reg(addr, 2), "big")
        if got != value:
            raise RadioError(f"{what} read back 0x{got:04x}, expected 0x{value:04x}. {self.WIRING_HELP}")

    def _probe(self) -> None:
        """Write/read back test patterns: proves MOSI, MISO, SCK and NSS all work."""
        for pattern in (0xA55A, 0x5AA5, 0x1234):
            self._write_reg(REG_SYNC_WORD, pattern.to_bytes(2, "big"))
            self._expect_reg(REG_SYNC_WORD, pattern, "test register")

    def selfcheck(self) -> dict:
        raw = self._spi.xfer2([GET_STATUS, 0])
        res = {"getstatus_raw": [hex(b) for b in raw],
               "busy": int(self._gpio.get_value(self._cfg.pin_busy) == self._Value.ACTIVE)}
        try:
            self._probe()
            self._write_reg(REG_SYNC_WORD, self._cfg.sync_word.to_bytes(2, "big"))
            self._expect_reg(REG_SYNC_WORD, self._cfg.sync_word, "sync word")
            res["sync_ok"] = True
        except RadioError as exc:
            res["sync_ok"] = False
            res["error"] = str(exc)
        return res

    def device_errors(self) -> int:
        """OpError flags: bit5 XOSC_START_ERR (TCXO!), bit6 PLL_LOCK, bit4 IMG_CALIB, ..."""
        return int.from_bytes(self._cmd(GET_DEV_ERRORS, b"\x00", 2), "big")

    def _raw(self, opcode: int, n: int) -> list[str]:
        self._wait_busy()
        return [f"{b:02x}" for b in self._spi.xfer2([opcode, *([0] * n)])]

    def diag(self) -> list[str]:
        """Raw look at the chip: status / IRQ / device errors, in standby and in RX."""
        def snap(tag: str) -> str:
            return (f"{tag:<10} GetStatus={self._raw(GET_STATUS, 1)} GetIrq={self._raw(GET_IRQ, 3)} "
                    f"GetDeviceErrors={self._raw(GET_DEV_ERRORS, 3)} "
                    f"BUSY={getattr(v := self._gpio.get_value(self._cfg.pin_busy), 'name', v)}")
        def regs() -> str:
            sync = int.from_bytes(self._read_reg(REG_SYNC_WORD, 2), "big")
            tx_clamp = self._read_reg(REG_TX_CLAMP, 1)[0]
            bw_fix = self._read_reg(REG_BW500_FIX, 1)[0]
            rx_gain = self._read_reg(REG_RX_GAIN, 1)[0]
            return (f"Registers sync=0x{sync:04x} tx_clamp=0x{tx_clamp:02x} "
                    f"bw_fix=0x{bw_fix:02x} rx_gain=0x{rx_gain:02x}")

        out = [f"BUSY wire works (went high after reset): {self.busy_works}",
               snap("standby"),
               regs()]
        self._enter_rx()
        time.sleep(0.1)
        out += [snap(f"RX #{i}") for i in range(3)]
        out.append("(status byte: bits6:4 = chip mode, 2=STBY_RC 3=STBY_XOSC 5=RX; "
                   "device errors bit5 (0x20) = TCXO/XOSC failed to start)")
        return out

    def rx_check(self) -> str:
        """One-line verdict: does SetRx reach RX mode with a running clock?"""
        self._enter_rx()
        time.sleep(0.1)
        st = self._cmd(GET_STATUS, b"", 1)[0]
        err = self.device_errors()
        ok = ((st >> 4) & 7) == 5 and not err & 0x20
        return f"{'RX OK' if ok else 'RX FAILED'}  status=0x{st:02x} (mode {(st >> 4) & 7}) device_errors=0x{err:04x}"

    def _clear_irq(self) -> None:
        self._cmd(CLR_IRQ, b"\xFF\xFF")

    def _irq(self) -> int:
        return int.from_bytes(self._cmd(GET_IRQ, b"\x00", 2), "big")

    def _enter_rx(self) -> None:
        self._cmd(SET_STANDBY, b"\x00")
        mask = IRQ_TX_DONE | IRQ_RX_DONE | IRQ_HDR_ERR | IRQ_CRC_ERR | IRQ_TIMEOUT
        self._cmd(SET_DIO_IRQ, bytes([mask >> 8, mask & 0xFF]) + b"\x00" * 6)
        self._set_packet_params(255)
        self._clear_irq()
        self._cmd(0xA0, b"\x00")                                      # LoRa symbol timeout = 0
        self._rf_sw(True)
        self._cmd(SET_RX, b"\xFF\xFF\xFF")  # continuous
        self._rx_on = True
        time.sleep(0.03)    # TCXO/XOSC start-up before we look at the status
        mode = (self._cmd(GET_STATUS, b"", 1)[0] >> 4) & 7
        if mode != 5:
            err = self.device_errors()
            log.warning("radio is not in RX after SetRx (chip mode %d, device errors 0x%04x%s)",
                        mode, err, " = TCXO/XOSC start failure" if err & 0x20 else "")

    def receive(self, timeout: float) -> RxFrame | None:
        """Wait up to `timeout` seconds for one frame (CRC-failed frames are dropped)."""
        if not self._rx_on:
            self._enter_rx()
        end = time.monotonic() + timeout
        while True:
            irq = self._irq()
            if irq & ~IRQ_VALID_MASK:
                self._garbage += 1
                if self._garbage >= GARBAGE_LIMIT:
                    raise RadioError(f"IRQ register reads 0x{irq:04x} (invalid). {self.WIRING_HELP}")
                time.sleep(0.01)
                if time.monotonic() >= end:
                    return None
                continue
            self._garbage = 0
            if irq & (IRQ_RX_DONE | IRQ_CRC_ERR | IRQ_HDR_ERR):
                self._clear_irq()
                if irq & (IRQ_CRC_ERR | IRQ_HDR_ERR) or not irq & IRQ_RX_DONE:
                    log.info("radio: frame dropped by PHY (irq 0x%03x, payload CRC/header error)", irq)
                    return None
                buf = self._cmd(GET_RX_BUF, b"\x00", 2)
                length, start = buf[0], buf[1]
                self._wait_busy()
                raw = self._spi.xfer2([READ_BUF, start, 0, *([0] * length)])
                st = self._cmd(GET_PKT_STATUS, b"\x00", 3)
                rssi = -st[0] / 2
                snr = (st[1] - 256 if st[1] > 127 else st[1]) / 4
                return RxFrame(bytes(raw[3:3 + length]), rssi, snr)
            if time.monotonic() >= end:
                return None
            time.sleep(0.004)

    def transmit(self, data: bytes) -> float:
        """Blocking transmit; returns the measured on-air duration in seconds."""
        if not 1 <= len(data) <= 255:
            raise ValueError("LoRa payload must be 1..255 bytes")
        self._cmd(SET_STANDBY, b"\x00")
        self._rf_sw(False)
        self._rx_on = False
        self._set_packet_params(len(data))
        self._wait_busy()
        self._spi.xfer2([WRITE_BUF, 0, *data])
        self._clear_irq()
        t0 = time.monotonic()
        self._cmd(SET_TX, b"\x00\x00\x00")
        deadline = t0 + airtime_s(self._phy, len(data)) * 2 + 1.0
        while not self._irq() & (IRQ_TX_DONE | IRQ_TIMEOUT):
            if time.monotonic() > deadline:
                raise RadioError("TX did not finish")
            time.sleep(0.002)
        self._clear_irq()
        self._cmd(SET_STANDBY, b"\x00")
        return time.monotonic() - t0

    def close(self) -> None:
        try:
            self._cmd(SET_STANDBY, b"\x00")
            self._rf_sw(False)
        finally:
            self._spi.close()
            self._gpio.release()
