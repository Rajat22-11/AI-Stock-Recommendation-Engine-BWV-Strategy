"""The archive-backed market: stored bars, adjusted history for corporate actions, and facts."""

import datetime as dt
from types import SimpleNamespace

from breakout_runner.client.endpoints import PriceBar
from breakout_runner.client.nse import DailyBar, MarketCap
from breakout_runner.data.calendar import TradingCalendar
from breakout_runner.data.market import UNADJUSTED_GAP, UNSCALED_GAP, ArchiveMarket
from breakout_runner.rules.fundamental_gate import FundamentalSnapshot

D = dt.date.fromisoformat
TODAY = D("2026-12-04")


def bar(symbol, day, close, high=None, hi52=None, code="", volume=1000):
    return DailyBar(
        symbol, D(day), "EQ", close, high or close, close, close, close * 2 if code else close,
        volume, 1e6, 10, hi52, None, code,
    )  # fmt: skip


class FakeStore:
    def __init__(self, bars):
        self.bars = bars

    def stored_days(self, since):
        return {b.day for b in self.bars}

    def upsert(self, bars):
        return 0

    def prune(self, before):
        return 0

    def history(self, symbols, since, until=None):
        found = {}
        for b in self.bars:
            if b.symbol in symbols and b.day >= since and (until is None or b.day <= until):
                found.setdefault(b.symbol, []).append(b)
        return found

    def latest_bars(self, day):
        last = max(b.day for b in self.bars if b.day <= day)
        return [b for b in self.bars if b.day == last]

    def flagged_bars(self, since, until):
        return [b for b in self.bars if b.corp_ind.strip() and since <= b.day <= until]

    def anchor_closes(self, symbols, dates):
        return {s: tuple(100.0 + i for i, _ in enumerate(dates)) for s in symbols}


class FakeNse:
    def __init__(self, caps=None, missing=()):
        self.caps = caps or {}
        self.missing = set(missing)

    def daily_bars(self, day):
        return None if day in self.missing else []

    def market_caps(self, today):
        return (today, self.caps)

    def surveillance(self, today):
        return []


class FakeMcap:
    calls_used = 3

    def __init__(self, history=None, snapshots=None):
        self.history = history
        self.snapshots = snapshots or {}

    def price_history(self, symbol, since):
        return self.history

    def fundamentals(self, symbols):
        return {s: self.snapshots[s] for s in symbols if s in self.snapshots}


class FakeVigil:
    def promoter_pledge(self, symbol):
        return SimpleNamespace(promoter_pledged_pct=0.0) if symbol != "NONE" else None


def market(cfg, bars, nse=None, mcap=None, calendar=None):
    return ArchiveMarket(
        cfg,
        calendar or TradingCalendar([]),
        nse or FakeNse(),
        FakeStore(bars),
        mcap or FakeMcap(),
        FakeVigil(),
        sleep=lambda _: None,
    )


def techm_bars():
    return [
        bar("TECHM", "2026-11-26", 1854.70, volume=2143404),
        bar("TECHM", "2026-11-30", 950.50, hi52=1869.4, code="XB", volume=5053512),
        bar("TECHM", "2026-12-04", 951.0, hi52=1869.4),
    ]


def test_an_unflagged_name_comes_straight_from_the_stored_bars(cfg):
    m = market(cfg, [bar("PLAIN", "2026-12-03", 100.0), bar("PLAIN", "2026-12-04", 101.0)])
    m.prepare(TODAY)
    found = m.bars("PLAIN", TODAY)
    assert [b.close for b in found.bars] == [100.0, 101.0] and found.gaps == ()


def test_a_bonus_name_uses_adjusted_prices_and_rescaled_volume(cfg):
    adjusted = [
        PriceBar("2026-11-26", 0, 0, 0, 927.35, None, 2143404),
        PriceBar("2026-11-30", 0, 0, 0, 950.50, None, 5053512),
    ]
    m = market(cfg, techm_bars(), mcap=FakeMcap(adjusted))
    m.prepare(TODAY)
    found = m.bars("TECHM", TODAY)
    assert [b.close for b in found.bars] == [927.35, 950.50]
    assert [b.volume for b in found.bars] == [4286808, 5053512] and found.gaps == ()


def test_a_bonus_name_without_adjusted_history_is_raw_and_flagged(cfg):
    m = market(cfg, techm_bars(), mcap=FakeMcap(None))
    m.prepare(TODAY)
    found = m.bars("TECHM", TODAY)
    assert found.bars[0].close == 1854.70 and found.gaps == (UNADJUSTED_GAP,)


def test_a_date_missing_from_the_archive_flags_the_volume_scale(cfg):
    adjusted = [PriceBar("2026-11-25", 0, 0, 0, 900.0, None, 1)]
    m = market(cfg, techm_bars(), mcap=FakeMcap(adjusted))
    m.prepare(TODAY)
    assert m.bars("TECHM", TODAY).gaps == (UNSCALED_GAP,)


def test_unknown_symbol_has_no_bars(cfg):
    m = market(cfg, techm_bars())
    m.prepare(TODAY)
    assert m.bars("NOPE", TODAY) is None


def test_prepare_reports_a_hole_but_not_todays_missing_file(cfg):
    bars = [bar("X", "2026-12-03", 1.0)]
    nse = FakeNse(missing={TODAY})
    out = market(cfg, bars, nse=nse).prepare(TODAY)
    assert not [p for p in out.problems if "missing" in p and TODAY.isoformat() in p]


def test_a_bonus_name_stays_in_the_near_high_set_despite_its_raw_high(cfg):
    caps = {"TECHM": MarketCap("TECHM", "EQ", 90000.0)}
    m = market(cfg, techm_bars(), nse=FakeNse(caps))
    m.prepare(TODAY)
    eligible = m.eligible(TODAY)
    assert eligible == ["TECHM"] and m.near_high(eligible, TODAY) == ["TECHM"]


def test_facts_join_fundamentals_and_pledge(cfg):
    snap = FundamentalSnapshot("A", is_lender=False, debt_to_equity=0.4)
    m = market(cfg, techm_bars(), mcap=FakeMcap(snapshots={"A": snap}))
    found = m.facts(["A", "NONE"])
    assert found["A"].fundamentals is snap and found["A"].pledge_pct == 0.0
    assert found["NONE"].fundamentals is None and found["NONE"].pledge_pct is None


def test_new_highs_are_names_whose_day_high_reached_the_year_high(cfg):
    bars = [
        bar("UP", "2026-12-04", 100.0, high=105.0, hi52=105.0),
        bar("DOWN", "2026-12-04", 90.0, high=91.0, hi52=120.0),
    ]
    assert market(cfg, bars).new_highs(TODAY) == ["UP"]


def test_usage_reports_the_calls_spent(cfg):
    assert market(cfg, techm_bars()).usage()["mcapital_calls"] == 3


def test_rs_is_ranked_against_every_stored_name_of_the_configured_series(cfg):
    latest = [
        bar("INUNIVERSE", "2026-12-04", 100.0),
        bar("SMALLCAP", "2026-12-04", 100.0),
        bar("ADJUSTED", "2026-12-04", 100.0, code="XB"),
        replace_series(bar("TT", "2026-12-04", 100.0), "BE"),
    ]
    market = ArchiveMarket(cfg, TradingCalendar([]), FakeNse(), FakeStore(latest), None, None)
    market._adjusted = {"ADJUSTED"}
    scores = market.rs_scores(TODAY)
    assert len(scores) == 2  # EQ names only, adjusted names left out, no eligibility needed


def replace_series(daily, series):
    import dataclasses

    return dataclasses.replace(daily, series=series)
