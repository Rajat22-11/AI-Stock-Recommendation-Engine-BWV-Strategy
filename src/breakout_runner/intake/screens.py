"""U-rules: candidate type, post-price filters, ranking and the surveillance state."""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field

from ..client.endpoints import SurveillanceRow
from ..config.models import Config, Surveillance
from ..indicators.weekly import BASE_QUALITY_ORDER, UNKNOWN_BASE, Metrics

Q1 = "Q1"
Q2 = "Q2"
GRADE_ORDER = ("A", "B", "C", "unknown")


@dataclass
class Candidate:
    symbol: str
    screen: str
    grade: str
    row: None = None
    metrics: Metrics | None = None
    atr_pct: float | None = None
    turnover_cr: float | None = None
    dropped: str | None = None
    rank: int | None = None
    flags: set[str] = field(default_factory=set)


def post_filter_reason(c: Candidate, config: Config) -> str | None:
    """U-06 on weekly data. The volume band never appears here: it only lowers conviction."""
    m = c.metrics
    if m is None:
        return None
    pf = config.screens.post_filters
    uni = config.universe
    trigger = c.screen == Q1
    if m.close < uni.min_price:
        return "below minimum price"
    if c.turnover_cr is not None and c.turnover_cr < uni.min_median_turnover_cr:
        return "below minimum turnover"
    cap = pf.max_close_to_sma13_trigger if trigger else pf.max_close_to_sma13_alert
    # An extended breakout is recorded as WAIT by the entry rules, never dropped here.
    if m.sma13 and not m.breakout_close and m.close > cap * m.sma13:
        return "too far above the 13-week SMA"
    atr_cap = pf.max_daily_atr_pct_trigger if trigger else pf.max_daily_atr_pct_alert
    if atr_cap is not None and c.atr_pct is not None and c.atr_pct > atr_cap:
        return "ATR above the screen cap"
    if m.below_high_pct is not None and m.below_high_pct > pf.discard_if_below_52w_high_pct:
        return "pullback, not a breakout"
    return None


def rank_key(c: Candidate) -> tuple:
    """Trigger state, base quality, distance above the 13-week SMA, grade, symbol."""
    quality = c.metrics.base_quality if c.metrics else UNKNOWN_BASE
    dist = c.metrics.dist_sma_pct if c.metrics else None
    return (
        0 if c.screen == Q1 else 1,
        BASE_QUALITY_ORDER.index(quality),
        math.inf if dist is None else dist,
        GRADE_ORDER.index(c.grade),
        c.symbol,
    )


def rank_candidates(candidates: list[Candidate]) -> list[Candidate]:
    ranked = sorted(candidates, key=rank_key)
    for position, candidate in enumerate(ranked, start=1):
        candidate.rank = position
    return ranked


@dataclass(frozen=True)
class SurveillanceState:
    """`known` is False when the list is empty or stale: unknown is not the same as clear."""

    known: bool
    members: dict[str, tuple[str, ...]]
    as_of: str | None = None

    def flags_for(self, symbol: str) -> tuple[str, ...] | None:
        return self.members.get(symbol, ()) if self.known else None


def surveillance_state(
    rows: list[SurveillanceRow], today: dt.date, cfg: Surveillance
) -> SurveillanceState:
    wanted = [r for r in rows if r.framework.lower() in cfg.frameworks]
    if not wanted:
        return SurveillanceState(False, {})
    as_of = max(r.as_of for r in wanted)
    age = (today - dt.date.fromisoformat(as_of[: len("YYYY-MM-DD")])).days
    if age > cfg.max_age_days:
        return SurveillanceState(False, {}, as_of)
    members: dict[str, list[str]] = {}
    for r in wanted:
        members.setdefault(r.symbol, []).append(f"{r.framework}:{r.measure}:{r.stage}")
    return SurveillanceState(True, {s: tuple(sorted(v)) for s, v in members.items()}, as_of)
