from __future__ import annotations

import datetime as dt
import random
from dataclasses import replace

from breakout_runner.client.endpoints import SurveillanceRow
from breakout_runner.indicators.weekly import Extension, Metrics
from breakout_runner.intake.screens import (
    Q1,
    Q2,
    Candidate,
    post_filter_reason,
    rank_candidates,
    surveillance_state,
)

D = dt.date.fromisoformat


def metrics(**over):
    values = dict(
        week=D("2026-09-14"),
        close=100.0,
        pivot=98.0,
        breakout_close=True,
        already_broke_out=False,
        prior_ath_just_above=False,
        baseline=1000.0,
        vol_mult=2.5,
        sessions=5,
        smas={13: 90.0, 26: 80.0, 39: 70.0, 52: 60.0},
        sma13=90.0,
        sma13_slope=2.0,
        sma13_rising=True,
        dist_sma_pct=11.1,
        stacked=True,
        close_loc=0.8,
        correction=None,
        first_higher_low=None,
        base_range_pct=15.0,
        base_class="normal",
        base_quality="normal",
        high_52w=100.0,
        below_high_pct=0.0,
        structure_ok=True,
        extension=Extension(None, ()),
    )
    return Metrics(**(values | over))


def cand(symbol="AAA", screen=Q1, grade="A", **over):
    return Candidate(symbol, screen, grade, metrics=metrics(**over))


def test_volume_far_above_the_band_is_not_filtered(cfg):
    assert post_filter_reason(cand(vol_mult=9.0), cfg) is None


def test_extended_breakout_is_kept_for_a_wait_row(cfg):
    assert post_filter_reason(cand(close=104.0, sma13=90.0), cfg) is None


def test_trigger_extension_cap(cfg):
    c = cand(close=104.0, sma13=90.0, breakout_close=False)
    assert post_filter_reason(c, cfg) == "too far above the 13-week SMA"


def test_alert_extension_cap_is_tighter(cfg):
    alert = cand(screen=Q2, close=100.0, sma13=90.0, breakout_close=False)
    assert post_filter_reason(alert, cfg) is not None
    trigger = cand(screen=Q1, close=100.0, sma13=90.0, breakout_close=False)
    assert post_filter_reason(trigger, cfg) is None


def test_trigger_atr_reaches_the_risk_bands_but_alert_cap_applies(cfg):
    c = cand()
    c.atr_pct = 6.0
    assert post_filter_reason(c, cfg) is None
    c = cand(screen=Q2, close=95.0)
    c.atr_pct = 6.0
    assert post_filter_reason(c, cfg) == "ATR above the screen cap"


def test_pullback_and_price_and_turnover_filters(cfg):
    assert post_filter_reason(cand(below_high_pct=11.0), cfg) == "pullback, not a breakout"
    assert post_filter_reason(cand(close=20.0), cfg) == "below minimum price"
    c = cand()
    c.turnover_cr = 0.5
    assert post_filter_reason(c, cfg) == "below minimum turnover"


def test_ranking_order_and_rank_numbers():
    pool = [
        cand("Z_ALERT", Q2, "A", base_quality="tight_dry", dist_sma_pct=1.0),
        cand("LOOSE", Q1, "A", base_quality="loose", dist_sma_pct=1.0),
        cand("FAR", Q1, "A", base_quality="tight_dry", dist_sma_pct=9.0),
        cand("NEAR_C", Q1, "C", base_quality="tight_dry", dist_sma_pct=2.0),
        cand("NEAR_A", Q1, "A", base_quality="tight_dry", dist_sma_pct=2.0),
    ]
    ranked = rank_candidates(pool)
    assert [c.symbol for c in ranked] == ["NEAR_A", "NEAR_C", "FAR", "LOOSE", "Z_ALERT"]
    assert [c.rank for c in ranked] == [1, 2, 3, 4, 5]


def test_rank_is_independent_of_input_order():
    pool = [cand(f"S{i}", dist_sma_pct=float(i % 3)) for i in range(20)]
    expected = [c.symbol for c in rank_candidates(list(pool))]
    shuffled = list(pool)
    random.Random(7).shuffle(shuffled)
    assert [c.symbol for c in rank_candidates(shuffled)] == expected


def surv(framework="asm", as_of="2026-11-04", symbol="AAA"):
    return SurveillanceRow(symbol, framework, "ST-ASM", 1, as_of, "2026-10-01")


def test_empty_surveillance_is_unknown_not_clear(cfg):
    state = surveillance_state([], D("2026-11-05"), cfg.surveillance)
    assert state.known is False and state.flags_for("AAA") is None


def test_stale_surveillance_is_unknown(cfg):
    state = surveillance_state([surv(as_of="2026-10-01")], D("2026-11-05"), cfg.surveillance)
    assert state.known is False


def test_surveillance_membership_and_clear(cfg):
    rows = [surv("asm"), surv("esm"), replace(surv("gsm"), symbol="BBB")]
    state = surveillance_state(rows, D("2026-11-05"), cfg.surveillance)
    assert state.known and state.flags_for("CLEAN") == ()
    assert state.flags_for("AAA") == ("asm:ST-ASM:1", "esm:ST-ASM:1")
    assert state.flags_for("BBB") == ("gsm:ST-ASM:1",)
