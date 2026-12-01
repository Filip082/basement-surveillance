"""Interim storage for completed messages (until the HTTP outbox to the backend exists).

  IMAGE      -> <image_dir>/dev<ID>_<msgid>.jpg        (raw JPEG, written atomically)
  ENTRY      -> <log_dir>/telemetry.jsonl  one JSON line per message
  TELEMETRY  -> <log_dir>/telemetry.jsonl
  DEMO       -> nothing (the router already logs it)

In docker-compose the two directories are the `images` and `telemetry-logs` volumes that
the backend mounts too.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from . import protocol as P
from .assembler import Key

log = logging.getLogger("storage")


class Storage:
    def __init__(self, image_dir: str | os.PathLike, log_dir: str | os.PathLike) -> None:
        self.image_dir, self.log_dir = Path(image_dir), Path(log_dir)
        for d in (self.image_dir, self.log_dir):
            d.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def image_name(key: Key) -> str:
        return f"dev{key.device_id}_{key.message_id:08x}.jpg"

    def handle(self, key: Key, body: bytes) -> None:
        """Router callback (called once per complete, CRC-checked message)."""
        try:
            if key.kind is P.Kind.IMAGE:
                self._save_image(key, body)
            elif key.kind in (P.Kind.ENTRY, P.Kind.TELEMETRY):
                self._save_json(key, body)
        except OSError as exc:  # disk full / read-only: the message was ACKed already
            log.error("could not store %s: %s", key, exc)

    def _save_image(self, key: Key, body: bytes) -> None:
        if not (body.startswith(b"\xff\xd8") and body.endswith(b"\xff\xd9")):
            log.warning("%s does not look like a complete JPEG (SOI/EOI markers) - saved anyway", key)
        path = self.image_dir / self.image_name(key)
        tmp = path.with_suffix(".part")
        tmp.write_bytes(body)
        os.replace(tmp, path)
        log.info("IMAGE saved  %s  %d B -> %s", key, len(body), path)

    def _save_json(self, key: Key, body: bytes) -> None:
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            log.error("%s: body is not valid UTF-8 JSON (%s): %r", key, exc, body[:80])
            payload = {"_invalid_json": body.decode("utf-8", "replace")}
        rec = {
            "received_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "device_id": key.device_id,
            "kind": key.kind.name,
            "message_id": key.message_id,
            "payload": payload,
        }
        with open(self.log_dir / "telemetry.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, separators=(",", ":")) + "\n")
        log.info("%s stored  %s  %s", key.kind.name, key, json.dumps(payload, separators=(",", ":")))
