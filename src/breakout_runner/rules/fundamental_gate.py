"""Fundamental filter and grade, one snapshot per company, with a separate rule for lenders.

Debt to equity below 3 misjudges a lender: borrowing is its product. A company is a lender
only when the data source says so, never by name. Missing inputs are unknown, never a pass.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ..config.models import FundamentalGate, FundamentalGrade

LenderKind = Literal["nbfc", "bank"]

DEBT_TO_EQUITY = "debt_to_equity"
BORROWINGS_TO_EQUITY = "borrowings_to_equity"
NEGATIVE_EQUITY = "negative_equity"
GROSS_NPA = "gross_npa"
UNCLASSIFIED = "unclassified_lender_status"


@dataclass(frozen=True)
class FundamentalSnapshot:
    """Latest reported quarter. `is_lender` is None when the source gives no classification."""

    symbol: str
    is_lender: bool | None
    lender_kind: LenderKind | None = None
    debt_to_equity: float | None = None
    gross_npa_pct: float | None = None
    roce_pct: float | None = None
    roe_pct: float | None = None
    profit_growth_pct: float | None = None
    sales_growth_pct: float | None = None
    profit_qtr_cr: float | None = None
    negative_net_worth: bool | None = None
    red_flag_count: int | None = None
    latest_quarter: str | None = None


@dataclass(frozen=True)
class GateResult:
    failed: tuple[str, ...] = ()
    unverified: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    @property
    def passed(self) -> bool:
        return not self.failed


def _leverage(de: float | None, limit: float, label: str) -> tuple[list[str], list[str]]:
    if de is None:
        return [], [label]
    if de < 0:
        return [NEGATIVE_EQUITY], []  # a negative ratio would otherwise pass "below the limit"
    if de >= limit:
        return [label], []
    return [], []


def _npa(gnpa: float | None, limit: float) -> tuple[list[str], list[str]]:
    if gnpa is None:
        return [], [GROSS_NPA]
    return ([GROSS_NPA], []) if gnpa > limit else ([], [])


def gate(snapshot: FundamentalSnapshot, cfg: FundamentalGate) -> GateResult:
    failed: list[str] = []
    unverified: list[str] = []
    notes: list[str] = []
    if snapshot.negative_net_worth:
        failed.append(NEGATIVE_EQUITY)
    if snapshot.is_lender:
        rule = cfg.lender
        if snapshot.lender_kind != "bank":  # an unspecified lender gets the stricter NBFC test
            f, u = _leverage(
                snapshot.debt_to_equity, rule.max_borrowings_to_equity, BORROWINGS_TO_EQUITY
            )
            failed += f
            unverified += u
        f, u = _npa(snapshot.gross_npa_pct, rule.max_gross_npa_pct)
        failed += f
        unverified += u
    else:
        if snapshot.is_lender is None:
            notes.append(UNCLASSIFIED)
        f, u = _leverage(snapshot.debt_to_equity, cfg.max_debt_to_equity, DEBT_TO_EQUITY)
        failed += f
        unverified += u
    return GateResult(tuple(failed), tuple(unverified), tuple(notes))


def grade(
    snapshot: FundamentalSnapshot, cfg: FundamentalGrade, gate_cfg: FundamentalGate
) -> str | None:
    """A, B, C or `unknown`. None means drop: a loss, or profit falling beyond the limit."""
    profit, growth = snapshot.profit_qtr_cr, snapshot.profit_growth_pct
    if (profit is not None and profit < cfg.drop_if.qtr_profit_lt) or (
        growth is not None and growth < cfg.drop_if.profit_growth_lt
    ):
        return None
    sales = snapshot.sales_growth_pct
    if snapshot.is_lender:
        quality, a, b = snapshot.roe_pct, gate_cfg.lender.grade.A, gate_cfg.lender.grade.B
        a_min, b_min = a.roe_min, b.roe_min
    else:
        quality, a, b = snapshot.roce_pct, cfg.A, cfg.B
        a_min, b_min = a.roce_min, b.roce_min
    if None in (quality, growth, sales):
        return "unknown"
    if quality >= a_min and growth >= a.profit_growth_min and sales >= a.sales_growth_min:
        return "A"
    if quality >= b_min and growth > b.growth_min and sales > b.growth_min:
        return "B"
    return "C"
