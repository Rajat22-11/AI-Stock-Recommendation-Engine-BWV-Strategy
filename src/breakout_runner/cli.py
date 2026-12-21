"""Command line entry. `check-config` validates locally and makes no network call."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
from dotenv import find_dotenv, load_dotenv

from .client.gemini import GeminiClient
from .client.mcapital import McapitalClient
from .client.nse import NseArchive
from .client.vigil import VigilClient
from .compare import compare_rows, render_report
from .config.ledger import sync_mirror
from .config.loader import ConfigError, load_config
from .data.archive_sync import backfill_bars
from .data.calendar import TradingCalendar, load_calendar
from .data.market import ArchiveMarket
from .orchestrator import (
    FAILED,
    PARTIAL,
    RUNNERS,
    SUCCEEDED,
    RunContext,
    asof_date,
    audit_record,
    execute,
    resolve_run,
    run_late_sweep,
)
from .rules.why_grade import Grader
from .writer.audit import AuditRecord, write_audit
from .writer.bars_store import BarsStore
from .writer.tracker import Tracker

DEFAULT_CONFIG = Path("config/breakout.config.yaml")
CALENDAR_CACHE = Path(".cache/calendar.json")
OUT_DIR = Path("out")
DB_URL_ENV = "SUPABASE_DB_URL"
AUTO = "auto"
SWEEP = "sweep"
MODES = (AUTO, "weekly_scan", "midweek_checkin", SWEEP)
GITHUB_RUN_ENV = "GITHUB_RUN_ID"
GITHUB_WORKFLOW_ENV = "GITHUB_WORKFLOW"


def _is_set(name: str) -> bool:
    return bool(os.environ.get(name, "").strip())


def check_config(path: Path, *, keys_required: bool = True) -> int:
    """Validates the file and names which variables are set. Values are never printed."""
    try:
        config, sha, version = load_config(path)
    except ConfigError as exc:
        print(f"config invalid: {exc}", file=sys.stderr)
        return 1
    print(f"config ok: {version} (sha256 {sha})")
    mcapital_keys = config.sources.mcapital.key_envs
    required = [DB_URL_ENV]
    for name in [*mcapital_keys, DB_URL_ENV]:
        print(f"  {name}: {'set' if _is_set(name) else 'NOT SET'}")
    graders = [name for name in config.grading.key_envs if _is_set(name)]
    for name in config.grading.key_envs:
        print(f"  {name}: {'set' if name in graders else 'NOT SET'}")
    missing = [name for name in required if not _is_set(name)]
    if not any(_is_set(name) for name in mcapital_keys):
        missing.append(mcapital_keys[0])
    if keys_required and (missing or not graders):
        print("a required key or database URL is not set", file=sys.stderr)
        return 1
    if len(graders) < len(config.grading.key_envs):
        print(f"warning: {len(graders)} of {len(config.grading.key_envs)} Gemini keys set")
    spare = [name for name in mcapital_keys if not _is_set(name)]
    if spare and len(spare) < len(mcapital_keys):
        print(f"warning: no fallback MCapital key: {', '.join(spare)} not set")
    return 0


def _connect(*, live: bool):
    """Without live writes the session itself is read-only, so a bug cannot reach the book."""
    url = os.environ.get(DB_URL_ENV, "").strip()
    if not url:
        if live:
            raise SystemExit(f"{DB_URL_ENV} is required for live writes")
        return None
    conn = psycopg.connect(url, prepare_threshold=None)
    conn.read_only = not live
    return conn


def _now(config) -> dt.datetime:
    return dt.datetime.now(ZoneInfo(config.schedule.timezone))


def _market(config, calendar: TradingCalendar, nse: NseArchive) -> ArchiveMarket:
    """The stored bars need the database URL: they are kept in their own table, so a dry run
    reads and writes only that table and never a tracker table."""
    url = os.environ.get(DB_URL_ENV, "").strip()
    if not url:
        raise SystemExit(f"{DB_URL_ENV} is required: the daily bars are stored in the database")
    source = config.sources.mcapital
    keys = [os.environ.get(name, "") for name in source.key_envs]
    mcapital = McapitalClient(source, config.http, keys)
    vigil = VigilClient(config.sources.vigil, config.http)
    return ArchiveMarket(config, calendar, nse, BarsStore(url), mcapital, vigil)


def run(
    path: Path,
    mode: str,
    dry_run: bool,
    today: dt.date | None,
    audit: bool = True,
    run_ref: str | None = None,
) -> int:
    """Every attempt leaves an audit record, including one that fails before it can start."""
    audit_url = os.environ.get(DB_URL_ENV, "").strip() if audit else ""
    run_ref = run_ref or os.environ.get(GITHUB_RUN_ENV) or uuid.uuid4().hex
    try:
        return _run(path, mode, dry_run, today, audit_url, run_ref)
    except BaseException as exc:
        if audit_url:
            day = today.isoformat() if today else None
            report = {"errors": [type(exc).__name__], "stage": "before or outside the run"}
            write_audit(audit_url, AuditRecord(run_ref, mode, day, FAILED, None, report))
        raise


def _run(
    path: Path,
    mode: str,
    dry_run: bool,
    today: dt.date | None,
    audit_url: str,
    run_ref: str,
) -> int:
    config, sha, version = load_config(path)
    live = config.shadow.live_writes and not dry_run
    now = _now(config)
    today = today or (asof_date(now, config) if mode == AUTO else now.date())
    conn = _connect(live=live)
    tracker = Tracker(conn, live=live)
    calendar, calendar_note = _calendar(today, config)
    nse = NseArchive(config.sources.nse, config.http)
    selected = mode
    if mode == AUTO:
        selected, today = resolve_run(today, calendar, config)
        if selected is None:
            print(f"{today}: no run scheduled")
            return 0
    ctx = RunContext(
        config=config,
        market=_market(config, calendar, nse),
        tracker=tracker,
        calendar=calendar,
        today=today,
        now=now,
        version=version,
        sha256=sha,
        trigger_id=os.environ.get(GITHUB_WORKFLOW_ENV),
        session_id=run_ref,
        nse=nse,
        grader=_grader(config, path),
    )
    if calendar_note:
        ctx.state.notes.append(calendar_note)
    runner = {SWEEP: run_late_sweep, **RUNNERS}[selected]
    rows_path = None if live else OUT_DIR / f"rows-{selected}-{today.isoformat()}.json"
    state = execute(ctx, runner, rows_path)
    if audit_url and not write_audit(audit_url, audit_record(ctx, selected, run_ref)):
        state.partial("audit record not written")
    print(f"{selected} {today}: {state.status}; {json.dumps(state.counts, sort_keys=True)}")
    for line in [*state.notes, *state.problems]:
        print(f"  {line}")
    if rows_path:
        print(f"  would-be rows: {rows_path}")
    return 0 if state.status == SUCCEEDED else 1


def _grader(config, config_path: Path) -> Grader:
    prompt = (config_path.resolve().parent.parent / config.grading.prompt_file).read_text("utf-8")
    return Grader(GeminiClient(config.sources.gemini), config.grading, prompt)


def _calendar(today: dt.date, config) -> tuple[TradingCalendar, str | None]:
    archive = NseArchive(config.sources.nse, config.http)
    try:
        return load_calendar(archive.has_archive, CALENDAR_CACHE, today, config.data)
    finally:
        archive.close()


def backfill(path: Path, today: dt.date | None) -> int:
    """Fill the stored daily bars from the NSE archive. Writes only the `universe_bars` table."""
    config = load_config(path)[0]
    url = os.environ.get(DB_URL_ENV, "").strip()
    if not url:
        raise SystemExit(f"{DB_URL_ENV} is required: the daily bars are stored in the database")
    day = today or _now(config).date()
    calendar, note = _calendar(day, config)
    archive = NseArchive(config.sources.nse, config.http)
    try:
        report = backfill_bars(
            archive,
            BarsStore(url),
            calendar,
            day,
            config.data,
            config.sources.nse,
            series=set(config.universe.series) | set(config.rs.series),
        )
    finally:
        archive.close()
    print(
        f"fetched {len(report.fetched_days)} days, {report.rows} rows; "
        f"still missing {len(report.still_missing)}; errors {len(report.errors)}"
        + (f"; {note}" if note else "")
    )
    return 0 if report.complete else 1


def sync_ledger(path: Path, confirm: bool) -> int:
    config = load_config(path)[0]
    conn = _connect(live=True)
    diffs = sync_mirror(config.ledger_mirror, Tracker(conn, live=True), confirmed=confirm)
    print(f"synced: {sorted(diffs) or 'nothing to do'}")
    return 0


def compare(path: Path, rows_file: Path, claude_file: Path) -> int:
    config = load_config(path)[0]
    runner_rows = json.loads(rows_file.read_text("utf-8")).get("signals", [])
    claude_rows = json.loads(claude_file.read_text("utf-8"))
    print(render_report(compare_rows(runner_rows, claude_rows, config)))
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv(find_dotenv(usecwd=True))
    parser = argparse.ArgumentParser(prog="breakout-runner")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check-config", help="validate the config and list key variables")
    check.add_argument("--no-keys-required", action="store_true", help="validate only, as CI does")
    runner = commands.add_parser("run", help="run a scan, check-in or sweep")
    runner.add_argument("--mode", choices=MODES, default=AUTO)
    runner.add_argument("--dry-run", action="store_true", help="evaluate and write nothing")
    runner.add_argument("--today", type=dt.date.fromisoformat, help="override the IST date")
    runner.add_argument(
        "--no-audit", action="store_true", help="write no audit record, for local experiments"
    )
    fill = commands.add_parser("backfill", help="fill stored daily bars from the NSE archive")
    fill.add_argument("--today", type=dt.date.fromisoformat, help="override the IST date")
    commands.add_parser("serve", help="start the web service that triggers runs")
    sync = commands.add_parser("sync-ledger", help="push ledger_mirror values to the database")
    sync.add_argument("--confirm", action="store_true", help="this rewrites paper history")
    cmp_ = commands.add_parser("compare", help="compare shadow rows with Claude's rows")
    cmp_.add_argument("--rows", type=Path, required=True)
    cmp_.add_argument("--claude", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "run":
        return run(args.config, args.mode, args.dry_run, args.today, not args.no_audit)
    if args.command == "serve":
        from .service import serve

        serve(args.config)
        return 0
    if args.command == "backfill":
        return backfill(args.config, args.today)
    if args.command == "sync-ledger":
        return sync_ledger(args.config, args.confirm)
    if args.command == "compare":
        return compare(args.config, args.rows, args.claude)
    return check_config(args.config, keys_required=not args.no_keys_required)


if __name__ == "__main__":
    sys.exit(main())

__all__ = ["PARTIAL", "main"]
