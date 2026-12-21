"""The whole eligible NSE universe, narrowed in two cheap steps before any paid call.

Step 1 keeps names whose last close sits near NSE's own 52-week high (read from the daily
archive, so it costs nothing), plus every name with a corporate action in the window, because
the archive's high is unadjusted for those. Step 2 builds weekly bars for the survivors and
labels each one a trigger (the week closed above the pivot) or an alert (just below it).
Fundamental filters run only on the labelled names, after the price test.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field

from ..client.nse import DailyBar, MarketCap
from ..config.models import Config, Rs
from ..indicators.rs import weighted_score
from ..indicators.weekly import Metrics
from .screens import Q1, Q2

PERCENT = 100


@dataclass
class UniverseReport:
    """What the run records about coverage."""

    eligible: int = 0
    near_high: int = 0
    evaluated: int = 0
    failed: list[str] = field(default_factory=list)
    corporate_action: list[str] = field(default_factory=list)

    @property
    def coverage(self) -> float | None:
        return self.evaluated / self.near_high if self.near_high else None


def eligible_symbols(mcaps: Mapping[str, MarketCap], config: Config) -> list[str]:
    """Series EQ or BE above the minimum market cap, minus the configured non-equity names."""
    uni = config.universe
    excluded = set(uni.exclude_symbols)
    return sorted(
        symbol
        for symbol, cap in mcaps.items()
        if cap.series in uni.series
        and cap.mcap_cr >= uni.min_market_cap_cr
        and symbol not in excluded
    )


def _below_high_pct(bar: DailyBar) -> float | None:
    if not bar.hi_52_wk:
        return None
    return (bar.hi_52_wk - bar.close) / bar.hi_52_wk * PERCENT


def near_high_names(
    latest: Iterable[DailyBar],
    eligible: Collection[str],
    adjusted: Collection[str],
    config: Config,
) -> list[str]:
    """Names to load history for. A missing 52-week high keeps the name: unknown is not far."""
    limit = config.screens.post_filters.discard_if_below_52w_high_pct
    wanted = set(eligible)
    keep = set(adjusted) & wanted
    for bar in latest:
        if bar.symbol not in wanted:
            continue
        below = _below_high_pct(bar)
        if below is None or below <= limit:
            keep.add(bar.symbol)
    return sorted(keep)


def label(metrics: Metrics, config: Config) -> str | None:
    """Q1 for a close above the pivot, Q2 when within the alert distance below it.

    A close in a week not yet complete is still a trigger candidate: the entry rules record it
    as provisional and the late sweep confirms it."""
    if metrics.pivot is None:
        return None
    if metrics.breakout_close:
        return Q1
    below = (metrics.pivot - metrics.close) / metrics.pivot * PERCENT
    if not metrics.breakout_close and 0 <= below <= config.setup.alert_max_below_pivot_pct:
        return Q2
    return None


def rs_scores(anchors: Mapping[str, tuple[float | None, ...]], cfg: Rs) -> list[float]:
    """Weighted return of every name from (close now, 13, 26, 39 and 52 weeks ago), as percent.

    Names with a missing anchor are left out, as the old heatmap did for null windows.
    """
    scores = []
    for anchor in anchors.values():
        if not all(anchor):
            continue
        now, *before = anchor
        m3, m6, m9, m12 = ((now / b - 1) * PERCENT for b in before)
        score = weighted_score(m3, m6, m9, m12, cfg)
        if score is not None:
            scores.append(score)
    return scores
