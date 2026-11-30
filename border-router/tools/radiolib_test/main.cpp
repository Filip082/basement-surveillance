// RadioLib control test for the Wio-SX1262 on a Raspberry Pi (independent of border_router/*.py).
//
//   rl_test <tcxo: 1.6|1.7|1.8|none> [ldo] [listen_seconds]
//
// 1. begin()            - RadioLib's own init; -706/-707 = clock (TCXO/XTAL) failed to start
// 2. startReceive()     - then reads the chip status: mode 5 = RX, device errors 0x20 = clock failure
// 3. listen             - prints every frame heard (works with the nRF "Hello world" demo)
#define RADIOLIB_GODMODE 1   // lets us read getStatus()/getDeviceErrors()
#include <RadioLib.h>
#include "hal/RPi/PiHal.h"

#include <cstdio>
#include <cstring>
#include <cstdlib>

// BCM numbers, same wiring as the README. NSS = kernel-driven CE0 (so RADIOLIB_NC here),
// DIO1 is not wired (RADIOLIB_NC) -> we poll IRQ flags instead of using an interrupt.
static const uint32_t PIN_RST = 22, PIN_BUSY = 23, PIN_RXEN = 24;

PiHal* hal = new PiHal(0, 1000000);   // SPI channel 0 (/dev/spidev0.0), 1 MHz
SX1262 radio = new Module(hal, RADIOLIB_NC, RADIOLIB_NC, PIN_RST, PIN_BUSY);

int main(int argc, char** argv) {
  const char* tcxo = argc > 1 ? argv[1] : "1.8";
  bool ldo = argc > 2 && !strcmp(argv[2], "ldo");
  int listen_s = argc > 3 ? atoi(argv[3]) : 0;

  if(!strcmp(tcxo, "none"))      radio.tcxoVoltage = RadioLibTCXOVoltage_t::VoltageNone;
  else if(!strcmp(tcxo, "1.6"))  radio.tcxoVoltage = RadioLibTCXOVoltage_t::Voltage1V6;
  else if(!strcmp(tcxo, "1.7"))  radio.tcxoVoltage = RadioLibTCXOVoltage_t::Voltage1V7;
  else                           radio.tcxoVoltage = RadioLibTCXOVoltage_t::Voltage1V8;
  radio.useRegulatorLDO = ldo;

  // RF switch: RF_SW pad = RX enable (high in RX); DIO2 drives the TX side
  radio.getMod()->setRfSwitchPins(PIN_RXEN, RADIOLIB_NC);

  ConfigLoRa_t cfg;
  cfg.frequency = 869525000;
  cfg.bandwidth = 125000;
  cfg.spreadingFactor = 9;
  cfg.codingRate = 5;
  cfg.syncWord = 0x12;       // RadioLib "private" = 0x1424 on SX126x, same as border_router/nRF default
  cfg.power = 14;
  cfg.preambleLength = 8;

  printf("[rl_test] tcxo=%s regulator=%s ... ", tcxo, ldo ? "LDO" : "DC-DC");
  int state = radio.begin(cfg);
  printf("begin() -> %d%s\n", state,
         state == RADIOLIB_ERR_NONE ? " (OK)" :
         (state == RADIOLIB_ERR_SPI_CMD_FAILED || state == RADIOLIB_ERR_SPI_CMD_INVALID) ?
         " (clock failed to start / SPI command failed)" : "");
  if(state != RADIOLIB_ERR_NONE) {
    printf("[rl_test] RESULT: FAILED in begin()\n");
    return 1;
  }
  radio.setDio2AsRfSwitch(true);

  state = radio.startReceive();
  hal->delay(100);
  uint8_t st = radio.getStatus();
  uint16_t err = radio.getDeviceErrors();
  int mode = (st >> 4) & 7;
  printf("[rl_test] startReceive() -> %d, chip status 0x%02x (mode %d), device errors 0x%04x\n",
         state, st, mode, err);
  if(mode != 5 || (err & 0x20)) {
    printf("[rl_test] RESULT: FAILED - radio not in RX%s\n", (err & 0x20) ? " (clock failure)" : "");
    return 2;
  }
  printf("[rl_test] RESULT: OK - radio is in RX mode\n");

  for(int t = 0; t < listen_s * 20; t++) {
    hal->delay(50);
    if(radio.getIrqFlags() & RADIOLIB_SX126X_IRQ_RX_DONE) {
      uint8_t buf[256];
      size_t n = radio.getPacketLength();
      int rs = radio.readData(buf, n);
      printf("[rl_test] RX %zu bytes (state %d) rssi %.0f dBm snr %.1f dB: ", n, rs, radio.getRSSI(), radio.getSNR());
      for(size_t i = 0; i < n; i++) printf("%02x", buf[i]);
      printf("  ascii: ");
      for(size_t i = 0; i < n; i++) putchar(buf[i] >= 32 && buf[i] < 127 ? buf[i] : '.');
      printf("\n");
      radio.startReceive();
    }
  }
  return 0;
}
