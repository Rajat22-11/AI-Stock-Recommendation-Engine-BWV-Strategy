"""Daily bars become weekly bars here: real session counts, quality flags."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from ..client.endpoints import PriceBar
from ..config.models import Data, Indicators
from ..units import DAYS_PER_WEEK
from .calendar import TradingCalendar, week_monday

HISTORY_SHORT = "history_short"
INSUFFICIENT = "insufficient"
OK = "ok"


@dataclass(frozen=True)
class DailyBar:
    date: dt.date
    open: float
    high: float
    low: float
    close: float
    volume: int  # the source adjusts it for splits and bonuses, as it does prices


@dataclass(frozen=True)
class WeeklyBar:
    week: dt.date  # Monday, matching the weekly label used in the stored history
    open: float
    high: float
    low: float
    close: float
    volume: float
    sessions: int
    last_date: dt.date
    complete: bool = True

    @property
    def range(self) -> float:
        return self.high - self.low


@dataclass
class SymbolHistory:
    symbol: str
    daily: list[DailyBar]
    weekly: list[WeeklyBar]
    data_through: dt.date | None
    final: bool
    quality: str = OK
    flags: set[str] = field(default_factory=set)

    @property
    def completed(self) -> list[WeeklyBar]:
        return [w for w in self.weekly if w.complete]

    @property
    def partial(self) -> WeeklyBar | None:
        return next((w for w in reversed(self.weekly) if not w.complete), None)


def _usable(bar: PriceBar) -> bool:
    return None not in (bar.open, bar.high, bar.low, bar.close, bar.volume)


def _window_start(last: dt.date, weeks: int) -> dt.date:
    return week_monday(last) - dt.timedelta(days=weeks * DAYS_PER_WEEK)


def daily_bars(bars: list[PriceBar]) -> list[DailyBar]:
    """Rows with every value present; a partial row is left out, never filled with zeros."""
    return [
        DailyBar(dt.date.fromisoformat(b.date), b.open, b.high, b.low, b.close, b.volume)
        for b in bars
        if _usable(b)
    ]


def resample_weekly(daily: list[DailyBar], calendar: TradingCalendar) -> list[WeeklyBar]:
    """Group by Monday-based week. Sessions are the rows that exist, not a calendar guess.

    A short session keeps its prices in the week but adds no volume and no session."""
    groups: dict[dt.date, list[DailyBar]] = {}
    for bar in daily:
        groups.setdefault(week_monday(bar.date), []).append(bar)
    data_through = daily[-1].date if daily else None
    weekly = []
    for monday in sorted(groups):
        rows = groups[monday]
        full = [r for r in rows if r.date not in calendar.short_sessions]
        if not full:
            continue
        last_session = calendar.last_weekday_session(monday)
        weekly.append(
            WeeklyBar(
                week=monday,
                open=rows[0].open,
                high=max(r.high for r in rows),
                low=min(r.low for r in rows),
                close=rows[-1].close,
                volume=sum(r.volume for r in full),
                sessions=len(full),
                last_date=rows[-1].date,
                complete=last_session is None or data_through >= last_session,
            )
        )
    return weekly


def build_history(
    symbol: str,
    bars: list[PriceBar],
    calendar: TradingCalendar,
    asof: dt.date,
    data: Data,
    ind: Indicators,
) -> SymbolHistory:
    daily = daily_bars(bars)
    weekly = resample_weekly(daily, calendar)
    data_through = daily[-1].date if daily else None
    history = SymbolHistory(
        symbol=symbol,
        daily=daily,
        weekly=weekly,
        data_through=data_through,
        final=data_through is not None and data_through >= asof,
    )
    if data_through is not None:
        baseline_from = _window_start(data_through, ind.volume_baseline_weeks).isoformat()
        nulls = sum(1 for b in bars if not _usable(b) and b.date >= baseline_from)
        if nulls > data.max_null_bars:
            history.quality = INSUFFICIENT
    if not daily:
        history.quality = INSUFFICIENT
    elif history.quality == OK and len(history.completed) < ind.min_pivot_weeks:
        history.quality = HISTORY_SHORT
        history.flags.add(HISTORY_SHORT)
    return history
