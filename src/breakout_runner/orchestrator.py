"""One job per run, in a fixed order: bars, ledger, evaluate, signals, ledger, reviews."""

from __future__ import annotations

import datetime as dt
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .client import ApiError, ServiceUnavailable
from .client.nse import NseArchive, SourceFormatError
from .config.ledger import check_mirror
from .config.models import Config
from .data.bars import OK, SymbolHistory, build_history
from .data.calendar import TradingCalendar
from .data.market import Facts, MarketData
from .indicators import rs
from .indicators.weekly import (
    atr_pct_of,
    circuit_suspect,
    compute_metrics,
    liquidity_tier,
    median_turnover_cr,
)
from .intake.screens import (
    Q1,
    Q2,
    Candidate,
    SurveillanceState,
    post_filter_reason,
    rank_candidates,
)
from .intake.universe import UniverseReport, label
from .rules.entry import (
    NO_BASE,
    EntryInputs,
    classify_setup,
    evaluate_entry,
    is_triggered,
)
from .rules.fundamental_gate import gate
from .rules.fundamental_gate import grade as fundamental_grade
from .rules.holdings import HoldingInputs, Position, evaluate_holding, scope_positions
from .rules.midweek import evaluate_midweek, read_friday_state
from .rules.types import Decision, Verdict
from .rules.why_grade import Evidence, Grade, Grader, figures_evidence, number_evidence
from .units import WEEKEND_DAYS
from .writer.audit import AuditRecord, verdict_entry
from .writer.reviews import write_trade_reviews, write_weekly_review
from .writer.rows import signal_row
from .writer.tracker import UNCHANGED, Tracker

logger = logging.getLogger(__name__)

WEEKLY_SCAN = "weekly_scan"
MIDWEEK = "midweek_checkin"
ADHOC = "adhoc"
SUCCEEDED = "succeeded"
PARTIAL = "partial"
FAILED = "failed"
RATIONALE_VERDICTS = {Verdict.ENTRY, Verdict.ENTRY_REDUCED, Verdict.WAIT_ALERT}
NOT_FINAL = "not_final"
CONFIG_SHA = "config_sha256"
LIVE_WRITES = "live_writes"
PERCENT = 100
MIDWEEK_DAY_NAMES = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")


@dataclass
class RunState:
    status: str = SUCCEEDED
    problems: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    verdicts: list[dict[str, Any]] = field(default_factory=list)
    coverage: float | None = None

    def partial(self, problem: str) -> None:
        self.status = PARTIAL
        self.problems.append(problem)

    def fail(self, problem: str) -> None:
        """The run could not evaluate anything: a failure, not a partial result."""
        self.status = FAILED
        self.problems.append(problem)

    def count(self, action: str) -> None:
        self.counts[action] = self.counts.get(action, 0) + 1


@dataclass
class RunContext:
    config: Config
    market: MarketData
    tracker: Tracker
    calendar: TradingCalendar
    today: dt.date
    now: dt.datetime
    version: str
    sha256: str
    trigger_id: str | None = None
    session_id: str | None = None
    nse: NseArchive | None = None
    grader: Grader | None = None
    state: RunState = field(default_factory=RunState)
    run_id: int = 0
    histories: dict[str, SymbolHistory] = field(default_factory=dict)
    excluded: set[int] = field(default_factory=set)
    failed: set[str] = field(default_factory=set)

    def notes(self, **extra: Any) -> dict[str, Any]:
        live = self.tracker.live
        if self.grader:
            extra = {"prompt_sha256": self.grader.prompt_sha256, **extra}
        return {CONFIG_SHA: self.sha256, LIVE_WRITES: live, **extra}


def decide_mode(today: dt.date, calendar: TradingCalendar, config: Config) -> str | None:
    """Cron fires every weekday; the calendar decides what, if anything, today is."""
    if calendar.is_full_scan_day(today):
        return WEEKLY_SCAN
    if not calendar.is_session(today):
        return None
    return MIDWEEK if MIDWEEK_DAY_NAMES[today.weekday()] in config.schedule.midweek_days else None


def asof_date(now: dt.datetime, config: Config) -> dt.date:
    """The latest date whose session can be complete: today only once the market has closed."""
    close = dt.time.fromisoformat(config.schedule.market_close)
    return now.date() if now.time() >= close else now.date() - dt.timedelta(days=1)


def resolve_run(
    day: dt.date, calendar: TradingCalendar, config: Config
) -> tuple[str | None, dt.date]:
    """What to run and for which date. A trigger that lands on a closed day within two days of
    the scan day runs that scan, so a late Friday job still covers Friday's week."""
    mode = decide_mode(day, calendar, config)
    if mode is None and not calendar.is_session(day):
        for back in range(1, WEEKEND_DAYS + 1):
            earlier = day - dt.timedelta(days=back)
            if calendar.is_session(earlier) and calendar.is_full_scan_day(earlier):
                return WEEKLY_SCAN, earlier
    return mode, day


def _history(ctx: RunContext, symbol: str) -> SymbolHistory | None:
    """A failed symbol costs that symbol, not the run; it is listed and lowers coverage."""
    if symbol in ctx.histories:
        return ctx.histories[symbol]
    cfg = ctx.config
    try:
        found = ctx.market.bars(symbol, ctx.today)
    except (ApiError, ServiceUnavailable) as exc:
        ctx.state.partial(f"{symbol}: {exc}")
        ctx.failed.add(symbol)
        return None
    if found is None:
        ctx.failed.add(symbol)
        return None
    history = build_history(symbol, found.bars, ctx.calendar, ctx.today, cfg.data, cfg.indicators)
    history.flags |= set(found.gaps)
    ctx.histories[symbol] = history
    return history


def _upsert(ctx: RunContext, symbols: list[str]) -> None:
    for symbol in symbols:
        history = ctx.histories.get(symbol)
        if history is None:
            continue
        tolerance = ctx.config.output.price_tolerance_pct
        if not ctx.tracker.upsert_bars(symbol, history.daily, tolerance):
            ctx.state.partial(f"{symbol}: stored close differs from the fresh bar")


def _positions(ctx: RunContext) -> list[Position]:
    book = ctx.tracker.book_started_on()
    rows = ctx.tracker.position_rows()
    if book is None:
        return []
    return scope_positions(rows, book, ctx.excluded)


def _write(ctx: RunContext, decision: Decision, source: str) -> None:
    cfg = ctx.config
    rationale = decision.rationale if decision.verdict in RATIONALE_VERDICTS else None
    level = (decision.raw.get("conviction") or {}).get("level")
    confidence = getattr(cfg.reviews.confidence, level) if level else None
    row = signal_row(decision, source, ctx.version)
    result = ctx.tracker.write_signal(row, ctx.run_id, ctx.excluded, rationale, confidence)
    ctx.state.count(result.action)
    ctx.state.verdicts.append(verdict_entry(decision, result.action))


def _holding_decision(
    ctx: RunContext, p: Position, full_scan: bool, surveillance: SurveillanceState | None
) -> Decision | None:
    cfg = ctx.config
    history = ctx.histories.get(p.symbol)
    if history is None or not history.weekly:
        return None
    t = len(history.weekly) - 1
    metrics = compute_metrics(history.weekly, t, cfg.indicators, cfg.data)
    turnover = median_turnover_cr(history.daily, cfg.indicators.turnover_sessions)
    return evaluate_holding(
        HoldingInputs(
            position=p,
            bars=history.weekly,
            metrics=metrics,
            signal_date=ctx.today,
            full_scan=full_scan,
            liquidity_tier=liquidity_tier(turnover, cfg.indicators),
            surveillance=surveillance.flags_for(p.symbol) if surveillance else None,
            pledge_jump_pp=None,  # Vigil gives the latest quarter only
        ),
        cfg,
    )


def _attach_measures(c: Candidate, history: SymbolHistory, config: Config) -> None:
    ind = config.indicators
    c.metrics = compute_metrics(history.weekly, len(history.weekly) - 1, ind, config.data)
    c.atr_pct = atr_pct_of(history.daily, history.weekly, ind)[0]
    c.turnover_cr = median_turnover_cr(history.daily, ind.turnover_sessions)


def _entry_inputs(
    ctx: RunContext,
    c: Candidate,
    history: SymbolHistory,
    scores: list[float] | None,
    surveillance: SurveillanceState | None,
    facts: tuple[tuple[str, ...], tuple[str, ...], list[str]],
    why: Grade | None = None,
) -> EntryInputs:
    cfg = ctx.config
    t = len(history.weekly) - 1
    atr, from_weekly = atr_pct_of(history.daily, history.weekly, cfg.indicators)
    failed, unverified, gaps = facts
    return EntryInputs(
        symbol=c.symbol,
        metrics=c.metrics,
        signal_date=ctx.today,
        bar_complete=history.weekly[t].complete,
        # Never before the row exists, so a late run cannot back-date a fill.
        window_start=ctx.calendar.next_session(max(ctx.today, asof_date(ctx.now, cfg))),
        window_end=ctx.calendar.window_end(ctx.today),
        quality=history.quality,
        flags=frozenset(history.flags | set(gaps)),
        atr_pct=atr,
        atr_from_weekly=from_weekly,
        liquidity_tier=liquidity_tier(c.turnover_cr, cfg.indicators),
        circuit_suspect=circuit_suspect(history.daily, cfg.indicators),
        rs=rs.percentile(rs.own_score(history.weekly, t, cfg.rs), scores),
        accelerating=None,  # MCapital gives the latest quarter's growth, not the series
        holdings_rising=None,
        surveillance=surveillance.flags_for(c.symbol) if surveillance else None,
        grade=c.grade,
        screen=c.screen,
        priority_rank=c.rank,
        why=why,
        unverified=unverified,
        failed_filters=failed,
    )


def _grade(
    ctx: RunContext, c: Candidate, history: SymbolHistory, facts: Facts | None = None
) -> Grade | None:
    """Only a completed, triggered breakout with a base is graded."""
    if ctx.grader is None or not is_triggered(c.metrics, history.weekly[-1].complete, ctx.config):
        return None
    if classify_setup(c.metrics, ctx.config) == NO_BASE:
        return None
    evidence = _evidence(ctx, c.symbol)
    figures = figures_evidence(facts.fundamentals) if facts else None
    if evidence is not None and figures is not None:
        evidence = [figures, *evidence]
    grade = ctx.grader.grade(c.symbol, evidence)
    if grade.grade is None:
        ctx.state.notes.append(f"{c.symbol}: {grade.reason}")
    return grade


def _evidence(ctx: RunContext, symbol: str) -> list[Evidence] | None:
    """Recent announcements; None when they could not be read."""
    cfg = ctx.config.grading
    if ctx.nse is None:
        return None
    try:
        found = ctx.nse.announcements(ctx.today, cfg.evidence_lookback_days, [symbol])
    except (ApiError, ServiceUnavailable, SourceFormatError) as exc:
        ctx.state.notes.append(f"{symbol}: announcements unavailable: {exc}")
        return None
    if found is None:
        return None
    return number_evidence([(a.date, a.text) for a in found[symbol]], cfg)


def _universe_scores(ctx: RunContext) -> list[float] | None:
    scores = ctx.market.rs_scores(ctx.today)
    if not scores:
        ctx.state.notes.append("RS unavailable: no scores from the stored bars")
    return scores or None


def _surveillance(ctx: RunContext, enabled: bool) -> SurveillanceState | None:
    if not enabled:
        return None
    state = ctx.market.surveillance(ctx.today)
    if state is None or not state.known:
        ctx.state.notes.append("Surveillance unavailable")
    return state


def _filters(
    ctx: RunContext, c: Candidate, facts: Facts | None
) -> tuple[tuple[str, ...], tuple[str, ...], list[str]]:
    """Failed filters, unreadable filters, and notes, from the fundamentals and pledge reads."""
    cfg = ctx.config.fundamental_gate
    failed: list[str] = []
    unverified: list[str] = []
    gaps: list[str] = []
    if facts is None or facts.fundamentals is None:
        unverified.append("fundamentals")
    else:
        result = gate(facts.fundamentals, cfg)
        failed.extend(result.failed)
        unverified.extend(result.unverified)
        gaps.extend(result.notes)
    if facts is None or facts.pledge_pct is None:
        unverified.append("promoter pledge")
    elif facts.pledge_pct >= cfg.max_promoter_pledge_pct:
        failed.append(f"promoter pledge {facts.pledge_pct}%")
    return tuple(failed), tuple(unverified), gaps


def _evaluate_candidates(
    ctx: RunContext,
    candidates: list[Candidate],
    scores: list[float] | None,
    surveillance: SurveillanceState | None,
    source: str,
    book: bool = True,
) -> list[str]:
    """Rank, check the fundamentals of the labelled names, evaluate and write. Returns the
    names now at ENTRY. With `book` false (coverage too low) nothing is written."""
    cfg = ctx.config
    kept = []
    for c in candidates:
        history = _history(ctx, c.symbol)
        if history is None or not history.weekly:
            continue
        _attach_measures(c, history, cfg)
        c.dropped = post_filter_reason(c, cfg) if history.quality == OK else None
        if c.dropped is None:
            kept.append(c)
    facts = ctx.market.facts([c.symbol for c in kept]) if kept else {}
    entries = []
    for c in rank_candidates(_graded(ctx, kept, facts)):
        history = ctx.histories[c.symbol]
        check = _filters(ctx, c, facts.get(c.symbol))
        if check[0] and c.screen == Q2:
            ctx.state.notes.append(f"{c.symbol}: alert dropped, fails {', '.join(check[0])}")
            continue
        why = _grade(ctx, c, history, facts.get(c.symbol))
        inputs = _entry_inputs(ctx, c, history, scores, surveillance, check, why)
        decision = evaluate_entry(inputs, cfg)
        if decision is None or not book:
            continue
        if decision.verdict in (Verdict.ENTRY, Verdict.ENTRY_REDUCED):
            entries.append(c.symbol)
        _write(ctx, decision, source)
    return entries


def _graded(ctx: RunContext, kept: list[Candidate], facts: dict[str, Facts]) -> list[Candidate]:
    """Attach the fundamental grade. A loss or collapsing profit drops a name, as before."""
    cfg = ctx.config
    out = []
    for c in kept:
        snapshot = facts[c.symbol].fundamentals if c.symbol in facts else None
        found = (
            fundamental_grade(snapshot, cfg.fundamental_grade, cfg.fundamental_gate)
            if snapshot
            else "unknown"
        )
        if found is None:
            ctx.state.notes.append(f"{c.symbol}: dropped, loss or collapsing profit")
            continue
        c.grade = found
        out.append(c)
    return out


def _not_final(ctx: RunContext, candidates: list[Candidate], positions: list[Position]) -> list:
    held = [{"symbol": p.symbol} for p in positions if _unfinished(ctx, p.symbol)]
    waiting = [
        {"symbol": c.symbol, "screen": c.screen, "grade": c.grade}
        for c in candidates
        if _unfinished(ctx, c.symbol)
    ]
    return held + waiting


def _unfinished(ctx: RunContext, symbol: str) -> bool:
    history = ctx.histories.get(symbol)
    return history is not None and not history.final


def _capture_alert_bars(ctx: RunContext, already: set[str]) -> list[str]:
    """Counterfactual bars for recent alert names, read from the stored bars."""
    wanted = ctx.tracker.recent_alert_symbols(ctx.today, ctx.config.output.alert_recent_weeks)
    return [s for s in wanted if s not in already and _history(ctx, s)]


def _begin(ctx: RunContext, run_type: str, data_as_of: dt.date, **notes: Any) -> None:
    cfg = ctx.config
    if ctx.tracker.conn is not None:
        check_mirror(cfg.ledger_mirror, ctx.tracker)
    ctx.excluded = ctx.tracker.excluded_signal_ids()
    ctx.tracker.guard(run_type, data_as_of, cfg.output.run_max_minutes)
    ctx.run_id = ctx.tracker.open_run(
        run_type,
        ctx.trigger_id,
        ctx.session_id,
        data_as_of,
        ctx.version,
        ctx.sha256,
        cfg.config_date,
        ctx.notes(**notes),
    )


def _summary(ctx: RunContext, lead: str) -> str:
    state = ctx.state
    parts = [lead, f"Signals: {json.dumps(state.counts, sort_keys=True)}."]
    if state.notes:
        parts.append("Notes: " + " | ".join(state.notes) + ".")
    if state.problems:
        parts.append("Problems: " + " | ".join(state.problems) + ".")
    return " ".join(parts)


def _calls(ctx: RunContext) -> dict[str, Any]:
    return ctx.market.usage() if ctx.market else {}


def _prepare(ctx: RunContext) -> None:
    prepared = ctx.market.prepare(ctx.today)
    ctx.state.notes.extend(prepared.notes)
    for problem in prepared.problems:
        ctx.state.partial(problem)


def _labelled(ctx: RunContext, names: list[str], held: set[str]) -> list[Candidate]:
    """Trigger and alert names among those with readable bars; held names are not candidates."""
    out = []
    for symbol in names:
        history = _history(ctx, symbol)
        if history is None or not history.weekly or symbol in held:
            continue
        t = len(history.weekly) - 1
        metrics = compute_metrics(history.weekly, t, ctx.config.indicators, ctx.config.data)
        found = label(metrics, ctx.config)
        if found:
            out.append(Candidate(symbol, found, "unknown", None))
    return out


def run_full_scan(ctx: RunContext) -> RunState:
    cfg, state = ctx.config, ctx.state
    _begin(ctx, WEEKLY_SCAN, ctx.today)
    candidates: list[Candidate] = []
    positions: list[Position] = []
    extra: dict[str, Any] = {}
    _prepare(ctx)
    eligible = ctx.market.eligible(ctx.today)
    if eligible is None:
        state.fail("market cap file unavailable: no universe, nothing evaluated")
        ctx.tracker.close_run(
            ctx.run_id, state.status, _summary(ctx, f"Full scan {ctx.today}."), _calls(ctx)
        )
        return state
    positions = _positions(ctx)
    held = {p.symbol for p in positions}
    near = ctx.market.near_high(eligible, ctx.today)
    for symbol in sorted(held | set(near)):
        _history(ctx, symbol)
    report = UniverseReport(
        eligible=len(eligible),
        near_high=len(near),
        evaluated=sum(1 for s in near if s in ctx.histories),
        failed=sorted(ctx.failed - held),
    )
    state.coverage = report.coverage
    state.notes.append(
        f"Universe: {report.eligible} eligible, {report.near_high} near a high, "
        f"{report.evaluated} read, {len(report.failed)} failed"
    )
    enough = report.coverage is None or report.coverage * PERCENT >= cfg.universe.min_coverage_pct
    if not enough:
        state.partial(
            f"Coverage {report.coverage:.0%} below {cfg.universe.min_coverage_pct:.0f}%: "
            f"no entry booked; failed {', '.join(report.failed)}"
        )
    _upsert(ctx, sorted(held))
    ctx.tracker.process_ledger(ctx.calendar.last_session_on_or_before(ctx.today))
    ctx.tracker.commit()
    positions = _positions(ctx)

    candidates = _labelled(ctx, near, held)
    state.notes.append(
        f"Labelled: {sum(c.screen == Q1 for c in candidates)} triggers, "
        f"{sum(c.screen == Q2 for c in candidates)} alerts"
    )
    scores = _universe_scores(ctx)
    surveillance = _surveillance(ctx, True)
    for p in positions:
        decision = _holding_decision(ctx, p, True, surveillance)
        if decision is not None:
            _write(ctx, decision, WEEKLY_SCAN)
    entries = _evaluate_candidates(ctx, candidates, scores, surveillance, WEEKLY_SCAN, enough)
    bars_for = sorted({*held, *entries})
    _upsert(ctx, [s for s in bars_for if s not in held])
    _upsert(ctx, _capture_alert_bars(ctx, set(bars_for)))
    ctx.tracker.process_ledger(ctx.calendar.last_session_on_or_before(ctx.today))
    ctx.tracker.commit()

    written = write_trade_reviews(ctx.tracker, ctx.run_id, ctx.today, cfg.reviews)
    write_weekly_review(
        ctx.tracker,
        ctx.run_id,
        ctx.today,
        cfg.ledger_mirror.paper_capital,
        written,
        f"Full scan {ctx.today}.",
        cfg.output.price_decimals,
    )
    ctx.tracker.commit()
    extra[NOT_FINAL] = _not_final(ctx, candidates, positions)
    ctx.tracker.close_run(
        ctx.run_id,
        state.status,
        _summary(ctx, f"Full scan {ctx.today}."),
        _calls(ctx),
        ctx.notes(**extra),
    )
    return state


def run_midweek(ctx: RunContext) -> RunState:
    cfg, state = ctx.config, ctx.state
    _begin(ctx, MIDWEEK, ctx.today)
    _prepare(ctx)
    rows = ctx.tracker.friday_rows(ctx.today, cfg.midweek.state_max_age_days)
    items, stale = read_friday_state(rows, ctx.today, ctx.excluded, cfg.midweek.state_max_age_days)
    if stale:
        state.notes.append("No full-scan signals in range: open positions only")
    positions = _positions(ctx)
    held = {p.symbol for p in positions}
    tracked = [i for i in items if i.symbol not in held]

    for p in positions:
        _history(ctx, p.symbol)
    _upsert(ctx, sorted(held))
    ctx.tracker.process_ledger(ctx.calendar.last_session_on_or_before(ctx.today))
    ctx.tracker.commit()
    positions = _positions(ctx)

    for p in positions:
        decision = _holding_decision(ctx, p, False, None)
        if decision is not None:
            _write(ctx, decision, MIDWEEK)
    for item in tracked:
        history = _history(ctx, item.symbol)
        if history is None or not history.weekly:
            continue
        t = len(history.weekly) - 1
        metrics = compute_metrics(history.weekly, t, cfg.indicators, cfg.data)
        turnover = median_turnover_cr(history.daily, cfg.indicators.turnover_sessions)
        decision = evaluate_midweek(
            item,
            history.weekly[t],
            metrics,
            history.daily,
            ctx.today,
            cfg,
            liquidity_tier(turnover, cfg.indicators),
        )
        _write(ctx, decision, MIDWEEK)
    known = {i.symbol for i in items} | held
    names = [n for n in ctx.market.new_highs(ctx.today) if n not in known]
    if names:
        shown = names[: cfg.midweek.new_high_limit]
        state.notes.append(f"New highs, not on Friday's list: {', '.join(shown)}")
    ctx.tracker.process_ledger(ctx.calendar.last_session_on_or_before(ctx.today))
    ctx.tracker.commit()
    ctx.tracker.close_run(
        ctx.run_id, state.status, _summary(ctx, f"Check-in {ctx.today}."), _calls(ctx)
    )
    return state


def run_late_sweep(ctx: RunContext) -> RunState:
    """Only the symbols whose bar was not final at the full scan, through the idempotent path."""
    state = ctx.state
    last = ctx.tracker.last_run(WEEKLY_SCAN)
    pending = json.loads(last["notes"]).get(NOT_FINAL, []) if last else []
    if not pending:
        state.notes.append("Nothing to sweep")
        return state
    ctx.today = last["data_as_of"]
    _begin(ctx, ADHOC, ctx.today, swept=[p["symbol"] for p in pending])
    _prepare(ctx)
    positions = {p.symbol: p for p in _positions(ctx)}
    eligible = ctx.market.eligible(ctx.today) or []
    scores = _universe_scores(ctx) if eligible else None
    surveillance = _surveillance(ctx, True)
    candidates = []
    for item in pending:
        symbol = item["symbol"]
        if symbol in positions:
            _history(ctx, symbol)
            decision = _holding_decision(ctx, positions[symbol], True, surveillance)
            if decision is not None:
                _write(ctx, decision, WEEKLY_SCAN)
        elif "screen" in item:
            candidates.append(Candidate(symbol, item["screen"], item["grade"], None))
    _evaluate_candidates(ctx, candidates, scores, surveillance, WEEKLY_SCAN)
    ctx.tracker.process_ledger(ctx.calendar.last_session_on_or_before(ctx.today))
    ctx.tracker.commit()
    ctx.tracker.close_run(
        ctx.run_id, state.status, _summary(ctx, f"Late sweep {ctx.today}."), _calls(ctx)
    )
    return state


RUNNERS = {
    WEEKLY_SCAN: run_full_scan,
    MIDWEEK: run_midweek,
}


def audit_record(ctx: RunContext, mode: str, run_ref: str) -> AuditRecord:
    state = ctx.state
    return AuditRecord(
        run_ref=run_ref,
        mode=mode,
        data_date=ctx.today.isoformat(),
        status=state.status,
        coverage=state.coverage,
        report={
            "live_writes": ctx.tracker.live,
            "version": ctx.version,
            "config_sha256": ctx.sha256,
            "prompt_sha256": ctx.grader.prompt_sha256 if ctx.grader else None,
            "verdicts": state.verdicts,
            "counts": state.counts,
            "notes": state.notes,
            "errors": state.problems,
        },
    )


def execute(ctx: RunContext, runner, rows_path: Path | None = None) -> RunState:
    """Always closes the run: a crash rolls back the open work and records why."""
    try:
        state = runner(ctx)
    except Exception as exc:
        logger.exception("run failed")
        ctx.tracker.rollback()
        if ctx.run_id:
            ctx.tracker.close_run(ctx.run_id, FAILED, f"Failed: {exc}", _calls(ctx))
        ctx.state.status = FAILED
        ctx.state.problems.append(str(exc.__class__.__name__))
        state = ctx.state
    if rows_path is not None:
        rows_path.parent.mkdir(parents=True, exist_ok=True)
        rows_path.write_text(
            json.dumps(ctx.tracker.outbox, indent=1, sort_keys=True, default=str), "utf-8"
        )
    return state


__all__ = [
    "ADHOC",
    "FAILED",
    "MIDWEEK",
    "PARTIAL",
    "RUNNERS",
    "SUCCEEDED",
    "UNCHANGED",
    "WEEKLY_SCAN",
    "RunContext",
    "RunState",
    "asof_date",
    "audit_record",
    "decide_mode",
    "execute",
    "resolve_run",
    "run_full_scan",
    "run_late_sweep",
    "run_midweek",
]
