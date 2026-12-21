"""Keeps the stored daily bars complete, and finds names whose prices a corporate action broke.

Each trading day's archive is fetched once, oldest missing day first, a bounded number per run,
so the first run backfills in steps and later runs append one day.
"""

from __future__ import annotations

import datetime as dt
import time
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field

from ..client.http import ApiError, ServiceUnavailable
from ..client.nse import DailyBar, NseArchive, SourceFormatError
from ..config.models import Data, NseSource
from ..units import PERCENT, WEEKDAY_FRIDAY
from ..writer.bars_store import BarsStore
from .calendar import TradingCalendar

ONE_DAY = dt.timedelta(days=1)
CORP_ACTION_PREFIX = "X"


@dataclass
class SyncReport:
    fetched_days: list[dt.date] = field(default_factory=list)
    rows: int = 0
    still_missing: list[dt.date] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return not self.still_missing and not self.errors


def missing_sessions(
    calendar: TradingCalendar, stored: Iterable[dt.date], start: dt.date, end: dt.date
) -> list[dt.date]:
    """Sessions from `start` to `end` with no stored bars, oldest first. Short sessions are
    stored too, since their prices are real, but nothing fetches them for completeness."""
    have = set(stored)
    days = (start + dt.timedelta(days=i) for i in range((end - start).days + 1))
    return [
        d
        for d in days
        if d not in have and d.weekday() <= WEEKDAY_FRIDAY and calendar.is_session(d)
    ]


def sync_bars(
    archive: NseArchive,
    store: BarsStore,
    calendar: TradingCalendar,
    today: dt.date,
    data_cfg: Data,
    nse_cfg: NseSource,
    *,
    series: Collection[str] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> SyncReport:
    """Fetch the missing sessions up to the per-run limit and store them.

    A day whose archive is not out yet (today, before it is published) stays missing and is
    reported, not treated as a gap in the data.
    """
    report = SyncReport()
    start = today - dt.timedelta(days=data_cfg.lookback_calendar_days)
    missing = missing_sessions(calendar, store.stored_days(start), start, today)
    for index, day in enumerate(missing):
        if len(report.fetched_days) >= nse_cfg.max_days_per_run:
            report.still_missing.extend(missing[index:])
            break
        try:
            bars = archive.daily_bars(day)
        except (ApiError, ServiceUnavailable, SourceFormatError) as exc:
            report.errors.append(f"{day}: {type(exc).__name__}")
            report.still_missing.append(day)
            continue
        if bars is None:
            report.still_missing.append(day)
            continue
        kept = [b for b in bars if series is None or b.series in series]
        report.rows += store.upsert(kept)
        report.fetched_days.append(day)
        sleep(nse_cfg.file_pause_seconds)
    return report


def _fell_enough(bar: DailyBar, data_cfg: Data) -> bool:
    """A split, bonus or demerger shows as a large drop on its ex-date. Rights issues and the
    many small 'other' actions do not, and fetching adjusted history for each would spend the
    free MCapital budget on names whose bars are already continuous."""
    if not bar.prev_close:
        return False
    drop = (1 - bar.close / bar.prev_close) * PERCENT
    return drop >= data_cfg.corp_action_min_drop_pct


def corporate_action_names(
    bars: Iterable[DailyBar], since: dt.date, data_cfg: Data
) -> dict[str, list[tuple[dt.date, str]]]:
    """Symbols with an adjusting corporate action flagged on or after `since`.

    The archive prints a code on the ex-date row: XB bonus, XR rights, XO other, and also XD
    and XI for dividend and interest, which do not move the price series and are ignored.
    """
    found: dict[str, list[tuple[dt.date, str]]] = {}
    for bar in bars:
        code = bar.corp_ind
        if (
            bar.day >= since
            and code.startswith(CORP_ACTION_PREFIX)
            and code not in data_cfg.non_price_corp_codes
            and _fell_enough(bar, data_cfg)
        ):
            found.setdefault(bar.symbol, []).append((bar.day, code))
    return found


def backfill_bars(
    archive: NseArchive,
    store: BarsStore,
    calendar: TradingCalendar,
    today: dt.date,
    data_cfg: Data,
    nse_cfg: NseSource,
    *,
    series: Collection[str] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> SyncReport:
    """Repeat `sync_bars` until nothing is left to fetch or a pass makes no progress.

    A day the archive does not have (or fails on) stays in `still_missing`, so the loop
    stops when a pass fetches nothing new rather than asking for it again.
    """
    total = SyncReport()
    while True:
        report = sync_bars(
            archive, store, calendar, today, data_cfg, nse_cfg, series=series, sleep=sleep
        )
        total.fetched_days += report.fetched_days
        total.rows += report.rows
        total.still_missing = report.still_missing
        total.errors += report.errors
        capped = len(report.fetched_days) >= nse_cfg.max_days_per_run
        if not report.fetched_days or not capped:
            return total
