"""R-rules: an RS percentile of the weighted 3/6/9/12-month return, as Market Strength rates it."""

from __future__ import annotations

from dataclasses import dataclass

from ..config.models import Rs
from ..data.bars import WeeklyBar

METHOD = "weighted_4_windows"
AVAILABLE = "available"
UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class RsResult:
    rs: float | None
    status: str
    method: str = METHOD
    universe_size: int = 0


def weighted_score(
    m3: float | None, m6: float | None, m9: float | None, m12: float | None, cfg: Rs
) -> float | None:
    if None in (m3, m6, m9, m12):
        return None
    w = cfg.weights
    return w.m3 * m3 + w.m6 * m6 + w.m9 * m9 + w.m12 * m12


def own_score(bars: list[WeeklyBar], t: int, cfg: Rs) -> float | None:
    """I-13: percent returns from weekly closes, matching the heatmap's percent fields."""

    def ret(weeks: int) -> float | None:
        if t - weeks < 0 or not bars[t - weeks].close:
            return None
        return (bars[t].close / bars[t - weeks].close - 1) * 100

    windows = cfg.window_weeks
    returns = (ret(windows.m3), ret(windows.m6), ret(windows.m9), ret(windows.m12))
    return weighted_score(*returns, cfg)


def percentile(candidate: float | None, scores: list[float] | None) -> RsResult:
    """R-03. Missing inputs are `unavailable`, which downstream counts as unknown, not failed."""
    if candidate is None or not scores:
        return RsResult(None, UNAVAILABLE)
    below = sum(1 for s in scores if s < candidate)
    return RsResult(100 * below / len(scores), AVAILABLE, universe_size=len(scores))
