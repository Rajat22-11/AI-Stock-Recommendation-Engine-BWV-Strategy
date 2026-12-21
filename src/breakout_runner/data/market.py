"""Everything the orchestrator needs from the outside, behind one seam.

`MarketData` is what a run asks for; `ArchiveMarket` answers it from the exchange archive, the
stored daily bars, MCapital and Vigil. Tests give the orchestrator a fake of the same shape.
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..client.endpoints import PriceBar
from ..client.http import ApiError, ServiceUnavailable
from ..client.mcapital import McapitalClient
from ..client.nse import DailyBar, NseArchive, SourceFormatError
from ..client.vigil import VigilClient
from ..config.models import Config
from ..intake.screens import SurveillanceState, surveillance_state
from ..intake.universe import eligible_symbols, near_high_names, rs_scores
from ..rules.fundamental_gate import FundamentalSnapshot
from ..writer.bars_store import BarsStore
from .adjust import rescale_volumes
from .archive_sync import corporate_action_names, sync_bars
from .calendar import TradingCalendar

logger = logging.getLogger(__name__)

UNADJUSTED_GAP = "corporate action, history unadjusted"
UNSCALED_GAP = "corporate action, volumes not rescaled"
SOURCE_ERRORS = (ApiError, ServiceUnavailable)


@dataclass
class Prepared:
    notes: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class SymbolBars:
    bars: list[PriceBar]
    gaps: tuple[str, ...] = ()


@dataclass(frozen=True)
class Facts:
    fundamentals: FundamentalSnapshot | None
    pledge_pct: float | None


class MarketData(Protocol):
    def prepare(self, today: dt.date) -> Prepared: ...
    def eligible(self, today: dt.date) -> list[str] | None: ...
    def near_high(self, eligible: Collection[str], today: dt.date) -> list[str]: ...
    def bars(self, symbol: str, today: dt.date) -> SymbolBars | None: ...
    def rs_scores(self, today: dt.date) -> list[float] | None: ...
    def facts(self, symbols: Collection[str]) -> dict[str, Facts]: ...
    def surveillance(self, today: dt.date) -> SurveillanceState | None: ...
    def new_highs(self, today: dt.date) -> list[str]: ...
    def usage(self) -> dict[str, Any]: ...


def to_price_bars(bars: list[DailyBar]) -> list[PriceBar]:
    return [
        PriceBar(b.day.isoformat(), b.open, b.high, b.low, b.close, b.close, b.volume) for b in bars
    ]


class ArchiveMarket:
    def __init__(
        self,
        config: Config,
        calendar: TradingCalendar,
        nse: NseArchive,
        store: BarsStore,
        mcapital: McapitalClient,
        vigil: VigilClient,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._sleep = sleep
        self._config = config
        self._calendar = calendar
        self._nse = nse
        self._store = store
        self._mcapital = mcapital
        self._vigil = vigil
        self._adjusted: dict[str, list[tuple[dt.date, str]]] = {}
        self._days_fetched = 0

    def _window_start(self, today: dt.date) -> dt.date:
        return today - dt.timedelta(days=self._config.data.lookback_calendar_days)

    def stored_series(self) -> set[str]:
        """Only the series the scan can use are kept: the rest would fill a free database."""
        return set(self._config.universe.series) | set(self._config.rs.series)

    def prepare(self, today: dt.date) -> Prepared:
        """Fetch the sessions the store is missing, then learn which names had an action."""
        out = Prepared()
        report = sync_bars(
            self._nse,
            self._store,
            self._calendar,
            today,
            self._config.data,
            self._config.sources.nse,
            series=self.stored_series(),
            sleep=self._sleep,
        )
        self._store.prune(self._window_start(today))
        self._days_fetched = len(report.fetched_days)
        out.notes.append(f"Archive days fetched: {len(report.fetched_days)}, rows {report.rows}")
        for error in report.errors:
            out.problems.append(f"archive {error}")
        # Today's file may not be out yet; any other missing session is a hole in the history.
        behind = [d for d in report.still_missing if d != today]
        if behind:
            out.problems.append(f"archive days still missing: {len(behind)}, oldest {behind[0]}")
        flagged = self._store.flagged_bars(self._window_start(today), today)
        self._adjusted = corporate_action_names(
            flagged, self._window_start(today), self._config.data
        )
        return out

    def eligible(self, today: dt.date) -> list[str] | None:
        try:
            found = self._nse.market_caps(today)
        except SOURCE_ERRORS + (SourceFormatError,):
            return None
        return None if found is None else eligible_symbols(found[1], self._config)

    def near_high(self, eligible: Collection[str], today: dt.date) -> list[str]:
        return near_high_names(
            self._store.latest_bars(today), eligible, set(self._adjusted), self._config
        )

    def bars(self, symbol: str, today: dt.date) -> SymbolBars | None:
        start = self._window_start(today)
        raw = self._store.history([symbol], start, today).get(symbol)
        if not raw:
            return None
        if symbol not in self._adjusted:
            return SymbolBars(to_price_bars(raw))
        adjusted = self._mcapital.price_history(symbol, start)
        if adjusted is None:
            return SymbolBars(to_price_bars(raw), (UNADJUSTED_GAP,))
        adjusted = [bar for bar in adjusted if bar.date <= today.isoformat()]
        scaled, unmatched = rescale_volumes(adjusted, raw)
        return SymbolBars(scaled, (UNSCALED_GAP,) if unmatched else ())

    def rs_scores(self, today: dt.date) -> list[float] | None:
        """Ranked against every stored name of the configured series, not just the scanned
        ones, as Market Strength ranks the whole market."""
        cfg = self._config.rs.window_weeks
        latest = self._store.latest_bars(today)
        if not latest:
            return None
        day = latest[0].day
        weeks = (cfg.m3, cfg.m6, cfg.m9, cfg.m12)
        dates = [day, *(day - dt.timedelta(weeks=w) for w in weeks)]
        series = set(self._config.rs.series)
        names = [b.symbol for b in latest if b.series in series and b.symbol not in self._adjusted]
        anchors = self._store.anchor_closes(names, dates)
        return rs_scores(anchors, self._config.rs)

    def facts(self, symbols: Collection[str]) -> dict[str, Facts]:
        names = sorted(symbols)
        snapshots = self._mcapital.fundamentals(names) if names else {}
        found = {}
        for symbol in names:
            row = self._vigil.promoter_pledge(symbol)
            found[symbol] = Facts(snapshots.get(symbol), row.promoter_pledged_pct if row else None)
        return found

    def surveillance(self, today: dt.date) -> SurveillanceState | None:
        cfg = self._config.surveillance
        if not cfg.check:
            return None
        try:
            return surveillance_state(self._nse.surveillance(today), today, cfg)
        except SOURCE_ERRORS + (SourceFormatError,):
            return None

    def new_highs(self, today: dt.date) -> list[str]:
        return sorted(b.symbol for b in self._store.latest_bars(today) if _made_new_high(b))

    def usage(self) -> dict[str, Any]:
        return {
            "mcapital_calls": self._mcapital.calls_used,
            "archive_days_fetched": self._days_fetched,
        }


def _made_new_high(bar: DailyBar) -> bool:
    return bool(bar.hi_52_wk) and bar.high is not None and bar.high >= bar.hi_52_wk


__all__ = [
    "ArchiveMarket",
    "Facts",
    "MarketData",
    "Prepared",
    "SymbolBars",
    "to_price_bars",
]
