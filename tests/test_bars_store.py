import dataclasses
import datetime as dt
import io
import zipfile

import httpx

from breakout_runner.client.nse import DailyBar, NseArchive
from breakout_runner.data.archive_sync import corporate_action_names, missing_sessions, sync_bars
from breakout_runner.data.calendar import TradingCalendar
from breakout_runner.writer.bars_store import BarsStore
from conftest import FIXTURES, ROOT
from test_orchestrator import URL, conn, pg

__all__ = ["conn"]
MIGRATION = ROOT / "migrations" / "002_universe_bars.sql"
D = dt.date.fromisoformat


def bar(symbol, day, close=100.0, code=""):
    return DailyBar(
        symbol, D(day), "EQ", close, close, close, close, close, 1000, 1e6, 10, close, close, code
    )


class FakeStore:
    def __init__(self, days=()):
        self.days = set(days)
        self.rows = []

    def stored_days(self, since):
        return {d for d in self.days if d >= since}

    def upsert(self, bars):
        bars = list(bars)
        self.rows += bars
        self.days |= {b.day for b in bars}
        return len(bars)


def archive_for(cfg, published):
    """`published` is the set of days with a zip holding one bar each."""
    pd = (FIXTURES / "nse" / "pd_sample.csv").read_text("utf-8")

    def handler(request):
        name = request.url.path.rsplit("/", 1)[-1]
        day = dt.datetime.strptime(name[2:8], "%d%m%y").date()
        if day not in published:
            return httpx.Response(404)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr(f"pd{day:%d%m%Y}.csv", pd)
        return httpx.Response(200, content=buffer.getvalue())

    return NseArchive(
        cfg.sources.nse, cfg.http, transport=httpx.MockTransport(handler), sleep=lambda _: None
    )


def test_missing_sessions_skip_holidays_stored_days_and_weekends():
    calendar = TradingCalendar([D("2026-11-04")])
    found = missing_sessions(calendar, [D("2026-11-02")], D("2026-11-01"), D("2026-11-09"))
    assert found == [D("2026-11-03"), D("2026-11-05"), D("2026-11-06"), D("2026-11-09")]


def test_sync_fetches_oldest_first_and_stops_at_the_per_run_limit(cfg):
    days = {D("2026-11-02"), D("2026-11-03"), D("2026-11-04")}
    nse = cfg.sources.nse.model_copy(update={"max_days_per_run": 2})
    data = cfg.data.model_copy(update={"lookback_calendar_days": 7})
    store = FakeStore()
    report = sync_bars(
        archive_for(cfg, days), store, TradingCalendar([]), D("2026-11-04"), data, nse,
        sleep=lambda _: None,
    )  # fmt: skip
    assert report.fetched_days == [D("2026-11-02"), D("2026-11-03")]
    assert len(report.fetched_days) == 2
    assert store.days == set(report.fetched_days)
    assert report.still_missing and not report.complete


def test_a_day_not_published_yet_stays_missing_without_an_error(cfg):
    data = cfg.data.model_copy(update={"lookback_calendar_days": 2})
    store = FakeStore({D("2026-11-03")})
    report = sync_bars(
        archive_for(cfg, {D("2026-11-03")}), store, TradingCalendar([]), D("2026-11-05"), data,
        cfg.sources.nse, sleep=lambda _: None,
    )  # fmt: skip
    assert report.still_missing == [D("2026-11-04"), D("2026-11-05")] and not report.errors


def test_only_price_adjusting_actions_are_named(cfg):
    def fell(symbol, day, code, prev):
        return dataclasses.replace(bar(symbol, day, code=code), prev_close=prev)

    bars = [
        fell("TECHM", "2026-11-30", "XB", 200.0),  # 1:1 bonus, price halves
        fell("COLPAL", "2026-11-30", "XD", 200.0),
        fell("OLDBONUS", "2026-01-05", "XB", 200.0),
        fell("RIGHTS", "2026-12-01", "XR", 102.0),  # a small rights adjustment
        fell("SPLIT", "2026-12-01", "XO", 500.0),  # a split flagged as 'other'
        bar("PLAIN", "2026-12-01"),
    ]
    found = corporate_action_names(bars, D("2026-06-01"), cfg.data)
    assert found == {"TECHM": [(D("2026-11-30"), "XB")], "SPLIT": [(D("2026-12-01"), "XO")]}


@pg
def test_store_round_trip_is_idempotent(conn):
    conn.execute(MIGRATION.read_text("utf-8"))
    conn.commit()
    store = BarsStore(URL)
    try:
        first = [bar("AAA", "2026-11-02", 10.5), bar("BBB", "2026-11-02", 20.0, "XB")]
        assert store.upsert(first) == 2
        store.upsert([bar("AAA", "2026-11-02", 11.0), bar("AAA", "2026-11-03", 12.0)])
        history = store.history(["AAA", "BBB", "ZZZ"], D("2026-11-01"))
        replay = store.history(["AAA"], D("2026-11-01"), D("2026-11-02"))
        anchors = store.anchor_closes(
            ["AAA", "BBB"], [D("2026-11-03"), D("2026-11-02"), D("2026-10-01")]
        )
    finally:
        store.close()
    assert [b.close for b in history["AAA"]] == [11.0, 12.0]  # re-fetch replaced, not duplicated
    assert [b.close for b in replay["AAA"]] == [11.0]  # a replay never sees later days
    assert history["BBB"][0].corp_ind == "XB" and "ZZZ" not in history
    assert anchors == {
        "AAA": (12.0, 11.0, None),
        "BBB": (20.0, 20.0, None),
    }  # latest bar on or before


def test_backfill_repeats_passes_until_everything_published_is_stored(cfg):
    from breakout_runner.data.archive_sync import backfill_bars

    days = {D("2026-11-02"), D("2026-11-03"), D("2026-11-04"), D("2026-11-05")}
    nse = cfg.sources.nse.model_copy(update={"max_days_per_run": 2})
    data = cfg.data.model_copy(update={"lookback_calendar_days": 3})
    store = FakeStore()
    report = backfill_bars(
        archive_for(cfg, days), store, TradingCalendar([]), D("2026-11-05"), data, nse,
        sleep=lambda _: None,
    )  # fmt: skip
    assert store.days == days and len(report.fetched_days) == 4


def test_backfill_stops_when_a_pass_fetches_nothing(cfg):
    from breakout_runner.data.archive_sync import backfill_bars

    data = cfg.data.model_copy(update={"lookback_calendar_days": 7})
    report = backfill_bars(
        archive_for(cfg, set()), FakeStore(), TradingCalendar([]), D("2026-11-05"), data,
        cfg.sources.nse, sleep=lambda _: None,
    )  # fmt: skip
    assert report.fetched_days == [] and report.still_missing


def test_only_the_named_series_are_stored(cfg):
    data = cfg.data.model_copy(update={"lookback_calendar_days": 1})
    store = FakeStore()
    sync_bars(
        archive_for(cfg, {D("2026-11-04")}), store, TradingCalendar([]), D("2026-11-04"), data,
        cfg.sources.nse, series={"ZZ"}, sleep=lambda _: None,
    )  # fmt: skip
    assert store.rows == [] and store.days == set()
