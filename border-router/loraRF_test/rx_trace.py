"""Same as rx_test.py, but logs every SPI transfer LoRaRF makes (bytes out -> bytes in)
during begin + configuration + the first request(). Run like rx_test.py:
    python3 rx_trace.py > trace.txt 2>&1
then send trace.txt."""
import sys
import time

import spidev

t0 = time.monotonic()
_RealSpi = spidev.SpiDev
_fmt = lambda v: " ".join(f"{b:02x}" for b in v) if isinstance(v, (list, tuple, bytes, bytearray)) else repr(v)


class TracingSpi:
    """spidev.SpiDev is a C type (cannot be patched): wrap it and log every transfer."""

    def __init__(self, *a, **k):
        object.__setattr__(self, "_s", _RealSpi(*a, **k))

    def __getattr__(self, name):
        attr = getattr(self._s, name)
        if name in ("xfer", "xfer2", "xfer3", "writebytes", "writebytes2", "readbytes", "open"):
            def f(*a, **k):
                out = _fmt(list(a[0])) if a and isinstance(a[0], (list, tuple, bytes, bytearray)) else (repr(a[0]) if a else "")
                r = attr(*a, **k)
                print(f"[{(time.monotonic() - t0) * 1000:9.1f} ms] {name:11s} out={out}  "
                      f"in={_fmt(list(r)) if r is not None else '-'}  (arg after call: "
                      f"{_fmt(list(a[0])) if a and isinstance(a[0], (list, tuple)) else '-'})")
                return r
            return f
        return attr

    def __setattr__(self, name, value):
        if name in ("max_speed_hz", "mode", "bits_per_word", "cshigh", "lsbfirst"):
            print(f"[spi set] {name} = {value}")
        setattr(self._s, name, value)


spidev.SpiDev = TracingSpi

from LoRaRF import SX126x  # noqa: E402

lora = SX126x()
print("== begin")
ok = lora.begin(0, 0, 22, 23, -1, -1, 24)
print("begin ->", ok, "| spi speed:", "see [spi set] lines",
      "mode:", "see [spi set] lines")
print("== config")
lora.setDio2RfSwitch(True)
lora.setDio3TcxoCtrl(lora.DIO3_OUTPUT_1_8, lora.TCXO_DELAY_10)
lora.setFrequency(869525000)
lora.setRxGain(lora.RX_GAIN_BOOSTED)
lora.setLoRaModulation(9, 125000, 5)
lora.setLoRaPacket(lora.HEADER_EXPLICIT, 8, 255, True)
lora.setSyncWord(0x1424)
print("== request")
lora.request(lora.RX_CONTINUOUS)
time.sleep(0.2)
print("== done")
sys.exit(0)
