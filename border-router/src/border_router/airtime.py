"""LoRa time-on-air and duty-cycle bookkeeping.

The integer arithmetic is identical to lora_airtime_us() in lora_proto.c.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Phy:
    sf: int = 9
    bw_khz: int = 125
    cr: int = 1          # 1..4 = 4/5..4/8
    preamble: int = 8

    @property
    def low_data_rate_optimize(self) -> bool:
        return (1 << self.sf) > 16 * self.bw_khz  # symbol longer than 16 ms


def airtime_us(phy: Phy, frame_len: int) -> int:
    """Time on air in microseconds (explicit header, payload CRC on)."""
    tsym = (1 << phy.sf) * 1000 // phy.bw_khz
    de = 1 if phy.low_data_rate_optimize else 0
    pre = tsym * (4 * phy.preamble + 17) // 4
    num = 8 * frame_len - 4 * phy.sf + 28 + 16
    den = 4 * (phy.sf - 2 * de)
    n = -(-num // den) * (phy.cr + 4) if num > 0 else 0
    return pre + (n + 8) * tsym


def airtime_s(phy: Phy, frame_len: int) -> float:
    return airtime_us(phy, frame_len) / 1e6


class DutyCycle:
    """After transmitting for t seconds, stay silent for t * (100/percent - 1)."""

    def __init__(self, percent: float) -> None:
        if not 0 < percent <= 100:
            raise ValueError("duty cycle percent must be in (0, 100]")
        self.percent = percent
        self._allowed_at = 0.0

    def ready_at(self) -> float:
        return self._allowed_at

    def record(self, start: float, airtime: float) -> None:
        self._allowed_at = start + airtime + airtime * (100.0 / self.percent - 1.0)
