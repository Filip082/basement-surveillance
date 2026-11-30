"""Router core: frame in -> log/assemble -> (later) ACK/NACK frame out.

Rules from the delivery contract:
  * DATA never triggers feedback; only END queues one.
  * Feedback is sent after an RX quiet period (nobody is still talking) and after
    the duty-cycle allowance, built from the state at send time.
  * A duplicate END simply queues another response.
Time is injected, so the same code runs on the radio and in simulations.
"""
from __future__ import annotations

import logging
from collections import OrderedDict
from typing import Callable

from . import protocol as P
from .airtime import DutyCycle
from .assembler import Assembler, DataResult, Key, Limits

log = logging.getLogger("router")


class Router:
    def __init__(self, rx_quiet_s: float = 0.25, duty: DutyCycle | None = None,
                 limits: Limits = Limits(),
                 on_message: Callable[[Key, bytes], None] | None = None) -> None:
        self.rx_quiet_s = rx_quiet_s
        self.duty = duty
        self._user_cb = on_message
        self.asm = Assembler(self._complete, limits)
        self._pending: OrderedDict[Key, None] = OrderedDict()
        self._last_rx = float("-inf")
        self.messages_ok = 0
        self._done: list[tuple[Key, bytes]] = []

    # ---- completed message ------------------------------------------------
    def _complete(self, key: Key, body: bytes) -> None:
        self._done.append((key, body))

    def _deliver(self, key: Key, body: bytes) -> None:
        self.messages_ok += 1
        if key.kind is P.Kind.DEMO:
            shown = body.decode("utf-8", "replace")
            log.info("MESSAGE OK   %s  %d B  crc32 OK  text=%r", key, len(body), shown)
        else:
            log.info("MESSAGE OK   %s  %d B  crc32 OK  (forwarding not implemented in demo)",
                     key, len(body))
        if self._user_cb:
            self._user_cb(key, body)

    # ---- receive path ---------------------------------------------------------
    def on_receive(self, raw: bytes, now: float, rssi: float | None = None,
                   snr: float | None = None) -> None:
        sig = "" if rssi is None else f" rssi={rssi:.0f}dBm snr={snr:.1f}dB"
        try:
            frame = P.decode(raw)
        except P.ProtocolError as exc:
            log.info("RX ignored (%s), %d B %s%s", exc, len(raw), raw[:12].hex(), sig)
            return
        self._last_rx = now
        h = frame.header

        if h.kind in P.DATA_KINDS:
            res, info = self.asm.on_data(frame, now)
            key = self.asm.key_of(frame)
            log.info("RX DATA  %s frag %d/%d len=%d%s -> %s: %s", key, h.part_index + 1,
                     h.part_count, len(frame.body), sig, res.value, info)
            if res is DataResult.CRC_FAILED:
                log.warning("CRC BAD     %s  %s", key, info)
            done, self._done = self._done, []
            for k, b in done:   # after the RX line, before any ACK can be queued
                self._deliver(k, b)
        elif h.kind is P.Kind.END:
            key, info = self.asm.on_end(frame, now)
            if key is None:
                log.warning("RX END rejected: %s%s", info, sig)
                return
            log.info("RX END   %s (%s)%s -> feedback queued", key, info, sig)
            self._pending[key] = None  # coalesce repeated ENDs that wait for the same slot
        else:
            log.info("RX %s from another node, ignored%s", h.kind.name, sig)

    # ---- transmit path --------------------------------------------------------
    def next_tx_time(self) -> float | None:
        """Earliest time a pending feedback may go out (None if nothing pending)."""
        if not self._pending:
            return None
        t = self._last_rx + self.rx_quiet_s
        if self.duty:
            t = max(t, self.duty.ready_at())
        return t

    def next_tx(self, now: float) -> bytes | None:
        t = self.next_tx_time()
        if t is None or now < t:
            return None
        key, _ = self._pending.popitem(last=False)
        fb = self.asm.feedback(key)
        if fb is None:
            return None
        raw, what = fb
        log.info("TX %s  %s", what, key)
        return raw

    def on_transmitted(self, start: float, airtime: float) -> None:
        if self.duty:
            self.duty.record(start, airtime)
