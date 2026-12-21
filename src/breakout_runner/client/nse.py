"""NSE's daily static files: market cap, surveillance, price band and announcements.

A file that is missing for a day (holiday, or not yet published) falls back to the day before,
up to `max_age_days`. Beyond that the answer is None, which means unknown and never clear.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
import time
import zipfile
from collections.abc import Callable, Collection
from dataclasses import dataclass
from http import HTTPStatus

import httpx

from ..config.models import Http, NseSource
from ..units import RUPEES_PER_CRORE
from .endpoints import SurveillanceRow
from .http import ApiError
from .transport import get_with_retries

PR_ZIP = "/archives/equities/bhavcopy/pr/PR{day:%d%m%y}.zip"
SURVEILLANCE = "/content/cm/REG1_IND{day:%d%m%y}.csv"
PRICE_BANDS = "/content/equities/sec_list.csv"

NOT_APPLICABLE = "100"
# File column -> (framework, measure). Codes are recorded in the change's design.md.
SURVEILLANCE_COLUMNS = {
    "GSM": ("gsm", "gsm"),
    "Long_Term_Additional_Surveillance_Measure (Long Term ASM)": ("asm", "long_term"),
    "Short_Term_Additional_Surveillance_Measure (Short Term ASM)": ("asm", "short_term"),
    "ESM": ("esm", "esm"),
}
ANNOUNCEMENT = re.compile(r"^(?P<company>.+?) (?P<symbol>[A-Z0-9&\-]+) : (?P<text>.*)$")


class SourceFormatError(Exception):
    """A file arrived but does not look as expected; its contents are not used."""


@dataclass(frozen=True)
class MarketCap:
    symbol: str
    series: str
    mcap_cr: float


@dataclass(frozen=True)
class Announcement:
    symbol: str
    date: dt.date
    text: str


def _table(text: str, required: Collection[str], name: str) -> list[dict[str, str]]:
    rows = list(csv.reader(io.StringIO(text)))
    header = [h.strip() for h in rows[0]] if rows else []
    missing = [c for c in required if c not in header]
    if missing:
        raise SourceFormatError(f"{name}: missing column {', '.join(missing)}")
    return [dict(zip(header, (v.strip() for v in row), strict=False)) for row in rows[1:] if row]


@dataclass(frozen=True)
class DailyBar:
    """One row of the archive's `pd` file. Prices are as traded, not adjusted."""

    symbol: str
    day: dt.date
    series: str
    open: float | None
    high: float | None
    low: float | None
    close: float
    prev_close: float | None
    volume: int | None
    turnover: float | None
    trades: int | None
    hi_52_wk: float | None
    lo_52_wk: float | None
    corp_ind: str


def _number(value: str) -> float | None:
    try:
        return float(value)
    except ValueError:
        return None


def _whole(value: float | None) -> int | None:
    return None if value is None else int(value)


def parse_daily_bars(text: str, day: dt.date) -> list[DailyBar]:
    """Stock rows only: index rows carry no symbol and are skipped, as are rows with no close."""
    columns = ("SERIES", "SYMBOL", "CLOSE_PRICE", "NET_TRDQTY", "CORP_IND")
    bars = []
    for row in _table(text, columns, "pd"):
        close = _number(row["CLOSE_PRICE"])
        if not row["SYMBOL"] or close is None:
            continue
        bars.append(
            DailyBar(
                symbol=row["SYMBOL"],
                day=day,
                series=row["SERIES"],
                open=_number(row.get("OPEN_PRICE", "")),
                high=_number(row.get("HIGH_PRICE", "")),
                low=_number(row.get("LOW_PRICE", "")),
                close=close,
                prev_close=_number(row.get("PREV_CL_PR", "")),
                volume=_whole(_number(row["NET_TRDQTY"])),
                turnover=_number(row.get("NET_TRDVAL", "")),
                trades=_whole(_number(row.get("TRADES", ""))),
                hi_52_wk=_number(row.get("HI_52_WK", "")),
                lo_52_wk=_number(row.get("LO_52_WK", "")),
                corp_ind=row["CORP_IND"],
            )
        )
    return bars


def parse_market_caps(text: str) -> dict[str, MarketCap]:
    column = "Market Cap(Rs.)"
    caps = {}
    for row in _table(text, ("Symbol", "Series", column), "mcap"):
        try:
            value = float(row[column])
        except (KeyError, ValueError):
            continue
        caps[row["Symbol"]] = MarketCap(row["Symbol"], row["Series"], value / RUPEES_PER_CRORE)
    return caps


def parse_surveillance(text: str, day: dt.date) -> list[SurveillanceRow]:
    rows = []
    as_of = day.isoformat()
    for row in _table(text, ("Symbol", *SURVEILLANCE_COLUMNS), "REG1_IND"):
        for column, (framework, measure) in SURVEILLANCE_COLUMNS.items():
            value = row.get(column, "")
            if value and value != NOT_APPLICABLE:
                stage = int(value) if value.isdigit() else None
                rows.append(SurveillanceRow(row["Symbol"], framework, measure, stage, as_of, as_of))
    return rows


def parse_price_bands(text: str) -> dict[str, str]:
    """Symbol -> the circuit band as NSE prints it: a percentage, or "No Band"."""
    return {r["Symbol"]: r["Band"] for r in _table(text, ("Symbol", "Band"), "sec_list")}


def parse_announcements(text: str, day: dt.date) -> list[Announcement]:
    """One record per "Company SYMBOL : text" line; other lines continue the record above."""
    records: list[list[str]] = []
    for line in text.splitlines()[1:]:
        match = ANNOUNCEMENT.match(line)
        if match:
            records.append([match["symbol"], match["text"].strip()])
        elif records and line.strip():
            records[-1][1] += " " + line.strip()
    return [Announcement(symbol, day, body) for symbol, body in records]


class NseArchive:
    def __init__(
        self,
        cfg: NseSource,
        http_cfg: Http,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._cfg = cfg
        self._http_cfg = http_cfg
        self._sleep = sleep
        self._cache: dict[str, bytes | None] = {}
        self._http = httpx.Client(
            base_url=cfg.base_url,
            timeout=http_cfg.timeout_seconds,
            headers={"User-Agent": cfg.user_agent},
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def _get(self, path: str) -> bytes | None:
        if path not in self._cache:
            response = get_with_retries(
                self._http, "nse_archive", path, self._http_cfg, sleep=self._sleep
            )
            if response.status_code == HTTPStatus.NOT_FOUND:
                self._cache[path] = None
            elif response.is_success:
                self._cache[path] = response.content
            else:
                raise ApiError("nse_archive", response.status_code, None, path)
        return self._cache[path]

    def _days(self, today: dt.date, count: int) -> list[dt.date]:
        return [today - dt.timedelta(days=back) for back in range(count + 1)]

    def _latest(self, pattern: str, today: dt.date) -> tuple[dt.date, bytes] | None:
        for day in self._days(today, self._cfg.max_age_days):
            content = self._get(pattern.format(day=day))
            if content is not None:
                return day, content
        return None

    @staticmethod
    def _member(content: bytes, prefix: str, day: dt.date) -> str:
        # Zips before 2025-10-13 name most files with a two-digit year (Pd101025.csv).
        names = (f"{prefix}{day:%d%m%Y}".lower(), f"{prefix}{day:%d%m%y}".lower())
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                for name in names:
                    for member in archive.namelist():
                        if member.lower().startswith(name):
                            return archive.read(member).decode("utf-8-sig", errors="replace")
        except zipfile.BadZipFile:
            raise SourceFormatError("PR zip: not a zip file") from None
        raise SourceFormatError(f"PR zip: no {prefix} file")

    def market_caps(self, today: dt.date) -> tuple[dt.date, dict[str, MarketCap]] | None:
        found = self._latest(PR_ZIP, today)
        if found is None:
            return None
        day, content = found
        return day, parse_market_caps(self._member(content, "mcap", day))

    def has_archive(self, day: dt.date) -> bool:
        """Whether the day's archive exists, without downloading it. A trading day has one."""
        path = PR_ZIP.format(day=day)
        if path in self._cache:
            return self._cache[path] is not None
        response = get_with_retries(
            self._http, "nse_archive", path, self._http_cfg, sleep=self._sleep, method="HEAD"
        )
        if response.status_code == HTTPStatus.NOT_FOUND:
            return False
        if response.is_success:
            return True
        raise ApiError("nse_archive", response.status_code, None, path)

    def daily_bars(self, day: dt.date) -> list[DailyBar] | None:
        """The bars of exactly `day`; None when no archive exists for it (a holiday or not yet
        published), which is how the calendar learns that it was not a trading day."""
        content = self._get(PR_ZIP.format(day=day))
        if content is None:
            return None
        return parse_daily_bars(self._member(content, "pd", day), day)

    def surveillance(self, today: dt.date) -> list[SurveillanceRow]:
        """Empty when no recent file exists; `surveillance_state` reads that as unknown."""
        found = self._latest(SURVEILLANCE, today)
        if found is None:
            return []
        day, content = found
        return parse_surveillance(content.decode("utf-8-sig", errors="replace"), day)

    def price_bands(self) -> dict[str, str] | None:
        content = self._get(PRICE_BANDS)
        if content is None:
            return None
        return parse_price_bands(content.decode("utf-8-sig", errors="replace"))

    def announcements(
        self, today: dt.date, days: int, symbols: Collection[str]
    ) -> dict[str, list[Announcement]] | None:
        """Announcements of the last `days` days, newest first; None when no file was found."""
        found: dict[str, list[Announcement]] = {s: [] for s in symbols}
        any_file = False
        for day in self._days(today, days):
            content = self._get(PR_ZIP.format(day=day))
            if content is None:
                continue
            any_file = True
            for item in parse_announcements(self._member(content, "an", day), day):
                if item.symbol in found:
                    found[item.symbol].append(item)
        return found if any_file else None
