"""SX1262 driver against a fake SPI/GPIO: checks command bytes and RX/TX handling.
(Not a substitute for a test on the real module - see README 'First bring-up'.)"""
import sys
import types

import pytest

from border_router.config import Config


class FakeSpi:
    def __init__(self):
        self.log, self.regs, self.rx_irq, self.rx_payload = [], {0x08D8: 0, 0x0889: 0}, 0, b""
        self.mode = 2

    def open(self, *a): pass
    def close(self): pass

    def xfer2(self, data):
        data = list(data)
        self.log.append(data)
        op, out = data[0], [0] * len(data)
        if op == 0x0D:                                  # WriteRegister
            addr = (data[1] << 8) | data[2]
            for i, b in enumerate(data[3:]):
                self.regs[addr + i] = b
        elif op == 0x1D:                                # ReadRegister: data starts at index 4
            addr = (data[1] << 8) | data[2]
            for i in range(len(data) - 4):
                out[4 + i] = self.regs.get(addr + i, 0)
        elif op == 0xC0:                                # GetStatus: mode in bits 6:4
            self.mode = 5 if any(c[0] == 0x82 for c in self.log) else 2
            out[1] = self.mode << 4
        elif op == 0x12:                                # GetIrqStatus
            irq = self.rx_irq | (0x01 if self.tx_started else 0)
            out[2], out[3] = irq >> 8, irq & 0xFF
        elif op == 0x13:                                # GetRxBufferStatus
            out[2], out[3] = len(self.rx_payload), 0
        elif op == 0x1E:                                # ReadBuffer: data at index 3
            out[3:3 + len(self.rx_payload)] = list(self.rx_payload)
        elif op == 0x14:                                # GetPacketStatus
            out[2], out[3], out[4] = 120, 0x28, 110     # rssi -60, snr +10
        return out

    tx_started = property(lambda self: any(c[0] == 0x83 for c in self.log))


class DeadSpi(FakeSpi):
    """MISO returns noise, like a missing/loose wire."""
    def xfer2(self, data):
        self.log.append(list(data))
        return [0xB1] * len(data)


def make_radio(monkeypatch, spi, busy_high=True):
    spidev = types.ModuleType("spidev")
    spidev.SpiDev = lambda: spi
    gpiod = types.ModuleType("gpiod")
    line = types.ModuleType("gpiod.line")
    line.Direction = types.SimpleNamespace(OUTPUT=1, INPUT=0)
    line.Value = types.SimpleNamespace(ACTIVE=1, INACTIVE=0)
    sets = []

    class Req:
        def set_value(self, pin, v): sets.append((pin, v))
        def __init__(self): self.n = 0
        def get_value(self, pin):                       # BUSY: high for the first reads (after reset)
            self.n += 1
            return 1 if (busy_high and self.n < 5) else 0
        def release(self): pass

    gpiod.LineSettings = lambda **kw: kw
    gpiod.request_lines = lambda *a, **kw: Req()
    gpiod.line = line
    for name, mod in {"spidev": spidev, "gpiod": gpiod, "gpiod.line": line}.items():
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.delitem(sys.modules, "border_router.sx1262", raising=False)
    from border_router.sx1262 import SX1262
    r = SX1262(Config.from_env())
    r._test = (spi, sets)
    return r


@pytest.fixture
def radio(monkeypatch):
    return make_radio(monkeypatch, FakeSpi())


def test_dead_bus_is_detected_at_startup(monkeypatch):
    with pytest.raises(RuntimeError, match="MOSI/MISO"):     # RadioError subclasses RuntimeError
        make_radio(monkeypatch, DeadSpi())


def test_garbage_irq_raises_instead_of_spinning(radio):
    spi, _ = radio._test
    spi.rx_irq = 0xB1B1
    with pytest.raises(RuntimeError, match="invalid"):
        radio.receive(5.0)


def find(spi, op):
    return [c for c in spi.log if c[0] == op]


def test_init_programs_frequency_modulation_sync(radio):
    spi, _ = radio._test
    assert find(spi, 0x86)[-1][1:] == list(((869_525_000 << 25) // 32_000_000).to_bytes(4, "big"))
    assert find(spi, 0x8B)[-1][1:] == [9, 0x04, 1, 0]            # SF9, BW125, CR4/5, no LDRO
    assert (spi.regs[0x0740], spi.regs[0x0741]) == (0x14, 0x24)  # private sync word
    assert find(spi, 0x9D)[-1][1:] == [1]                         # DIO2 = RF switch
    assert find(spi, 0x97)[-1][1:] == [2, 0, 1, 0x40]             # TCXO 1.8 V, 5 ms
    assert find(spi, 0x98)[-1][1:] == [0xD7, 0xDB]                # image calibration 863-870
    assert radio.selfcheck()["sync_ok"]


def test_receive_parses_frame_and_signal(radio):
    spi, sets = radio._test
    spi.rx_irq, spi.rx_payload = 0x02, b"BS-hello"
    f = radio.receive(0.1)
    assert f.data == b"BS-hello" and f.rssi == -60 and f.snr == 10.0
    assert (24, 1) in sets                                        # RF_SW high for RX


def test_phy_crc_error_drops_frame(radio):
    spi, _ = radio._test
    spi.rx_irq = 0x02 | 0x40
    assert radio.receive(0.05) is None


def test_transmit_writes_buffer_and_switches_rf(radio):
    spi, sets = radio._test
    radio.transmit(b"\x01\x02\x03")
    assert find(spi, 0x0E)[-1] == [0x0E, 0, 1, 2, 3]
    assert find(spi, 0x8C)[-1][4] == 3                            # payload length in packet params
    assert sets[-1][0] == 24 and (24, 0) in sets                  # RF_SW low for TX


def test_diag_runs(radio):
    spi, _ = radio._test
    lines = radio.diag()
    assert any("GetDeviceErrors" in l for l in lines) and "chip mode" in lines[-1]
    assert any("Registers sync=0x1424" in l for l in lines)


def test_working_busy_is_detected(radio):
    assert radio.busy_works is True


def test_missing_busy_wire_is_detected_and_tolerated(monkeypatch):
    r = make_radio(monkeypatch, FakeSpi(), busy_high=False)
    assert r.busy_works is False and r.selfcheck()["sync_ok"]


def test_no_tcxo_mode_skips_dio3(monkeypatch):
    monkeypatch.setenv("LORA_TCXO_VOLTAGE", "none")
    r = make_radio(monkeypatch, FakeSpi())
    assert not find(r._test[0], 0x97)


def test_tcxo_delay_encoding(monkeypatch):
    monkeypatch.setenv("LORA_TCXO_VOLTAGE", "1.7")
    monkeypatch.setenv("LORA_TCXO_DELAY_MS", "20")
    r = make_radio(monkeypatch, FakeSpi())
    assert find(r._test[0], 0x97)[-1][1:] == [1, 0, 0x05, 0x00]   # 20 ms = 1280 ticks


def test_rx_check_reports_ok(radio):
    assert radio.rx_check().startswith("RX OK")


def test_diag_command_logs_raw_snapshots(monkeypatch, caplog):
    from border_router import __main__ as entry
    import importlib
    driver = importlib.import_module("border_router.sx1262")

    class DiagnosticRadio:
        def __init__(self, cfg):
            pass

        def rx_check(self):
            return "RX FAILED"

        def diag(self):
            return ["standby raw snapshot", "RX raw snapshot"]

        def close(self):
            pass

    monkeypatch.setattr(driver, "SX1262", DiagnosticRadio)
    caplog.set_level("INFO", logger="router")

    assert entry.main(["--diag"]) == 0
    assert "standby raw snapshot" in caplog.text
    assert "RX raw snapshot" in caplog.text
