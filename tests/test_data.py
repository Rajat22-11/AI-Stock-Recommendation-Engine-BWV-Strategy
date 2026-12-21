from __future__ import annotations

import csv
import datetime as dt
from pathlib import Path

from breakout_runner.client.endpoints import PriceBar
from breakout_runner.client.http import ServiceUnavailable
from breakout_runner.data.bars import (
    HISTORY_SHORT,
    INSUFFICIENT,
    build_history,
    daily_bars,
    resample_weekly,
)
from breakout_runner.data.calendar import TradingCalendar, load_calendar

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
D = dt.date.fromisoformat
# Real closures seen in the ACMESOLAR daily rows.
CAL = TradingCalendar([D("2026-09-14"), D("2026-10-02"), D("2026-10-20")])


def daily_fixture():
    with open(FIXTURES / "ACMESOLAR_daily.csv") as fh:
        return [
            PriceBar(
                r["date"],
                float(r["open"]),
                float(r["high"]),
                float(r["low"]),
                float(r["close"]),
                float(r["raw_close"]),
                int(r["volume"]),
            )
            for r in csv.DictReader(fh)
        ]


def bar(date, close=100.0, raw=None, volume=1000):
    return PriceBar(date, close, close, close, close, close if raw is None else raw, volume)


def series(start, weeks, **kw):
    first = D(start)
    rows = []
    for w in range(weeks):
        for d in range(5):
            rows.append(bar((first + dt.timedelta(days=7 * w + d)).isoformat(), **kw))
    return rows


def test_full_scan_day_is_friday_normally():
    assert CAL.is_full_scan_day(D("2026-09-18"))
    assert not CAL.is_full_scan_day(D("2026-09-17"))


def test_friday_holiday_moves_the_scan_to_thursday():
    assert CAL.is_full_scan_day(D("2026-10-01"))  # Friday 2 Oct is closed
    assert not CAL.is_full_scan_day(D("2026-10-02"))


def test_special_weekend_session_counts_as_a_session_but_keeps_friday_scan():
    sunday = D("2026-02-01")
    cal = TradingCalendar([], [sunday])
    assert cal.is_session(sunday)
    assert cal.is_full_scan_day(D("2026-01-30"))
    assert not cal.is_full_scan_day(sunday)


def test_window_end_is_the_session_before_the_next_scan():
    assert CAL.next_session(D("2026-09-18")) == D("2026-09-21")
    assert CAL.window_end(D("2026-09-18")) == D("2026-09-24")
    # The next scan moves to Thursday 1 Oct, so the window ends Wednesday.
    assert CAL.window_end(D("2026-09-25")) == D("2026-09-30")


def test_resample_matches_real_weekly_sums_and_sessions(cfg):
    """The same weeks as the reference weekly bars in ACMESOLAR_weekly.csv."""
    daily = daily_bars(daily_fixture())
    weekly = {w.week: w for w in resample_weekly(daily, CAL)}
    short = weekly[D("2026-09-14")]
    assert short.sessions == 4 and short.volume == 19818031
    assert (short.open, short.high, short.low, short.close) == (402.15, 440.7, 402.15, 435.25)
    assert weekly[D("2026-09-21")].volume == 17968650 and weekly[D("2026-09-21")].sessions == 5
    assert weekly[D("2026-10-26")].volume == 7705017


def test_partial_week_is_labelled_on_5_nov(cfg):
    daily = daily_bars(daily_fixture())
    weekly = resample_weekly(daily, CAL)
    latest = weekly[-1]
    assert latest.week == D("2026-11-02") and latest.sessions == 4
    assert latest.complete is False and latest.volume == 2415108 and latest.close == 407.9
    assert weekly[-2].complete is True


def test_friday_data_completes_the_week(cfg):
    rows = daily_fixture() + [bar("2026-11-06", 410.0)]
    weekly = resample_weekly(daily_bars(rows), CAL)
    assert weekly[-1].complete is True and weekly[-1].sessions == 5


def test_late_symbol_is_not_final(cfg):
    rows = daily_fixture()
    assert build_history("X", rows, CAL, D("2026-11-06"), cfg.data, cfg.indicators).final is False
    assert build_history("X", rows, CAL, D("2026-11-05"), cfg.data, cfg.indicators).final is True


def test_bonus_inside_baseline_is_not_corrected_again(cfg):
    # The source already states pre-bonus volume in post-bonus shares.
    rows = series("2026-06-01", 5, close=100.0, raw=200.0, volume=2000)
    assert {d.volume for d in daily_bars(rows)} == {2000}


def test_null_bars_beyond_limit_are_insufficient_and_not_zero_filled(cfg):
    rows = series("2026-01-05", 40)
    for i in (-3, -2):
        rows[i] = PriceBar(rows[i].date, None, None, None, None, None, None)
    h = build_history("X", rows, TradingCalendar([]), D("2026-10-09"), cfg.data, cfg.indicators)
    assert h.quality == INSUFFICIENT
    assert all(d.volume > 0 for d in h.daily)


def test_new_listing_is_history_short(cfg):
    rows = series("2026-09-07", 8)
    h = build_history("X", rows, TradingCalendar([]), D("2026-10-30"), cfg.data, cfg.indicators)
    assert h.quality == HISTORY_SHORT and HISTORY_SHORT in h.flags


ARCHIVE_DAYS = {D("2026-11-02"), D("2026-11-03"), D("2026-11-04"), D("2026-11-05")}


def archive_probe(days, calls=None):
    def has_archive(day):
        if calls is not None:
            calls.append(day)
        return day in days

    return has_archive


def window_cfg(cfg, days):
    return cfg.data.model_copy(update={"calendar_window_days": days})


def test_a_weekday_without_an_archive_is_a_holiday(tmp_path, cfg):
    data = window_cfg(cfg, 6)  # 30 Oct to 5 Nov
    days = ARCHIVE_DAYS | {D("2026-10-30")}
    cal, note = load_calendar(archive_probe(days), tmp_path / "c.json", D("2026-11-06"), data)
    assert note is None
    assert cal.is_session(D("2026-11-03")) and cal.is_session(D("2026-10-30"))
    assert cal.is_session(D("2026-11-06"))  # today: its archive may not be out yet


def test_missing_archive_marks_holiday_and_today_stays_open(tmp_path, cfg):
    data = window_cfg(cfg, 5)  # 1 Nov to 5 Nov, today is the 6th
    cal, _ = load_calendar(
        archive_probe({D("2026-11-02"), D("2026-11-04")}, []),
        tmp_path / "c.json",
        D("2026-11-06"),
        data,
    )
    assert not cal.is_session(D("2026-11-03"))  # no archive: holiday
    assert not cal.is_session(D("2026-11-05"))
    assert cal.is_session(D("2026-11-06"))  # today's archive may not be out yet


def test_weekends_need_config_and_muhurat_is_not_a_session(tmp_path, cfg):
    data = window_cfg(cfg, 10).model_copy(
        update={"special_sessions": [D("2026-11-01")], "short_sessions": [D("2026-11-08")]}
    )
    cal, _ = load_calendar(archive_probe(set()), tmp_path / "c.json", D("2026-11-10"), data)
    assert cal.is_session(D("2026-11-01"))  # a full Sunday session from config
    assert not cal.is_session(D("2026-11-08"))  # Muhurat: short, from config
    assert not cal.is_session(D("2026-11-07"))  # a Saturday is never asked about


def test_answers_are_cached_and_known_days_are_not_asked(tmp_path, cfg):
    data = window_cfg(cfg, 4)  # 2 Nov to 5 Nov
    calls = []
    cache = tmp_path / "c.json"
    load_calendar(
        archive_probe(ARCHIVE_DAYS, calls),
        cache,
        D("2026-11-06"),
        data,
        known_sessions=[D("2026-11-02")],
    )
    assert sorted(calls) == [D("2026-11-03"), D("2026-11-04"), D("2026-11-05")]
    calls.clear()
    load_calendar(archive_probe(ARCHIVE_DAYS, calls), cache, D("2026-11-06"), data)
    assert calls == []


def test_a_failing_source_leaves_unknown_days_as_sessions(tmp_path, cfg):
    def broken(day):
        raise ServiceUnavailable("down")

    data = window_cfg(cfg, 4)
    cal, note = load_calendar(broken, tmp_path / "c.json", D("2026-11-06"), data)
    assert "incomplete" in note and cal.is_session(D("2026-11-03"))
    assert not (tmp_path / "c.json").exists()


def test_muhurat_adds_price_but_no_volume_or_session():
    week = [bar(f"2026-11-0{d}", 100.0) for d in (2, 3, 4, 5, 6)] + [bar("2026-11-08", 130.0)]
    cal = TradingCalendar([], short_sessions=[D("2026-11-08")])
    (weekly,) = resample_weekly(daily_bars(week), cal)
    assert weekly.sessions == 5 and weekly.volume == sum(b.volume for b in week[:5])
    assert weekly.close == 130.0 and weekly.complete


def test_full_length_special_session_counts():
    week = [bar(f"2026-01-{d}", 100.0) for d in (27, 28, 29, 30)] + [bar("2026-02-01", 100.0)]
    (weekly,) = resample_weekly(daily_bars(week), TradingCalendar([], [D("2026-02-01")]))
    assert weekly.sessions == 5 and weekly.volume == sum(b.volume for b in week)
