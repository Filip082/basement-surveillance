"""Independent receive test with the LoRaRF library (no code from our driver).

Run on the Pi host (not in Docker), see README.md in this folder.
usage: python3 rx_test.py [tcxo_volt 1.8] [seconds 60]
Matches the nRF demo: 869.525 MHz, SF9, BW125, CR4/5, explicit header, CRC on,
private sync word 0x1424 (what Zephyr uses with public_network=false).
"""
import sys
import time

from LoRaRF import SX126x

volt = {"1.6": "DIO3_OUTPUT_1_6", "1.7": "DIO3_OUTPUT_1_7", "1.8": "DIO3_OUTPUT_1_8"}[
    sys.argv[1] if len(sys.argv) > 1 else "1.8"]
secs = float(sys.argv[2]) if len(sys.argv) > 2 else 60

BUS, CS = 0, 0
RESET, BUSY, IRQ, TXEN, RXEN = 22, 23, -1, -1, 24   # BCM numbers; DIO1 not wired, TX switch is DIO2

lora = SX126x()
print("begin ...")
if not lora.begin(BUS, CS, RESET, BUSY, IRQ, TXEN, RXEN):
    raise SystemExit("begin() FAILED: SPI/pins not working (check wiring, SPI enabled)")
print("begin OK")
lora.setDio2RfSwitch(True)
lora.setDio3TcxoCtrl(getattr(lora, volt), lora.TCXO_DELAY_10)
lora.setFrequency(869525000)
lora.setRxGain(lora.RX_GAIN_BOOSTED)
lora.setLoRaModulation(9, 125000, 5)
lora.setLoRaPacket(lora.HEADER_EXPLICIT, 8, 255, True)
lora.setSyncWord(0x1424)
print(f"listening {secs:.0f} s (TCXO {volt}) - the nRF should be sending 'Hello world' ...")

end = time.time() + secs
n = 0
while time.time() < end:
    lora.request(lora.RX_CONTINUOUS)
    lora.wait(1000)           # ms timeout
    if lora.available() > 0:
        data = bytes(lora.read() for _ in range(lora.available()))
        n += 1
        print(f"#{n} {len(data)} B {data!r} RSSI {lora.packetRssi():.1f} dBm SNR {lora.snr():.1f} dB "
              f"status {lora.status()}")
print(f"done: {n} packet(s)")
