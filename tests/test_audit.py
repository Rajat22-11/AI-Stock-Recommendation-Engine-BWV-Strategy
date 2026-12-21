import datetime as dt
from zoneinfo import ZoneInfo

import pytest

from breakout_runner import cli
from breakout_runner.data.calendar import TradingCalendar
from breakout_runner.writer.audit import AuditRecord, write_audit
from conftest import ROOT
from test_orchestrator import ALERT, BREAKOUT, URL, FakeGrader, FakeMarket, conn, pg

__all__ = ["conn"]
MIGRATION = ROOT / "migrations" / "001_runner_audit.sql"
FRIDAY_EVENING = dt.datetime(2026, 11, 6, 19, 30, tzinfo=ZoneInfo("Asia/Kolkata"))


@pytest.fixture
def audited(conn, monkeypatch, tmp_path):
    conn.execute(MIGRATION.read_text("utf-8"))
    conn.commit()
    market = FakeMarket({"NEW": BREAKOUT, "NEAR": ALERT})
    monkeypatch.setenv(cli.DB_URL_ENV, URL)
    monkeypatch.setenv(cli.GITHUB_RUN_ENV, "gh-1")
    monkeypatch.setattr(cli, "_market", lambda config, calendar, nse: market)
    monkeypatch.setattr(cli, "_calendar", lambda day, config: (TradingCalendar([]), None))
    monkeypatch.setattr(cli, "_grader", lambda config, path: FakeGrader())
    monkeypatch.setattr(cli, "NseArchive", lambda *args: None)  # no network in tests
    monkeypatch.setattr(cli, "_now", lambda config: FRIDAY_EVENING)
    monkeypatch.setattr(cli, "OUT_DIR", tmp_path)
    return conn


def stored(conn):
    rows = conn.execute(
        "select run_ref, mode, data_date, status, report from runner_audit order by id"
    ).fetchall()
    conn.commit()
    return rows


def count(conn, table):
    found = conn.execute(f"select count(*) from {table}").fetchone()[0]
    conn.commit()
    return found


@pg
def test_shadow_run_adds_one_audit_row_and_no_tracker_row(audited):
    assert cli.run(cli.DEFAULT_CONFIG, "auto", True, None) == 0
    ((run_ref, mode, day, status, report),) = stored(audited)
    assert (run_ref, mode, status) == ("gh-1", "weekly_scan", "succeeded")
    assert day == dt.date(2026, 11, 6)
    assert report["live_writes"] is False and report["prompt_sha256"] == "prompt-hash"
    entry = next(v for v in report["verdicts"] if v["symbol"] == "NEW")
    assert entry["verdict"] == "ENTRY" and entry["pivot"] and entry["vol_mult"]
    assert entry["why_grade"] == "A" and "data_gaps" in entry
    for table in ("signals", "runs", "positions", "price_bars", "reviews"):
        assert count(audited, table) == 0


@pg
def test_a_run_that_cannot_start_is_recorded_as_failed(audited, monkeypatch):
    def unreachable(day, config):
        raise TimeoutError("secret-bearing detail")

    monkeypatch.setattr(cli, "_calendar", unreachable)
    with pytest.raises(TimeoutError):
        cli.run(cli.DEFAULT_CONFIG, "auto", True, None)
    ((_, mode, _, status, report),) = stored(audited)
    assert (mode, status, report["errors"]) == ("auto", "failed", ["TimeoutError"])
    assert "secret" not in str(report)


@pg
def test_a_run_that_fails_part_way_is_recorded_as_failed(audited, monkeypatch):
    def broken(self, symbol, today):
        raise RuntimeError("boom")

    monkeypatch.setattr(FakeMarket, "bars", broken)
    assert cli.run(cli.DEFAULT_CONFIG, "auto", True, None) == 1
    ((_, _, _, status, report),) = stored(audited)
    assert status == "failed" and report["errors"] == ["RuntimeError"]


@pg
def test_no_audit_flag_writes_nothing(audited):
    cli.run(cli.DEFAULT_CONFIG, "auto", True, None, audit=False)
    assert stored(audited) == []


def test_unreachable_database_does_not_raise():
    record = AuditRecord("x", "weekly_scan", None, "failed", None, {})
    assert write_audit("postgresql://nobody@127.0.0.1:1/none?connect_timeout=1", record) is False
