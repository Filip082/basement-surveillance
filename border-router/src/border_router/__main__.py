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
                    help="test TCXO settings and log raw chip status, IRQ and device-error responses, then exit")
    args = ap.parse_args(argv)

    cfg = Config.from_env()
    logging.basicConfig(level=cfg.log_level, stream=sys.stdout,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    from .sx1262 import SX1262  # needs spidev + gpiod

    from .sx1262 import RadioError
    if args.diag:
        import dataclasses
        variants = [
            ("1.8", 2, 5),
            ("1.7", 1, 20),
            ("2.2", 3, 20),
            ("2.4", 4, 20),
            ("2.7", 5, 20),
            ("3.0", 6, 20),
            ("3.3", 7, 20),
            ("none (crystal)", None, 0),
        ]
        for name, code, delay in variants:
            c = dataclasses.replace(cfg, tcxo_code=code, tcxo_delay_ms=delay, regulator="dcdc")
            try:
                r = SX1262(c)
                log.info("TCXO %-15s delay %3d ms -> %s", name, delay, r.rx_check())
                for line in r.diag():
                    log.info("TCXO %-15s %s", name, line)
                r.close()
            except Exception as exc:  # noqa: BLE001 - diagnostic tool
                log.error("TCXO %s delay %d ms -> failed: %s", name, delay, exc)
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

    router = Router(cfg.rx_quiet_s,
                    DutyCycle(cfg.duty_percent) if cfg.duty_percent < 100 else None,
                    cfg.limits)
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
        log.info("stopped; %d message(s) received OK", router.messages_ok)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
