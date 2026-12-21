"""D-03: sessions are weekdays the exchange published an archive for, plus configured special ones.

A weekday with no archive is a holiday. A full weekend session (Budget Day) is listed in config,
and so is a short one (Muhurat): a short session is not a session, so it counts in no volume
and no week."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable, Iterable
from pathlib import Path

from ..client.http import ApiError, ServiceUnavailable
from ..config.models import Data
from ..units import DAYS_PER_WEEK, WEEKDAY_FRIDAY

ONE_DAY = dt.timedelta(days=1)


def week_monday(day: dt.date) -> dt.date:
    return day - dt.timedelta(days=day.weekday())


class TradingCalendar:
    def __init__(
        self,
        holidays: Iterable[dt.date],
        special_sessions: Iterable[dt.date] = (),
        short_sessions: Iterable[dt.date] = (),
    ):
        self.holidays = frozenset(holidays)
        self.special_sessions = frozenset(special_sessions)
        self.short_sessions = frozenset(short_sessions)

    def is_session(self, day: dt.date) -> bool:
        if day in self.short_sessions:
            return False
        if day in self.special_sessions:
            return True
        return day.weekday() <= WEEKDAY_FRIDAY and day not in self.holidays

    def week_sessions(self, day: dt.date) -> list[dt.date]:
        monday = week_monday(day)
        days = (monday + dt.timedelta(days=i) for i in range(DAYS_PER_WEEK))
        return [d for d in days if self.is_session(d)]

    def last_weekday_session(self, day: dt.date) -> dt.date | None:
        """Last Mon-Fri session of the week. This decides the scan day and bar completeness:
        a weekend special session (Muhurat, budget day) cannot hold back Friday's scan,
        and cron only fires on weekdays anyway."""
        sessions = [d for d in self.week_sessions(day) if d.weekday() <= WEEKDAY_FRIDAY]
        return sessions[-1] if sessions else None

    def is_full_scan_day(self, day: dt.date) -> bool:
        return self.last_weekday_session(day) == day

    def next_session(self, day: dt.date) -> dt.date:
        day += ONE_DAY
        while not self.is_session(day):
            day += ONE_DAY
        return day

    def previous_session(self, day: dt.date) -> dt.date:
        day -= ONE_DAY
        while not self.is_session(day):
            day -= ONE_DAY
        return day

    def last_session_on_or_before(self, day: dt.date) -> dt.date:
        return day if self.is_session(day) else self.previous_session(day)

    def next_full_scan_day(self, day: dt.date) -> dt.date:
        day += ONE_DAY
        while not self.is_full_scan_day(day):
            day += ONE_DAY
        return day

    def window_end(self, signal_date: dt.date) -> dt.date:
        """S1-09: the session before the next full scan."""
        return self.previous_session(self.next_full_scan_day(signal_date))

    def sessions_elapsed(self, day: dt.date) -> int:
        return sum(1 for d in self.week_sessions(day) if d <= day)


def _read_cache(cache: Path) -> tuple[set[dt.date], set[dt.date]]:
    if not cache.exists():
        return set(), set()
    stored = json.loads(cache.read_text("utf-8"))
    return (
        {dt.date.fromisoformat(d) for d in stored.get("open", [])},
        {dt.date.fromisoformat(d) for d in stored.get("closed", [])},
    )


def _write_cache(cache: Path, opened: set[dt.date], closed: set[dt.date]) -> None:
    cache.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "open": sorted(d.isoformat() for d in opened),
        "closed": sorted(d.isoformat() for d in closed),
    }
    cache.write_text(json.dumps(payload), "utf-8")


def load_calendar(
    has_archive: Callable[[dt.date], bool],
    cache: Path,
    today: dt.date,
    cfg: Data,
    known_sessions: Iterable[dt.date] = (),
) -> tuple[TradingCalendar, str | None]:
    """The calendar, and a note when the archive could not be asked about every day.

    Each weekday before `today` in the window is asked about once: an archive means a session,
    none means a holiday. Past answers never change, so they are kept in `cache`, and days the
    caller already has bars for (`known_sessions`) are not asked about. Today is never recorded
    as closed, because its archive may simply not be out yet. If the archive source fails, the
    days not yet known are treated as sessions and the note says so.
    """
    opened, closed = _read_cache(cache)
    opened |= set(known_sessions)
    note = None
    day = today - dt.timedelta(days=cfg.calendar_window_days)
    asked = False
    while day < today:
        if day.weekday() <= WEEKDAY_FRIDAY and day not in opened and day not in closed:
            try:
                (opened if has_archive(day) else closed).add(day)
                asked = True
            except (ApiError, ServiceUnavailable) as exc:
                problem = type(exc).__name__
                note = f"archive calendar incomplete ({problem}); unknown days count as sessions"
                break
        day += ONE_DAY
    if asked:
        _write_cache(cache, opened, closed)
    return TradingCalendar(closed, set(cfg.special_sessions), set(cfg.short_sessions)), note
