import datetime as dt
from dataclasses import replace

from breakout_runner.client.nse import DailyBar, MarketCap
from breakout_runner.indicators.weekly import compute_metrics
from breakout_runner.intake.screens import Q1, Q2
from breakout_runner.intake.universe import (
    UniverseReport,
    eligible_symbols,
    label,
    near_high_names,
    rs_scores,
)
from test_entry import load_weekly

DAY = dt.date(2026, 12, 18)


def cap(symbol, series="EQ", cr=2000.0):
    return MarketCap(symbol, series, cr)


def latest(symbol, close, high):
    return DailyBar(symbol, DAY, "EQ", close, close, close, close, close, 1, 1.0, 1, high, 1.0, "")


def test_eligible_universe_applies_cap_series_and_exclusions(cfg):
    caps = {
        "BIG": cap("BIG"),
        "SMALL": cap("SMALL", cr=999.0),
        "SME": cap("SME", series="SM"),
        "BEBIG": cap("BEBIG", series="BE"),
        "CAPINVIT": cap("CAPINVIT"),
    }
    assert eligible_symbols(caps, cfg) == ["BEBIG", "BIG"]


def test_only_names_near_their_high_get_history_loaded(cfg):
    bars = [
        latest("NEAR", 98.0, 100.0),  # 2% below
        latest("FAR", 70.0, 100.0),  # 30% below
        latest("NOHIGH", 50.0, 0.0),  # unknown stays in
        latest("OUT", 99.0, 100.0),  # not eligible
    ]
    kept = near_high_names(bars, {"NEAR", "FAR", "NOHIGH"}, set(), cfg)
    assert kept == ["NEAR", "NOHIGH"]


def test_a_corporate_action_name_is_kept_even_when_its_raw_high_looks_far(cfg):
    bars = [latest("BONUS", 950.0, 1869.0)]  # raw high is pre-bonus
    assert near_high_names(bars, {"BONUS"}, {"BONUS"}, cfg) == ["BONUS"]
    assert near_high_names(bars, {"BONUS"}, set(), cfg) == []


def test_rs_percentile_universe_drops_names_with_a_missing_anchor(cfg):
    scores = rs_scores(
        {
            "UP": (150.0, 100.0, 100.0, 100.0, 100.0),
            "FLAT": (100.0, 100.0, 100.0, 100.0, 100.0),
            "NEW": (100.0, None, None, None, None),
        },
        cfg.rs,
    )
    assert len(scores) == 2 and scores[0] > scores[1] == 0.0


def test_report_coverage_is_evaluated_over_loaded():
    report = UniverseReport(eligible=1300, near_high=100, evaluated=90, failed=["X"] * 10)
    assert report.coverage == 0.9
    assert UniverseReport().coverage is None


def week_with_close(cfg, close=None, complete=True):
    bars = load_weekly()
    t = next(i for i, b in enumerate(bars) if b.week == dt.date(2026, 9, 14))
    if close is not None:
        bars[t] = replace(bars[t], close=close, high=max(bars[t].high, close))
    bars[t] = replace(bars[t], complete=complete)

    return compute_metrics(bars, t, cfg.indicators, cfg.data), bars[t]


def test_a_completed_close_above_the_pivot_is_a_trigger(cfg):
    metrics, week = week_with_close(cfg)
    assert label(metrics, cfg) == Q1


def test_a_partial_week_above_the_pivot_is_still_a_trigger_candidate(cfg):
    metrics, week = week_with_close(cfg, complete=False)
    assert label(metrics, cfg) == Q1  # the entry rules mark it provisional


def test_just_below_the_pivot_is_an_alert_and_far_below_is_nothing(cfg):
    base, _ = week_with_close(cfg)
    near = base.pivot * 0.97
    metrics, week = week_with_close(cfg, close=near)
    assert label(metrics, cfg) == Q2
    metrics, week = week_with_close(cfg, close=base.pivot * 0.8)
    assert label(metrics, cfg) is None
