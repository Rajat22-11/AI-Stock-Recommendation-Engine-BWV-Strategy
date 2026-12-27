"""Whole runs against a fake API: mode selection, ledger order, shedding, failure and reruns."""

from __future__ import annotations

import datetime as dt
import os
from dataclasses import replace
from pathlib import Path

import psycopg
import pytest
import yaml

from breakout_runner.client.endpoints import PriceBar
from breakout_runner.client.http import ServiceUnavailable
from breakout_runner.compare import AGREE, DIFFER, ONLY_CLAUDE, compare_rows, render_report
from breakout_runner.data.calendar import TradingCalendar
from breakout_runner.data.market import Facts, Prepared, SymbolBars
from breakout_runner.intake.screens import SurveillanceState
from breakout_runner.orchestrator import (
    FAILED,
    MIDWEEK,
    PARTIAL,
    SUCCEEDED,
    WEEKLY_SCAN,
    RunContext,
    decide_mode,
    execute,
    run_full_scan,
    run_late_sweep,
    run_midweek,
)
from breakout_runner.rules.fundamental_gate import FundamentalSnapshot
from breakout_runner.rules.why_grade import Grade
from breakout_runner.writer.tracker import Tracker

D = dt.date.fromisoformat
FRIDAY = D("2026-11-06")
ROOT = Path(__file__).resolve().parent.parent
URL = os.environ.get("BREAKOUT_TEST_DB_URL")
SCHEMA = Path(__file__).parent / "db" / "tracker_schema.sql"
VERSION = "runner-2026-11-06-abcd1234"
pg = pytest.mark.skipif(not URL, reason="BREAKOUT_TEST_DB_URL is not set")


def weekly_path(last: list[float], volumes: list[float] | None = None) -> list[tuple[float, float]]:
    """Rise, a deep correction, a recovery, a tight base, then the given final weeks."""
    path = [100 + i * 2.5 for i in range(41)]
    path += [200 - i * 3.5 for i in range(20)]
    path += [130 + i * 2.4 for i in range(25)]
    path += [186, 188, 190, 187, 189, 191, 188, 190, 185, 186, 187, 188, 189, 195, 188, 187, 186]
    path += last
    vols = [120000.0] * (len(path) - len(last)) + (volumes or [120000.0] * len(last))
    return list(zip(path, vols, strict=True))


def daily_bars(path: list[tuple[float, float]], through: dt.date = FRIDAY) -> list[PriceBar]:
    monday = D("2026-11-02") - dt.timedelta(weeks=len(path) - 1)
    bars = []
    for w, (close, volume) in enumerate(path):
        for i in range(5):
            day = monday + dt.timedelta(weeks=w, days=i)
            if day > through:
                continue
            bars.append(
                PriceBar(
                    date=day.isoformat(),
                    open=close,
                    high=round(close * 1.01, 2),
                    low=round(close * 0.99, 2),
                    close=close,
                    raw_close=close,
                    volume=int(volume),
                )
            )
    return bars


BREAKOUT = weekly_path([215.0], [300000.0])
ALERT = weekly_path([189.0], [80000.0])
SECOND_WEEK = weekly_path([205.0, 208.0], [300000.0, 300000.0])
FALLEN = weekly_path([120.0])


GOOD = FundamentalSnapshot(
    "GOOD",
    is_lender=False,
    debt_to_equity=0.5,
    roce_pct=25.0,
    profit_growth_pct=25.0,
    sales_growth_pct=20.0,
    profit_qtr_cr=50.0,
)


class FakeMarket:
    """Stands in for the archive, the stored bars, MCapital and Vigil."""

    def __init__(self, bars=None, *, facts=None, new_highs=(), failing=(), through=None):
        self.paths = bars or {}
        self.facts_by_symbol = facts or {}
        self.new = list(new_highs)
        self.failing = set(failing)
        self.through = through or {}
        self.calls: list[str] = []
        self.prepared = Prepared()
        self.universe = None

    def prepare(self, today):
        self.calls.append("prepare")
        return self.prepared

    def eligible(self, today):
        self.calls.append("eligible")
        return self.universe if self.universe is not None else sorted(self.paths)

    def near_high(self, eligible, today):
        return sorted(eligible)

    def bars(self, symbol, today):
        self.calls.append(f"bars:{symbol}")
        if symbol in self.failing:
            raise ServiceUnavailable("stored bars unreadable")
        if symbol not in self.paths:
            return None
        return SymbolBars(daily_bars(self.paths[symbol], self.through.get(symbol, FRIDAY)))

    def rs_scores(self, today):
        return [float(i) for i in range(100)]

    def facts(self, symbols):
        self.calls.append("facts")
        return {
            s: self.facts_by_symbol.get(s, Facts(replace(GOOD, symbol=s), 0.0)) for s in symbols
        }

    def surveillance(self, today):
        return SurveillanceState(True, {})

    def new_highs(self, today):
        return list(self.new)

    def usage(self):
        return {"fake": 1}


class FakeGrader:
    prompt_sha256 = "prompt-hash"

    def __init__(self, grade="A"):
        self.answer = grade
        self.seen: list[str] = []

    def grade(self, symbol, evidence):
        self.seen.append(symbol)
        return Grade(self.answer, "Order win.", "order")


def context(cfg, market, tracker, today=FRIDAY, calendar=None, grader=None):
    return RunContext(
        config=cfg,
        market=market,
        tracker=tracker,
        calendar=calendar or TradingCalendar([]),
        today=today,
        now=dt.datetime(2026, 11, 6, 14, 0, tzinfo=dt.UTC),
        version=VERSION,
        sha256="abcd",
        trigger_id="ci",
        session_id="1",
        grader=grader or FakeGrader(),
    )


def shadow():
    return Tracker(None, live=False)


def signals(tracker):
    return {r["symbol"]: r for r in tracker.outbox.get("signals", [])}


# Mode selection, with the date standing in for a faked clock.
def test_friday_is_a_full_scan_and_thursday_a_check_in(cfg):
    cal = TradingCalendar([])
    assert decide_mode(FRIDAY, cal, cfg) == WEEKLY_SCAN
    assert decide_mode(D("2026-11-05"), cal, cfg) == MIDWEEK


def test_friday_holiday_moves_the_scan_to_thursday(cfg):
    cal = TradingCalendar([FRIDAY])
    assert decide_mode(D("2026-11-05"), cal, cfg) == WEEKLY_SCAN
    assert decide_mode(FRIDAY, cal, cfg) is None


def test_weekend_and_mid_week_holiday_skip(cfg):
    assert decide_mode(D("2026-11-07"), TradingCalendar([]), cfg) is None
    assert decide_mode(D("2026-11-04"), TradingCalendar([D("2026-11-04")]), cfg) is None


def test_unconfigured_weekday_skips(cfg):
    schedule = cfg.schedule.model_copy(update={"midweek_days": ["TUE"]})
    config = cfg.model_copy(update={"schedule": schedule})
    assert decide_mode(D("2026-11-03"), TradingCalendar([]), config) == MIDWEEK
    assert decide_mode(D("2026-11-04"), TradingCalendar([]), config) is None


def test_full_scan_writes_entry_and_alert_without_touching_a_database(cfg):
    tracker = shadow()
    market = FakeMarket({"NEW": BREAKOUT, "NEAR": ALERT})
    state = execute(context(cfg, market, tracker), run_full_scan)
    rows = signals(tracker)
    assert state.status == SUCCEEDED, state.problems
    assert rows["NEW"]["verdict"] == "ENTRY" and rows["NEW"]["provisional"] is False
    assert rows["NEW"]["window_start"] == D("2026-11-09")
    assert rows["NEW"]["window_end"] == D("2026-11-12")
    assert rows["NEW"]["why_grade"] == "A" and rows["NEW"]["why_text"] == "Order win."
    assert rows["NEW"]["size_pct"] == 5.0  # thinly traded: half
    assert "prompt-hash" in tracker.outbox["runs"][0]["notes"]
    assert rows["NEAR"]["verdict"] == "WAIT_ALERT"
    assert len(tracker.outbox["ledger_calls"]) == 2
    assert len(tracker.outbox["signal_rationale"]) == 2
    assert tracker.outbox["runs"][0]["status"] == SUCCEEDED
    assert tracker.outbox["reviews"][0]["period"] == "weekly"


def test_a_breakout_the_old_screens_would_miss_is_still_evaluated(cfg):
    """No screen decides who is looked at: any eligible name that closes above its pivot is."""
    tracker = shadow()
    market = FakeMarket({"ODD": BREAKOUT})
    execute(context(cfg, market, tracker), run_full_scan)
    assert signals(tracker)["ODD"]["verdict"] == "ENTRY"


def test_the_run_reports_universe_coverage(cfg):
    tracker = shadow()
    state = execute(
        context(cfg, FakeMarket({"NEW": BREAKOUT, "NEAR": ALERT}), tracker), run_full_scan
    )
    assert state.coverage == 1.0
    assert any("Universe: 2 eligible, 2 near a high, 2 read, 0 failed" in n for n in state.notes)
    assert any("Labelled: 1 triggers, 1 alerts" in n for n in state.notes)


def test_a_failing_symbol_is_listed_and_the_run_ends_partial(cfg):
    tracker = shadow()
    market = FakeMarket({"NEW": BREAKOUT, "BAD": BREAKOUT}, failing={"BAD"})
    state = execute(context(cfg, market, tracker), run_full_scan)
    assert state.status == PARTIAL
    assert any("BAD" in p for p in state.problems)


def test_low_coverage_books_nothing(cfg):
    """One failure in ten is 90 percent: at the limit it books; two in ten does not."""
    paths = {f"S{i}": BREAKOUT for i in range(10)}
    ok = execute(context(cfg, FakeMarket(paths, failing={"S0"}), shadow()), run_full_scan)
    assert ok.status == PARTIAL and ok.counts, "90 percent read still books"
    tracker = shadow()
    low = execute(context(cfg, FakeMarket(paths, failing={"S0", "S1"}), tracker), run_full_scan)
    assert low.status == PARTIAL and not low.counts
    assert signals(tracker) == {}
    assert any("below 90%" in p for p in low.problems)


def test_a_name_failing_the_pledge_filter_is_wait_with_the_filter_named(cfg):
    tracker = shadow()
    market = FakeMarket({"PLEDGED": BREAKOUT}, facts={"PLEDGED": Facts(GOOD, 12.0)})
    execute(context(cfg, market, tracker), run_full_scan)
    row = signals(tracker)["PLEDGED"]
    assert row["verdict"] == "WAIT" and row["raw"]["rules_fired"] == ["F-01"]
    assert "promoter pledge 12.0%" in row["note"] if "note" in row else True


def test_an_unreadable_filter_keeps_the_name_at_half_size(cfg):
    tracker = shadow()
    market = FakeMarket({"BLIND": BREAKOUT}, facts={"BLIND": Facts(None, None)})
    execute(context(cfg, market, tracker), run_full_scan)
    row = signals(tracker)["BLIND"]
    assert row["verdict"] == "ENTRY_REDUCED"


def test_a_failing_alert_is_dropped_not_written(cfg):
    tracker = shadow()
    market = FakeMarket({"NEAR": ALERT}, facts={"NEAR": Facts(GOOD, 15.0)})
    state = execute(context(cfg, market, tracker), run_full_scan)
    assert "NEAR" not in signals(tracker)
    assert any("NEAR: alert dropped" in n for n in state.notes)


def test_second_week_breakout_is_a_wait(cfg):
    tracker = shadow()
    execute(context(cfg, FakeMarket({"TWICE": SECOND_WEEK}), tracker), run_full_scan)
    assert signals(tracker)["TWICE"]["verdict"] == "WAIT"
    assert signals(tracker)["TWICE"]["raw"]["rules_fired"] == ["S1-14"]


def test_a_failed_archive_day_ends_partial(cfg):
    tracker = shadow()
    market = FakeMarket({"NEW": BREAKOUT})
    market.prepared = Prepared(problems=["archive days still missing: 1, oldest 2026-11-05"])
    state = execute(context(cfg, market, tracker), run_full_scan)
    assert state.status == PARTIAL and any("archive days" in p for p in state.problems)


def test_no_market_cap_file_means_no_universe_and_a_failed_run(cfg):
    market = FakeMarket({"NEW": BREAKOUT})
    market.universe = None
    market.eligible = lambda today: None
    tracker = shadow()
    state = execute(context(cfg, market, tracker), run_full_scan)
    assert state.status == FAILED and signals(tracker) == {}
    assert tracker.outbox["runs"][0]["status"] == FAILED


def test_incomplete_friday_bar_is_listed_for_the_late_sweep(cfg):
    tracker = shadow()
    market = FakeMarket({"LATE": BREAKOUT}, through={"LATE": D("2026-11-05")})
    execute(context(cfg, market, tracker), run_full_scan)
    row = signals(tracker)["LATE"]
    assert row["verdict"] == "WAIT" and row["provisional"] is True
    assert '"not_final"' in tracker.outbox["runs"][0]["notes"]
    assert '"LATE"' in tracker.outbox["runs"][0]["notes"]


# Mid-week
def friday_row(symbol, trigger=197.0, verdict="WAIT_ALERT", sid=1):
    return {
        "id": sid,
        "symbol": symbol,
        "verdict": verdict,
        "signal_date": D("2026-10-30"),
        "alert_trigger": trigger,
        "pivot": trigger,
        "stop": 180.0,
        "req_vol_abs": 500000,
        "setup": "A_base",
    }


class ReadTracker(Tracker):
    def __init__(self, friday=(), positions=(), last=None):
        super().__init__(None, live=False)
        self.friday = list(friday)
        self.positions = list(positions)
        self.last = last

    def friday_rows(self, today, max_age_days):
        return self.friday

    def position_rows(self):
        return self.positions

    def book_started_on(self):
        return D("2026-10-04")

    def last_run(self, run_type):
        return self.last


def position(symbol="HELD"):
    return {
        "position_id": 1,
        "signal_id": 9,
        "symbol": symbol,
        "status": "open",
        "signal_date": D("2026-10-30"),
        "pivot": 170.0,
        "fill_date": D("2026-11-02"),
        "fill_price": 175.0,
        "qty_initial": 100,
        "qty_open": 100,
        "avg_cost": 175.0,
        "stop_current": 161.0,
        "trim_price": 218.75,
        "trimmed": False,
    }


def test_check_in_is_provisional_and_runs_no_universe_scan(cfg):
    tracker = ReadTracker([friday_row("NEAR")], [position()])
    today = D("2026-11-04")
    market = FakeMarket({"NEAR": ALERT, "HELD": ALERT}, through={"NEAR": today, "HELD": today})
    state = execute(context(cfg, market, tracker, today=today), run_midweek)
    rows = signals(tracker)
    assert state.status == SUCCEEDED, state.problems
    assert "eligible" not in market.calls and "facts" not in market.calls
    assert rows["NEAR"]["provisional"] is True and rows["NEAR"]["source"] == MIDWEEK
    assert rows["HELD"]["provisional"] is True and rows["HELD"]["verdict"] == "HOLD"


def test_check_in_reads_every_tracked_name_from_the_stored_bars(cfg):
    friday = [friday_row(f"N{i}", sid=i + 1) for i in range(4)]
    today = D("2026-11-04")
    paths = {f"N{i}": ALERT for i in range(4)}
    market = FakeMarket(paths, through={n: today for n in paths})
    execute(context(cfg, market, ReadTracker(friday), today=today), run_midweek)
    assert sum(c.startswith("bars:") for c in market.calls) == 4


def test_stale_friday_state_covers_positions_only(cfg):
    tracker = ReadTracker([], [position()])
    today = D("2026-11-04")
    market = FakeMarket({"HELD": ALERT}, through={"HELD": today})
    state = execute(context(cfg, market, tracker, today=today), run_midweek)
    assert any("open positions only" in n for n in state.notes)
    assert set(signals(tracker)) == {"HELD"}


def test_new_high_names_are_marked_as_not_from_friday(cfg):
    tracker = ReadTracker([friday_row("NEAR")])
    today = D("2026-11-04")
    market = FakeMarket({"NEAR": ALERT}, new_highs=["FRESH", "NEAR"], through={"NEAR": today})
    state = execute(context(cfg, market, tracker, today=today), run_midweek)
    assert any("not on Friday's list: FRESH" in n and "NEAR" not in n for n in state.notes)


# Late sweep
def test_sweep_with_nothing_pending_spends_nothing(cfg):
    tracker = ReadTracker(last={"notes": '{"not_final": []}', "data_as_of": FRIDAY})
    market = FakeMarket()
    state = execute(context(cfg, market, tracker, today=D("2026-11-07")), run_late_sweep)
    assert market.calls == [] and state.notes == ["Nothing to sweep"]


def test_sweep_evaluates_only_the_listed_symbols(cfg):
    notes = '{"not_final": [{"symbol": "LATE", "screen": "Q1", "grade": "A"}]}'
    tracker = ReadTracker(last={"notes": notes, "data_as_of": FRIDAY})
    market = FakeMarket({"LATE": BREAKOUT, "OTHER": BREAKOUT})
    state = execute(context(cfg, market, tracker, today=D("2026-11-07")), run_late_sweep)
    assert state.status == SUCCEEDED, state.problems
    assert "bars:LATE" in market.calls and "bars:OTHER" not in market.calls
    row = signals(tracker)["LATE"]
    assert row["verdict"] == "ENTRY" and row["signal_date"] == FRIDAY


# Against the tracker's real ledger
@pytest.fixture
def conn():
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute("drop schema public cascade")
        admin.execute("create schema public")
        admin.execute(SCHEMA.read_text("utf-8"))
    connection = psycopg.connect(URL)
    yield connection
    connection.close()


def _count(conn, table):
    found = conn.execute(f"select count(*) from {table}").fetchone()[0]
    conn.commit()
    return found


@pg
def test_live_run_then_rerun_inserts_no_new_signals(conn, cfg):
    tracker = Tracker(conn, live=True)
    market = FakeMarket({"NEW": BREAKOUT, "NEAR": ALERT})
    state = execute(context(cfg, market, tracker), run_full_scan)
    assert state.status == SUCCEEDED, state.problems
    assert _count(conn, "signals") == 2 and _count(conn, "signal_rationale") == 2
    assert _count(conn, "reviews") == 1 and _count(conn, "skill_versions") == 1
    ledger = conn.execute("select value #>> '{}' from config where key = 'processed_through'")
    assert ledger.fetchone()[0] == "2026-11-06"
    conn.commit()

    again = Tracker(conn, live=True)
    second = execute(context(cfg, FakeMarket(market.paths), again), run_full_scan)
    assert second.counts == {"unchanged": 1}  # NEW is now a pending position
    assert _count(conn, "signals") == 2


@pg
def test_second_ledger_call_is_skipped_when_signals_fail(conn, cfg):
    tracker = Tracker(conn, live=True)
    calls = []
    original = tracker.process_ledger
    tracker.process_ledger = lambda through: (calls.append(through), original(through))[1]

    def fail(*args, **kwargs):
        raise RuntimeError("signals table unavailable")

    tracker.write_signal = fail
    market = FakeMarket({"NEW": BREAKOUT})
    state = execute(context(cfg, market, tracker), run_full_scan)
    assert state.status == FAILED and len(calls) == 1
    found = conn.execute("select status, summary from runs").fetchone()
    conn.commit()
    assert found[0] == "failed" and "signals table unavailable" in found[1]
    assert _count(conn, "signals") == 0


@pg
def test_ledger_mismatch_aborts_before_any_write(conn, cfg):
    conn.execute("update config set value = '9' where key = 'stop_cap_pct'")
    conn.commit()
    tracker = Tracker(conn, live=True)
    market = FakeMarket({"NEW": BREAKOUT})
    state = execute(context(cfg, market, tracker), run_full_scan)
    assert state.status == FAILED and market.calls == []
    assert _count(conn, "runs") == 0


@pg
def test_real_ledger_fills_an_entry_booked_at_scan_time(conn, cfg):
    tracker = Tracker(conn, live=True)
    market = FakeMarket({"NEW": BREAKOUT})
    execute(context(cfg, market, tracker), run_full_scan)
    conn.execute(
        "insert into price_bars values ('NEW', '2026-11-09', 220, 222, 218, 221, 1000, 't')"
    )
    conn.commit()
    conn.execute("select process_ledger('2026-11-09')")
    row = conn.execute("select status, fill_price, stop_current from positions").fetchone()
    conn.commit()
    assert row[0] == "open" and float(row[1]) == 220.0 and float(row[2]) == 202.4


# Shadow report
def test_compare_reports_each_kind_of_difference(cfg):
    runner = [
        {"symbol": "A", "verdict": "ENTRY", "stop": 100.0, "raw": {"rules_fired": ["S1-03"]}},
        {
            "symbol": "B",
            "verdict": "WAIT",
            "vol_mult": 1.8,
            "raw": {"rules_fired": ["S1-07"]},
        },
    ]
    claude = [
        {"symbol": "A", "verdict": "ENTRY_REDUCED", "stop": 100.5},
        {"symbol": "B", "verdict": "ENTRY_REDUCED", "vol_mult": 1.8},
        {"symbol": "C", "verdict": "HOLD"},
    ]
    report = {r.symbol: r for r in compare_rows(runner, claude, cfg)}
    assert report["A"].status == AGREE
    assert report["B"].status == DIFFER and report["B"].rules == ("S1-07",)
    assert report["C"].status == ONLY_CLAUDE
    text = render_report(list(report.values()))
    assert text.startswith("1 of 3") and "S1-07" in text


def test_only_triggered_breakouts_are_graded(cfg):
    grader = FakeGrader("C")
    market = FakeMarket({"NEW": BREAKOUT, "NEAR": ALERT})
    tracker = shadow()
    execute(context(cfg, market, tracker, grader=grader), run_full_scan)
    assert grader.seen == ["NEW"]
    assert signals(tracker)["NEW"]["verdict"] == "ENTRY_REDUCED"
    assert signals(tracker)["NEAR"]["why_grade"] is None


def test_scheduled_workflow_is_a_dry_run_unless_the_live_switch_is_set(cfg):
    path = ROOT / ".github" / "workflows" / "run.yml"
    workflow = yaml.safe_load(path.read_text("utf-8"))
    triggers = workflow[True] if True in workflow else workflow["on"]
    assert "schedule" in triggers and "workflow_dispatch" in triggers
    step = next(s for s in workflow["jobs"]["run"]["steps"] if s.get("name") == "Run")
    script = step["run"]
    # The default is a dry run; only the LIVE_WRITES variable (scheduled) or an unticked
    # dry_run box (manual) clears it.
    assert script.startswith('dry="--dry-run"')
    assert step["env"]["LIVE_VARIABLE"] == "${{ vars.LIVE_WRITES }}"
    assert '[ "$LIVE_VARIABLE" = true ] && dry=""' in script
