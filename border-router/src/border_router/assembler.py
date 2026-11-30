"""Fragment reassembly, validation and feedback construction.

Pure logic, no I/O and no clock of its own (time is passed in), so it can be
driven by the real radio loop or by a simulated channel in tests.

Persistence: the contract asks for durable receipt. Here "committed" means the
`on_complete` callback returned; plug SQLite/HTTP outbox in there later. Fragments
are only kept in RAM for now.
"""
from __future__ import annotations

import enum
import logging
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable, NamedTuple

from . import protocol as P

log = logging.getLogger("router.assembler")


class Key(NamedTuple):
    device_id: int
    kind: P.Kind
    message_id: int

    def __str__(self) -> str:
        return f"dev={self.device_id} kind={self.kind.name} msg=0x{self.message_id:08x}"


class Meta(NamedTuple):
    part_count: int
    total_size: int
    crc32: int


@dataclass(frozen=True)
class Limits:
    max_body_bytes: int = 1_000_000
    max_parts: int = 10_000
    retention_s: float = 24 * 3600
    max_records: int = 4096


class DataResult(enum.Enum):
    STORED = "stored"
    DUPLICATE = "duplicate"
    COMPLETE = "complete"
    CRC_FAILED = "crc_failed"
    REJECTED = "rejected"


@dataclass
class _Record:
    meta: Meta
    touched: float
    frags: dict[int, bytes] = field(default_factory=dict)
    complete: bool = False
    failures: int = 0


OnComplete = Callable[[Key, bytes], None]


class Assembler:
    def __init__(self, on_complete: OnComplete, limits: Limits = Limits()) -> None:
        self._on_complete = on_complete
        self.limits = limits
        self._records: OrderedDict[Key, _Record] = OrderedDict()

    # ------------------------------------------------------------------
    @staticmethod
    def key_of(frame: P.Frame) -> Key:
        h = frame.header
        return Key(h.device_id, frame.data_kind, h.message_id)

    def _check_meta(self, key: Key, h: P.Header, now: float) -> tuple[_Record | None, str | None]:
        """Find or create the record for key; return (record, rejection reason)."""
        meta = Meta(h.part_count, h.total_size, h.crc32)
        lim = self.limits
        if meta.part_count > lim.max_parts or meta.total_size > lim.max_body_bytes:
            return None, (f"over receiver limits ({meta.part_count} parts, "
                          f"{meta.total_size} B; max {lim.max_parts}/{lim.max_body_bytes})")
        if meta.total_size < meta.part_count or meta.total_size > meta.part_count * P.MAX_BODY:
            return None, f"impossible size {meta.total_size} B for {meta.part_count} part(s)"
        rec = self._records.get(key)
        if rec is None:
            self._expire(now)
            rec = _Record(meta, now)
            self._records[key] = rec
            while len(self._records) > lim.max_records:
                old, _ = self._records.popitem(last=False)
                log.warning("record table full, evicted %s", old)
        elif rec.meta != meta:
            return None, f"metadata conflicts with stored message ({rec.meta} vs {meta})"
        rec.touched = now
        self._records.move_to_end(key)
        return rec, None

    def _expire(self, now: float) -> None:
        cutoff = now - self.limits.retention_s
        while self._records:
            key, rec = next(iter(self._records.items()))
            if rec.touched >= cutoff:
                break
            del self._records[key]

    # ------------------------------------------------------------------
    def on_data(self, frame: P.Frame, now: float) -> tuple[DataResult, str]:
        h, key = frame.header, self.key_of(frame)
        rec, why = self._check_meta(key, h, now)
        if rec is None:
            return DataResult.REJECTED, why or ""
        if rec.complete:
            return DataResult.DUPLICATE, "message already complete"
        old = rec.frags.get(h.part_index)
        if old is not None:
            if old != frame.body:
                return DataResult.REJECTED, f"fragment #{h.part_index} conflicts with stored copy"
            return DataResult.DUPLICATE, f"fragment #{h.part_index} already stored"
        rec.frags[h.part_index] = frame.body
        if len(rec.frags) < rec.meta.part_count:
            return DataResult.STORED, f"{len(rec.frags)}/{rec.meta.part_count} fragments"

        body = b"".join(rec.frags[i] for i in range(rec.meta.part_count))
        got_crc = P.crc32(body)
        if len(body) != rec.meta.total_size or got_crc != rec.meta.crc32:
            rec.frags.clear()
            rec.failures += 1
            return DataResult.CRC_FAILED, (
                f"length {len(body)}/{rec.meta.total_size} B, crc32 0x{got_crc:08x} "
                f"!= 0x{rec.meta.crc32:08x}; fragments discarded")
        rec.complete = True
        rec.frags.clear()
        self._on_complete(key, body)
        return DataResult.COMPLETE, f"{len(body)} B, crc32 0x{got_crc:08x} OK"

    def on_end(self, frame: P.Frame, now: float) -> tuple[Key | None, str]:
        """Validate an END. Returns the key to answer, or None + reason if it is rejected."""
        key = self.key_of(frame)
        rec, why = self._check_meta(key, frame.header, now)
        if rec is None:
            return None, why or ""
        return key, "complete" if rec.complete else f"{len(rec.frags)}/{rec.meta.part_count} fragments held"

    def feedback(self, key: Key) -> tuple[bytes, str] | None:
        """Build the ACK/NACK for key from the state *at send time*."""
        rec = self._records.get(key)
        if rec is None:
            return None
        like = P.Header(P.Kind.END, key.device_id, key.message_id, 0, *rec.meta)
        if rec.complete:
            return P.ack_frame(like, key.kind), "ACK"
        missing = [i for i in range(rec.meta.part_count) if i not in rec.frags]
        batch = missing[:P.MAX_NACK_INDICES]
        return (P.nack_frame(like, key.kind, batch),
                f"NACK {len(missing)} missing, listing {batch[:8]}{'...' if len(batch) > 8 else ''}")
