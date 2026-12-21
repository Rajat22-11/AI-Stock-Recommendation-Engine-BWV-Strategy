"""Behaviour fixed by the scanner rewrite."""

from __future__ import annotations

import csv
import datetime as dt
from collections import defaultdict
from dataclasses import replace

from breakout_runner.data.bars import WeeklyBar
from breakout_runner.data.calendar import TradingCalendar
from breakout_runner.indicators.weekly import extension_of
from breakout_runner.orchestrator import MIDWEEK, WEEKLY_SCAN, asof_date, resolve_run
from breakout_runner.rules.entry import required_multiple, required_volume
from breakout_runner.rules.midweek import evaluate_midweek, week_to_date
from breakout_runner.rules.types import Verdict
from conftest import FIXTURES
from test_holdings import friday, metrics_for, partial_week

D = dt.date.fromisoformat
CAL = TradingCalendar([])


def _extension_series():
    series = defaultdict(list)
    with open(FIXTURES / "overext_weekly_index.csv") as fh:
        for row in csv.DictReader(fh):
            week, c = D(row["week"]), float(row["close_index"])
            series[row["symbol"]].append(WeeklyBar(week, c, c, c, c, 1000.0, 5, week))
    return series


def test_extension_thresholds_for_week_ending_2026_12_11(cfg):
    expected = {"SONACOMS": (12.5, 14.0), "MCX": (19.3, 17.6), "MOTILALOFS": (11.7, 17.7)}
    for symbol, bars in _extension_series().items():
        threshold, distance = expected[symbol]
        t = len(bars) - 1
        assert round(extension_of(bars, t, cfg.indicators).threshold, 1) == threshold
        closes = [b.close for b in bars[t - 12 : t + 1]]
        assert round((bars[t].close / (sum(closes) / 13) - 1) * 100, 1) == distance


def test_run_still_in_progress_does_not_set_its_own_bar(cfg):
    closes = [100.0] * 13 + [115, 100, 100] + [100.0] * 13 + [118, 100] + [100.0] * 13 + [160]
    first = D("2025-01-06")
    bars = [
        WeeklyBar(first + dt.timedelta(weeks=i), c, c, c, c, 1.0, 5, first)
        for i, c in enumerate(closes)
    ]
    ext = extension_of(bars, len(bars) - 1, cfg.indicators)
    assert len(ext.peaks) == 2 and max(ext.peaks) < 20


def test_run_before_the_close_belongs_to_the_previous_day(cfg):
    assert asof_date(dt.datetime(2026, 12, 18, 0, 30), cfg) == D("2026-12-17")
    assert asof_date(dt.datetime(2026, 12, 18, 19, 30), cfg) == D("2026-12-18")


def test_late_friday_scan_on_saturday_covers_friday(cfg):
    assert resolve_run(D("2026-12-19"), CAL, cfg) == (WEEKLY_SCAN, D("2026-12-18"))


def test_thursday_job_slipping_past_midnight_stays_a_checkin(cfg):
    day = asof_date(dt.datetime(2026, 12, 18, 2, 0), cfg)
    assert resolve_run(day, CAL, cfg) == (MIDWEEK, D("2026-12-17"))


def test_holiday_monday_runs_nothing(cfg):
    calendar = TradingCalendar([D("2026-12-21")])
    assert resolve_run(D("2026-12-21"), calendar, cfg)[0] is None


def test_midweek_uses_the_current_pivot_not_the_stored_one(cfg):
    week = partial_week(136.5, 6000, sessions=3)
    metrics = metrics_for(week, cfg)
    wtd = week_to_date(friday(trigger=50.0), week, metrics, [], cfg)
    assert wtd.trigger == metrics.pivot and wtd.required == required_volume(
        metrics, required_multiple(metrics, cfg)
    )


def test_midweek_does_not_blame_volume_when_the_requirement_is_unknown(cfg):
    week = partial_week(136.5, 500, sessions=3)
    metrics = replace(metrics_for(week, cfg), baseline=None)
    d = evaluate_midweek(friday(), week, metrics, [], D("2026-11-04"), cfg)
    assert d.verdict == Verdict.WAIT and "unknown" in d.notes and "behind pace" not in d.notes
