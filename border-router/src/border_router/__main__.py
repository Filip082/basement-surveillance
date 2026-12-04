"""Entry point: python -m border_router [--selfcheck]"""
from __future__ import annotations

import argparse
import os
import logging
import signal
import sys
import time

from .airtime import DutyCycle, airtime_s
from .config import Config
from .router import Router

log = logging.getLogger("router")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="border_router")
    ap.add_argument("--selfcheck", action="store_true",
                    help="initialise the radio, print status/sync word and exit (wiring test)")
    ap.add_argument("--diag", action="store_true",
                    help="dump raw chip status in standby and RX for DC-DC/LDO and two SPI speeds, then exit")
    args = ap.parse_args(argv)

    cfg = Config.from_env()
    logging.basicConfig(level=cfg.log_level, stream=sys.stdout,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    from .sx1262 import SX1262  # needs spidev + gpiod

    from .sx1262 import RadioError
    if args.diag:
        import dataclasses
        variants = [("1.8", 2, 21.5, "ldo"), ("1.8", 2, 21.5, "dcdc"), ("1.8", 2, 5, "ldo")]
        for name, code, delay, reg in variants:
            c = dataclasses.replace(cfg, tcxo_code=code, tcxo_delay_ms=delay, regulator=reg)
            try:
                r = SX1262(c)
                log.info("TCXO %s delay %4.1f ms %s -> %s", name, delay, reg, r.rx_check())
                r.close()
            except Exception as exc:  # noqa: BLE001 - diagnostic tool
                log.error("TCXO %s delay %.1f ms %s -> failed: %s", name, delay, reg, exc)
        log.info("Current config: LORA_TCXO_VOLTAGE=%s LORA_TCXO_DELAY_MS=%s",
                 os.environ.get("LORA_TCXO_VOLTAGE", "1.8"), cfg.tcxo_delay_ms)
        return 0
    try:
        radio = SX1262(cfg)
    except RadioError as exc:
        log.error("radio init failed: %s", exc)
        if args.selfcheck:
            return 1
        time.sleep(10)   # avoid a tight restart loop under `restart: unless-stopped`
        return 1
    if args.selfcheck:
        res = radio.selfcheck()
        log.info("selfcheck: %s", res)
        radio.close()
        return 0 if res["sync_ok"] else 1

    from .forwarder import Forwarder
    from .storage import Storage
    forwarder = Forwarder(cfg.backend_url, timeout_s=cfg.http_timeout_s)
    forwarder.start()
    store = Storage(os.environ.get("LOG_DIR", "/data/logs"), forwarder,
                    cfg.event_link_timeout_s, cfg.battery_low_percent)
    router = Router(cfg.rx_quiet_s,
                    DutyCycle(cfg.duty_percent) if cfg.duty_percent < 100 else None,
                    cfg.limits, on_message=store.handle)
    stop = False

    def _stop(*_: object) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    log.info("border router listening (rx quiet %.0f ms, duty %.0f %%, 255 B frame = %.0f ms)",
             cfg.rx_quiet_s * 1000, cfg.duty_percent, airtime_s(cfg.phy, 255) * 1000)
    try:
        while not stop:
            nxt = router.next_tx_time()
            wait = 0.1 if nxt is None else max(0.0, min(0.1, nxt - time.monotonic()))
            frame = radio.receive(wait)
            if frame:
                router.on_receive(frame.data, time.monotonic(), frame.rssi, frame.snr)
            store.poll()
            out = router.next_tx(time.monotonic())
            if out:
                t0 = time.monotonic()
                dur = radio.transmit(out)
                router.on_transmitted(t0, dur)
    except RadioError as exc:
        log.error("radio failure: %s", exc)
        return 1
    finally:
        radio.close()
        forwarder.stop()
        log.info("stopped; %d message(s) received OK, %d forwarded, %d dropped",
                 router.messages_ok, forwarder.sent, forwarder.dropped)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
