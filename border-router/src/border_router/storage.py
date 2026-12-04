"""Handles completed messages: forwards them to the backend and keeps a local JSON log.

  IMAGE      -> forwarded to the backend only (the router stores no pictures)
  ENTRY      -> forwarded + <log_dir>/telemetry.jsonl  one JSON line per message
  TELEMETRY  -> forwarded + <log_dir>/telemetry.jsonl
  DEMO       -> nothing (the router already logs it)

Forwarding goes through Forwarder (forwarder.py), which sends from its own thread.
ENTRY and IMAGE of one visit share a message_id; EventLinker (events.py) joins them into
one diagnostic record in <log_dir>/events.jsonl. Battery reports are checked: a low level
or a reading problem is logged as a WARNING.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from . import protocol as P
from .assembler import Key
from .events import EventLinker
from .forwarder import Forwarder, Request

log = logging.getLogger("storage")


class Storage:
    def __init__(self, log_dir: str | os.PathLike, forwarder: Forwarder | None = None,
                 link_timeout_s: float = 3600.0, battery_low_percent: int = 20,
                 clock=time.monotonic) -> None:
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.forwarder = forwarder
        self.linker = EventLinker(self.log_dir, link_timeout_s)
        self.battery_low_percent = battery_low_percent
        self._clock = clock

    def poll(self) -> None:
        """Call regularly from the main loop: closes ENTRYs whose IMAGE never came."""
        self.linker.poll(self._clock())

    @staticmethod
    def image_name(key: Key) -> str:
        """Label of a picture in logs / events.jsonl (no file is written)."""
        return f"dev{key.device_id}_{key.message_id:08x}.jpg"

    def _forward(self, req: Request) -> None:
        if self.forwarder is not None:
            self.forwarder.submit(req)

    def handle(self, key: Key, body: bytes) -> None:
        """Router callback (called once per complete, CRC-checked message)."""
        try:
            if key.kind is P.Kind.IMAGE:
                self._forward_image(key, body)
            elif key.kind in (P.Kind.ENTRY, P.Kind.TELEMETRY):
                self._save_json(key, body)
        except OSError as exc:  # disk full / read-only: the message was ACKed already
            log.error("could not store %s: %s", key, exc)

    def _forward_image(self, key: Key, body: bytes) -> None:
        if not (body.startswith(b"\xff\xd8") and body.endswith(b"\xff\xd9")):
            log.warning("%s does not look like a complete JPEG (SOI/EOI markers) - forwarded anyway", key)
        name = self.image_name(key)
        log.info("IMAGE received  %s  %d B -> forwarding", key, len(body))
        self._forward(Request(f"/images/{key.message_id}", body, "image/jpeg", name))
        self.linker.on_image(key.device_id, key.message_id, name, self._clock())

    def _save_json(self, key: Key, body: bytes) -> None:
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            log.error("%s: body is not valid UTF-8 JSON (%s): %r", key, exc, body[:80])
            payload = {"_invalid_json": body.decode("utf-8", "replace")}
        if key.kind is P.Kind.ENTRY:
            self._forward(Request(f"/entrance/{key.message_id}", label=f"ENTRY {key}"))
        rec = {
            "received_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "device_id": key.device_id,
            "kind": key.kind.name,
            "message_id": key.message_id,
            "payload": payload,
        }
        try:
            with open(self.log_dir / "telemetry.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, separators=(",", ":")) + "\n")
        except OSError as exc:  # local log only; forwarding must still happen
            log.error("could not write telemetry.jsonl: %s", exc)
        log.info("%s stored  %s  %s", key.kind.name, key, json.dumps(payload, separators=(",", ":")))
        if key.kind is P.Kind.ENTRY and isinstance(payload, dict):
            self.linker.on_entry(key.device_id, key.message_id, payload, self._clock())
        elif key.kind is P.Kind.TELEMETRY and isinstance(payload, dict):
            self._check_battery(key, payload)

    def _check_battery(self, key: Key, payload: dict) -> None:
        """Battery report = {"type":"battery"|"battery_error","master":{..},"camera":{..}}."""
        if payload.get("type") not in ("battery", "battery_error"):
            return
        for node in ("master", "camera"):
            info = payload.get(node)
            if not isinstance(info, dict):
                continue
            if "error" in info:
                log.warning("BATTERY dev=%d %s: reading problem (%s)", key.device_id, node, info["error"])
            elif isinstance(info.get("percent"), int):
                if 0 <= info["percent"] <= 100:
                    data = json.dumps({"id": f"dev{key.device_id}-{node}", "battery": info["percent"]})
                    self._forward(Request("/telemetry", data.encode(), "application/json",
                                          f"BATTERY dev={key.device_id} {node}"))
                lvl = logging.WARNING if info["percent"] <= self.battery_low_percent else logging.INFO
                log.log(lvl, "BATTERY dev=%d %s: %d %% (%s mV)%s", key.device_id, node, info["percent"],
                        info.get("battery_mv"), "  LOW" if lvl == logging.WARNING else "")
