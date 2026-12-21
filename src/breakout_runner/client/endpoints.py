"""Row types shared by the source clients and the code that reads them."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PriceBar:
    date: str
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    raw_close: float | None
    volume: int | None


@dataclass(frozen=True)
class SurveillanceRow:
    symbol: str
    framework: str
    measure: str
    stage: int | None
    as_of: str
    first_seen: str


@dataclass(frozen=True)
class PledgeRow:
    symbol: str
    quarter_end: str
    promoter_pledged_pct: float | None
