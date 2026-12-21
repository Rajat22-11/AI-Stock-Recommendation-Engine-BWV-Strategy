import datetime as dt
import io
import zipfile

import httpx
import pytest

from breakout_runner.client.http import ApiError, ServiceUnavailable
from breakout_runner.client.nse import (
    NseArchive,
    SourceFormatError,
    parse_daily_bars,
    parse_surveillance,
)
from breakout_runner.client.transport import RateLimiter
from breakout_runner.intake.screens import surveillance_state
from conftest import FIXTURES

NSE = FIXTURES / "nse"
FILE_DAY = dt.date(2026, 12, 16)


def text(name):
    return (NSE / name).read_text(encoding="utf-8")


def pr_zip(day):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"mcap{day:%d%m%Y}.csv", text("mcap.csv"))
        archive.writestr(f"an{day:%d%m%Y}.txt", text("an.txt"))
    return buffer.getvalue()


def archive(cfg, files, status=None):
    """`files` maps a URL path to bytes; anything else is 404, as on a holiday."""
    seen = []

    def handler(request):
        seen.append(request.url.path)
        if status:
            return httpx.Response(status)
        body = files.get(request.url.path)
        return httpx.Response(404) if body is None else httpx.Response(200, content=body)

    reader = NseArchive(
        cfg.sources.nse,
        cfg.http,
        transport=httpx.MockTransport(handler),
        sleep=lambda _: None,
    )
    return reader, seen


def published(day=FILE_DAY):
    return {
        f"/archives/equities/bhavcopy/pr/PR{day:%d%m%y}.zip": pr_zip(day),
        f"/content/cm/REG1_IND{day:%d%m%y}.csv": text("reg1_ind.csv").encode(),
        "/content/equities/sec_list.csv": text("sec_list.csv").encode(),
    }


def test_market_cap_falls_back_over_a_missing_day(cfg):
    reader, seen = archive(cfg, published())
    day, caps = reader.market_caps(FILE_DAY + dt.timedelta(days=1))
    assert day == FILE_DAY
    assert len(seen) == 2  # the missing 17th, then the 16th
    assert caps["RELIANCE"].series == "EQ"
    assert caps["RELIANCE"].mcap_cr == pytest.approx(1678034.8, rel=1e-4)
    assert caps["HILTON"].mcap_cr < 1000 < caps["20MICRONS"].mcap_cr * 2


def test_known_asm_gsm_and_clean_symbols(cfg):
    reader, _ = archive(cfg, published())
    state = surveillance_state(reader.surveillance(FILE_DAY), FILE_DAY, cfg.surveillance)
    assert state.flags_for("AAATECH") == ("asm:long_term:1",)
    assert "gsm:gsm:0" in state.flags_for("AGSTRA")
    assert state.flags_for("RELIANCE") == ()


def test_stale_surveillance_is_unknown_not_clear(cfg):
    reader, _ = archive(cfg, published())
    later = FILE_DAY + dt.timedelta(days=cfg.sources.nse.max_age_days + 1)
    state = surveillance_state(reader.surveillance(later), later, cfg.surveillance)
    assert state.flags_for("RELIANCE") is None
    assert reader.market_caps(later) is None


def test_changed_columns_are_refused(cfg):
    with pytest.raises(SourceFormatError):
        parse_surveillance("Symbol,GSM\nRELIANCE,100\n", FILE_DAY)


def test_price_bands_and_announcements(cfg):
    reader, _ = archive(cfg, published())
    assert reader.price_bands()["DIXON"] == "No Band"
    assert reader.price_bands()["AAATECH"] == "20"
    found = reader.announcements(FILE_DAY, 2, ["DIXON", "RELIANCE"])
    assert found["DIXON"] and all(a.date == FILE_DAY for a in found["DIXON"])
    assert found["RELIANCE"] == []
    assert archive(cfg, {})[0].announcements(FILE_DAY, 2, ["DIXON"]) is None


def test_block_and_outage_are_errors_not_missing_days(cfg):
    with pytest.raises(ApiError):
        archive(cfg, {}, status=403)[0].market_caps(FILE_DAY)
    with pytest.raises(ServiceUnavailable):
        archive(cfg, {}, status=503)[0].market_caps(FILE_DAY)


def test_rate_limiter_waits_for_the_tightest_window():
    now = [0.0]
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        now[0] += seconds

    limiter = RateLimiter([(1.0, 2), (10.0, 3)], sleep=sleep, clock=lambda: now[0])
    for _ in range(4):
        limiter.wait()
    assert waits == [1.0, 9.0]


BONUS_DAY = dt.date(2026, 11, 30)


def test_daily_bars_skip_index_rows_and_keep_raw_prices():
    bars = {b.symbol: b for b in parse_daily_bars(text("pd_sample.csv"), BONUS_DAY)}
    assert set(bars) == {"INFY", "RELIANCE", "TECHM", "21STCENMGM"}
    techm = bars["TECHM"]
    # The archive does not adjust: the close halves on the 1:1 bonus ex-date and the flag marks it.
    assert (techm.prev_close, techm.close) == (1813.90, 950.50)
    assert techm.corp_ind == "XB"
    assert techm.volume == 5053512
    assert techm.hi_52_wk == 1869.40
    assert bars["INFY"].corp_ind == ""
    assert bars["21STCENMGM"].series == "BE"


def test_daily_bars_of_a_day_without_an_archive_is_none(cfg):
    reader, _ = archive(cfg, {})
    assert reader.daily_bars(BONUS_DAY) is None


def test_daily_bars_read_from_the_zip(cfg):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(f"pd{BONUS_DAY:%d%m%Y}.csv", text("pd_sample.csv"))
    path = f"/archives/equities/bhavcopy/pr/PR{BONUS_DAY:%d%m%y}.zip"
    reader, _ = archive(cfg, {path: buffer.getvalue()})
    assert len(reader.daily_bars(BONUS_DAY)) == 4


def test_daily_bars_without_the_expected_columns_are_refused():
    with pytest.raises(SourceFormatError):
        parse_daily_bars("A,B\n1,2\n", BONUS_DAY)


def test_member_finds_files_named_with_a_two_digit_year():
    import datetime as dt
    import io
    import zipfile

    from breakout_runner.client.nse import NseArchive

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("Pd101025.csv", "old layout")
        zf.writestr("MCAP10102025.csv", "cap")
    day = dt.date(2025, 10, 10)
    assert NseArchive._member(buffer.getvalue(), "pd", day) == "old layout"
    assert NseArchive._member(buffer.getvalue(), "mcap", day) == "cap"
