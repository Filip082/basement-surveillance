"""Wire protocol 1: frame header, encoding and strict decoding.

Mirrors master-node/src/lora/lora_proto.h. All numbers are big endian.
"""
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from enum import IntEnum

MAGIC = b"BS"
VERSION = 1
HEADER = struct.Struct("!2sBBHIHHII")
HEADER_LEN = HEADER.size
assert HEADER_LEN == 22

MAX_FRAME = 255
MAX_BODY = MAX_FRAME - HEADER_LEN  # 233
MAX_NACK_INDICES = 32
MAX_PARTS_FIELD = 0xFFFF


class Kind(IntEnum):
    ENTRY = 1
    IMAGE = 2
    TELEMETRY = 3
    ACK = 4
    NACK = 5
    END = 6
    DEMO = 7  # raw UTF-8 text for radio tests; logged, never forwarded


DATA_KINDS = frozenset({Kind.ENTRY, Kind.IMAGE, Kind.TELEMETRY, Kind.DEMO})


class ProtocolError(ValueError):
    """Frame is not a valid protocol-1 frame."""


def crc32(body: bytes) -> int:
    return zlib.crc32(body) & 0xFFFFFFFF


@dataclass(frozen=True)
class Header:
    kind: Kind
    device_id: int
    message_id: int
    part_index: int
    part_count: int
    total_size: int
    crc32: int


@dataclass(frozen=True)
class Frame:
    header: Header
    body: bytes

    # --- helpers for control frames -------------------------------------
    @property
    def data_kind(self) -> Kind:
        """Original DATA kind carried by END / ACK / NACK (or the kind of DATA)."""
        if self.header.kind in DATA_KINDS:
            return self.header.kind
        return Kind(self.body[0])

    @property
    def nack_indices(self) -> list[int]:
        raw = self.body[1:]
        return list(struct.unpack(f"!{len(raw) // 2}H", raw))


def _kind(value: int) -> Kind:
    try:
        return Kind(value)
    except ValueError:
        raise ProtocolError(f"unknown kind {value}") from None


def decode(raw: bytes) -> Frame:
    if len(raw) < HEADER_LEN:
        raise ProtocolError(f"too short ({len(raw)} B)")
    if len(raw) > MAX_FRAME:
        raise ProtocolError(f"too long ({len(raw)} B)")
    magic, version, kind, dev, msg, idx, count, size, crc = HEADER.unpack_from(raw)
    if magic != MAGIC:
        raise ProtocolError("bad magic")
    if version != VERSION:
        raise ProtocolError(f"unsupported version {version}")
    kind = _kind(kind)
    body = bytes(raw[HEADER_LEN:])
    if count < 1:
        raise ProtocolError("part_count is zero")
    if kind in DATA_KINDS:
        if not 1 <= len(body) <= MAX_BODY:
            raise ProtocolError(f"DATA body length {len(body)} outside 1..{MAX_BODY}")
        if idx >= count:
            raise ProtocolError(f"part_index {idx} >= part_count {count}")
    else:
        if idx != 0:
            raise ProtocolError("control frame with non-zero part_index")
        if not body or body[0] not in {int(k) for k in DATA_KINDS}:
            raise ProtocolError("control frame without valid original kind")
        if kind in (Kind.END, Kind.ACK):
            if len(body) != 1:
                raise ProtocolError(f"{kind.name} body must be 1 byte")
        else:  # NACK
            n, rest = divmod(len(body) - 1, 2)
            if rest or not 1 <= n <= MAX_NACK_INDICES:
                raise ProtocolError("bad NACK length")
            idxs = struct.unpack(f"!{n}H", body[1:])
            if any(b <= a for a, b in zip(idxs, idxs[1:])):
                raise ProtocolError("NACK indices not strictly ascending")
            if idxs[-1] >= count:
                raise ProtocolError("NACK index >= part_count")
    return Frame(Header(kind, dev, msg, idx, count, size, crc), body)


def encode(frame: Frame) -> bytes:
    h = frame.header
    raw = HEADER.pack(MAGIC, VERSION, int(h.kind), h.device_id, h.message_id,
                      h.part_index, h.part_count, h.total_size, h.crc32) + frame.body
    if len(raw) > MAX_FRAME:
        raise ProtocolError("frame exceeds 255 bytes")
    return raw


def _ctl(kind: Kind, like: Header, body: bytes) -> Frame:
    return Frame(Header(kind, like.device_id, like.message_id, 0, like.part_count,
                        like.total_size, like.crc32), body)


def data_frame(kind: Kind, device_id: int, message_id: int, index: int, count: int,
               total_size: int, crc: int, body: bytes) -> bytes:
    return encode(Frame(Header(kind, device_id, message_id, index, count, total_size, crc), body))


def end_frame(like: Header, data_kind: Kind) -> bytes:
    return encode(_ctl(Kind.END, like, bytes([data_kind])))


def ack_frame(like: Header, data_kind: Kind) -> bytes:
    return encode(_ctl(Kind.ACK, like, bytes([data_kind])))


def nack_frame(like: Header, data_kind: Kind, missing: list[int]) -> bytes:
    if not 1 <= len(missing) <= MAX_NACK_INDICES:
        raise ProtocolError("NACK needs 1..32 indices")
    return encode(_ctl(Kind.NACK, like,
                       bytes([data_kind]) + struct.pack(f"!{len(missing)}H", *missing)))
