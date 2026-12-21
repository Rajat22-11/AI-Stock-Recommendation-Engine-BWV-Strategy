"""Task 3.2b: the lender rule and the fundamental grade. Reference values are MCapital's
latest-quarter figures read on 2026-12-18 (Sep 2026 balance sheets)."""

from __future__ import annotations

from breakout_runner.rules.fundamental_gate import (
    BORROWINGS_TO_EQUITY,
    DEBT_TO_EQUITY,
    GROSS_NPA,
    NEGATIVE_EQUITY,
    UNCLASSIFIED,
    FundamentalSnapshot,
    gate,
    grade,
)

BAJFINANCE = FundamentalSnapshot(
    "BAJFINANCE",
    True,
    "nbfc",
    debt_to_equity=3.23,
    gross_npa_pct=1.06,
    roe_pct=18,
    profit_growth_pct=28.7,
    sales_growth_pct=22.8,
    profit_qtr_cr=6367,
)
DIACABS = FundamentalSnapshot(
    "DIACABS",
    False,
    debt_to_equity=2.54,
    roce_pct=10,
    profit_growth_pct=400,
    sales_growth_pct=134.6,
    profit_qtr_cr=105,
)
KEI = FundamentalSnapshot(
    "KEI",
    False,
    debt_to_equity=0.05,
    roce_pct=20,
    profit_growth_pct=28.4,
    sales_growth_pct=38.5,
    profit_qtr_cr=262,
)


def swap(snap, **changes):
    return FundamentalSnapshot(**{**snap.__dict__, **changes})


def test_lender_within_limits_passes(cfg):
    result = gate(BAJFINANCE, cfg.fundamental_gate)
    assert result.passed and not result.unverified


def test_same_ratio_fails_for_a_non_lender(cfg):
    result = gate(swap(BAJFINANCE, is_lender=False), cfg.fundamental_gate)
    assert result.failed == (DEBT_TO_EQUITY,)


def test_non_lenders_pass_on_latest_quarter_de(cfg):
    assert gate(DIACABS, cfg.fundamental_gate).passed
    assert gate(KEI, cfg.fundamental_gate).passed


def test_lender_over_the_borrowing_cap_fails(cfg):
    over = cfg.fundamental_gate.lender.max_borrowings_to_equity + 1
    assert gate(swap(BAJFINANCE, debt_to_equity=over), cfg.fundamental_gate).failed == (
        BORROWINGS_TO_EQUITY,
    )


def test_lender_with_high_npa_fails(cfg):
    over = cfg.fundamental_gate.lender.max_gross_npa_pct + 1
    assert gate(swap(BAJFINANCE, gross_npa_pct=over), cfg.fundamental_gate).failed == (GROSS_NPA,)


def test_missing_npa_keeps_the_name_with_a_data_gap(cfg):
    result = gate(swap(BAJFINANCE, gross_npa_pct=None), cfg.fundamental_gate)
    assert result.passed and result.unverified == (GROSS_NPA,)


def test_bank_ignores_leverage_and_gates_on_npa(cfg):
    bank = swap(BAJFINANCE, lender_kind="bank", debt_to_equity=None)
    assert gate(bank, cfg.fundamental_gate).passed
    bad = swap(bank, gross_npa_pct=cfg.fundamental_gate.lender.max_gross_npa_pct + 1)
    assert gate(bad, cfg.fundamental_gate).failed == (GROSS_NPA,)


def test_unclassified_finance_company_gets_the_non_lender_gate_and_a_note(cfg):
    result = gate(swap(BAJFINANCE, is_lender=None), cfg.fundamental_gate)
    assert result.failed == (DEBT_TO_EQUITY,) and result.notes == (UNCLASSIFIED,)


def test_missing_de_is_unverified_not_a_failure(cfg):
    result = gate(swap(DIACABS, debt_to_equity=None), cfg.fundamental_gate)
    assert result.passed and result.unverified == (DEBT_TO_EQUITY,)


def test_negative_equity_does_not_pass_as_low_leverage(cfg):
    """A stale annual book value gave DIACABS -4.20 from another source; that must not pass."""
    result = gate(swap(DIACABS, debt_to_equity=-4.2), cfg.fundamental_gate)
    assert result.failed == (NEGATIVE_EQUITY,)


def test_non_lender_grades_use_roce(cfg):
    assert grade(KEI, cfg.fundamental_grade, cfg.fundamental_gate) == "A"
    assert grade(DIACABS, cfg.fundamental_grade, cfg.fundamental_gate) == "C"  # ROCE 10 is under 12


def test_lender_grades_use_roe_not_roce(cfg):
    roce_only = swap(BAJFINANCE, roce_pct=7.3)  # BAJFINANCE's ROCE would grade C on the old rule
    assert grade(roce_only, cfg.fundamental_grade, cfg.fundamental_gate) == "A"
    weak = swap(BAJFINANCE, roe_pct=cfg.fundamental_gate.lender.grade.B.roe_min - 1)
    assert grade(weak, cfg.fundamental_grade, cfg.fundamental_gate) == "C"


def test_missing_quality_input_is_unknown_never_a_or_b(cfg):
    assert grade(swap(KEI, roce_pct=None), cfg.fundamental_grade, cfg.fundamental_gate) == "unknown"
    lender = swap(BAJFINANCE, roe_pct=None)
    assert grade(lender, cfg.fundamental_grade, cfg.fundamental_gate) == "unknown"


def test_loss_or_collapsing_profit_is_dropped(cfg):
    loss = swap(KEI, profit_qtr_cr=cfg.fundamental_grade.drop_if.qtr_profit_lt - 1)
    assert grade(loss, cfg.fundamental_grade, cfg.fundamental_gate) is None
