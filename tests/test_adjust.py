import datetime as dt

from breakout_runner.client.endpoints import PriceBar
from breakout_runner.client.nse import DailyBar
from breakout_runner.data.adjust import rescale_volumes


def raw(day, close):
    return DailyBar(
        "TECHM",
        dt.date.fromisoformat(day),
        "EQ",
        close,
        close,
        close,
        close,
        close,
        1,
        1.0,
        1,
        close,
        close,
        "",
    )


def test_pre_ex_volumes_are_doubled_for_a_one_to_one_bonus():
    adjusted = [
        PriceBar("2026-11-26", 0, 0, 0, 927.35, None, 2143404),  # raw close 1854.70
        PriceBar("2026-11-30", 0, 0, 0, 950.50, None, 5053512),  # ex-date, raw 950.50
    ]
    bars, unmatched = rescale_volumes(
        adjusted, [raw("2026-11-26", 1854.70), raw("2026-11-30", 950.50)]
    )
    assert [b.volume for b in bars] == [4286808, 5053512]
    assert bars[0].raw_close == 1854.70 and unmatched == []


def test_a_date_missing_from_the_archive_is_reported_and_left_as_is():
    adjusted = [PriceBar("2026-11-25", 0, 0, 0, 900.60, None, 1521370)]
    bars, unmatched = rescale_volumes(adjusted, [])
    assert unmatched == ["2026-11-25"] and bars[0].volume == 1521370
