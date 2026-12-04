"""Links the ENTRY and the IMAGE of one visitor by (device_id, message_id).

The master node sends, for every PIR detection:

    1. ENTRY  (kind 1, small JSON)   message_id = N
    2. IMAGE  (kind 2, raw JPEG)     message_id = N     (minutes later, it is slow)

The assembler keys messages by (device, kind, message_id), so both live side by side.
This module joins them and writes ONE record per visit to <log_dir>/events.jsonl:

    status "complete"    ENTRY and IMAGE both received
    status "entry_only"  ENTRY received, no picture (camera failed / skipped / lost) -
                         written immediately when the ENTRY says image_expected=false,
                         otherwise after `timeout_s` without the IMAGE
    status "image_only"  IMAGE received but its ENTRY never arrived within `timeout_s`

Time is injected (`now`, monotonic seconds) so the logic is testable without sleeping.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("events")

Pair = tuple[int, int]  # (device_id, message_id)


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class EventLinker:
    def __init__(self, log_dir: str | os.PathLike, timeout_s: float = 3600.0,
                 on_event: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.path = Path(log_dir) / "events.jsonl"
        self.timeout_s = timeout_s
        self.on_event = on_event
        self._entries: dict[Pair, tuple[float, str, dict]] = {}   # first seen, wall time, payload
        self._images: dict[Pair, tuple[float, str, str]] = {}     # first seen, wall time, file name
        self._emitted: dict[Pair, float] = {}                     # finished pairs (dedupe)

    # ---- inputs ------------------------------------------------------------
    def on_entry(self, device_id: int, message_id: int, payload: dict, now: float) -> None:
        pair = (device_id, message_id)
        if pair in self._emitted or pair in self._entries:
            log.warning("duplicate ENTRY dev=%d msg=0x%08x ignored", device_id, message_id)
            return
        stamp = _utc()
        if pair in self._images:
            _, img_at, img_file = self._images.pop(pair)
            self._emit(pair, "complete", now, entry=(stamp, payload), image=(img_at, img_file))
        elif payload.get("image_expected") is False:
            self._emit(pair, "entry_only", now, entry=(stamp, payload),
                       note="master did not take a picture (previous one still being sent)")
        else:
            self._entries[pair] = (now, stamp, payload)
            log.info("ENTRY dev=%d msg=0x%08x waiting for its IMAGE", device_id, message_id)

    def on_image(self, device_id: int, message_id: int, file_name: str, now: float) -> None:
        pair = (device_id, message_id)
        if pair in self._emitted or pair in self._images:
            log.warning("duplicate IMAGE dev=%d msg=0x%08x ignored", device_id, message_id)
            return
        stamp = _utc()
        if pair in self._entries:
            _, ent_at, payload = self._entries.pop(pair)
            self._emit(pair, "complete", now, entry=(ent_at, payload), image=(stamp, file_name))
        else:
            self._images[pair] = (now, stamp, file_name)
            log.info("IMAGE dev=%d msg=0x%08x arrived before its ENTRY, waiting", device_id, message_id)

    # ---- timeouts ----------------------------------------------------------
    def poll(self, now: float) -> None:
        """Finish pairs that stayed incomplete for `timeout_s`. Call regularly."""
        for pair, (t, stamp, payload) in list(self._entries.items()):
            if now - t >= self.timeout_s:
                del self._entries[pair]
                self._emit(pair, "entry_only", now, entry=(stamp, payload),
                           note=f"no IMAGE within {self.timeout_s:.0f} s")
        for pair, (t, stamp, file_name) in list(self._images.items()):
            if now - t >= self.timeout_s:
                del self._images[pair]
                self._emit(pair, "image_only", now, image=(stamp, file_name),
                           note=f"no ENTRY within {self.timeout_s:.0f} s")
        # forget old dedupe records
        for pair, t in list(self._emitted.items()):
            if now - t >= 24 * 3600:
                del self._emitted[pair]

    @property
    def pending(self) -> int:
        return len(self._entries) + len(self._images)

    # ---- output ------------------------------------------------------------
    def _emit(self, pair: Pair, status: str, now: float, *, entry: tuple[str, dict] | None = None,
              image: tuple[str, str] | None = None, note: str | None = None) -> None:
        self._emitted[pair] = now
        rec: dict[str, Any] = {
            "type": "event", "status": status, "device_id": pair[0], "message_id": pair[1],
            "entry_received_at": entry[0] if entry else None,
            "entry": entry[1] if entry else None,
            "image_received_at": image[0] if image else None,
            "image_file": image[1] if image else None,
        }
        if note:
            rec["note"] = note
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, separators=(",", ":")) + "\n")
        except OSError as exc:
            log.error("could not write %s: %s", self.path, exc)
        level = logging.INFO if status == "complete" else logging.WARNING
        log.log(level, "EVENT %s  dev=%d msg=0x%08x  image=%s%s", status.upper(), pair[0], pair[1],
                rec["image_file"], f"  ({note})" if note else "")
        if self.on_event:
            self.on_event(rec)
