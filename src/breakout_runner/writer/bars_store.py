"""The stored unadjusted daily bars of every NSE equity (table `universe_bars`).

Own connection, like the audit record: the table is a cache of the exchange's files, not part of
the ledger, so a failure here never touches tracker rows.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Sequence

import psycopg

from ..client.nse import DailyBar

COLUMNS = (
    "symbol",
    "bar_date",
    "series",
    "open",
    "high",
    "low",
    "close",
    "prev_close",
    "volume",
    "turnover",
    "trades",
    "hi_52_wk",
    "lo_52_wk",
    "corp_ind",
)
KEY = ("symbol", "bar_date")
UPSERT = (
    f"insert into universe_bars({', '.join(COLUMNS)}) "
    f"values ({', '.join(['%s'] * len(COLUMNS))}) "
    "on conflict (symbol, bar_date) do update set "
    + ", ".join(f"{c} = excluded.{c}" for c in COLUMNS if c not in KEY)
)


NUMERIC = ("open", "high", "low", "close", "prev_close", "turnover", "hi_52_wk", "lo_52_wk")
FLOAT_COLUMNS = ", ".join(f"{c}::float8" if c in NUMERIC else c for c in COLUMNS)


def _row(bar: DailyBar) -> tuple:
    return (
        bar.symbol,
        bar.day,
        bar.series,
        bar.open,
        bar.high,
        bar.low,
        bar.close,
        bar.prev_close,
        bar.volume,
        bar.turnover,
        bar.trades,
        bar.hi_52_wk,
        bar.lo_52_wk,
        bar.corp_ind,
    )


class BarsStore:
    def __init__(self, url: str):
        self._conn = psycopg.connect(url, autocommit=True, prepare_threshold=None)

    def close(self) -> None:
        self._conn.close()

    def stored_days(self, since: dt.date) -> set[dt.date]:
        rows = self._conn.execute(
            "select distinct bar_date from universe_bars where bar_date >= %s", [since]
        ).fetchall()
        return {r[0] for r in rows}

    def upsert(self, bars: Iterable[DailyBar]) -> int:
        rows = [_row(b) for b in bars]
        with self._conn.cursor() as cur:
            cur.executemany(UPSERT, rows)
        return len(rows)

    def prune(self, before: dt.date) -> int:
        """Drop bars older than the history window, to stay inside a small database."""
        cur = self._conn.execute("delete from universe_bars where bar_date < %s", [before])
        return cur.rowcount

    def history(
        self, symbols: Iterable[str], since: dt.date, until: dt.date | None = None
    ) -> dict[str, list[DailyBar]]:
        """Bars from `since` to `until` (no later bar when given) for the named symbols,
        oldest first. A replay of an earlier day must not see the days stored after it."""
        rows = self._conn.execute(
            f"select {FLOAT_COLUMNS} from universe_bars "
            "where symbol = any(%s) and bar_date >= %s and (%s::date is null or bar_date <= %s) "
            "order by symbol, bar_date",
            [list(symbols), since, until, until],
        ).fetchall()
        found: dict[str, list[DailyBar]] = {}
        for row in rows:
            found.setdefault(row[0], []).append(DailyBar(*row))
        return found

    def anchor_closes(
        self, symbols: Iterable[str], dates: Sequence[dt.date]
    ) -> dict[str, tuple[float | None, ...]]:
        """For each symbol, its close on or just before each date (None when it had no bar)."""
        names = list(symbols)
        found: dict[str, list[float | None]] = {n: [] for n in names}
        for day in dates:
            rows = self._conn.execute(
                "select distinct on (symbol) symbol, close::float8 from universe_bars "
                "where symbol = any(%s) and bar_date <= %s order by symbol, bar_date desc",
                [names, day],
            ).fetchall()
            got = dict(rows)
            for name in names:
                found[name].append(got.get(name))
        return {n: tuple(v) for n, v in found.items()}

    def latest_bars(self, day: dt.date) -> list[DailyBar]:
        """Every bar of the latest stored day on or before `day`."""
        rows = self._conn.execute(
            f"select {FLOAT_COLUMNS} from universe_bars where bar_date = "
            "(select max(bar_date) from universe_bars where bar_date <= %s)",
            [day],
        ).fetchall()
        return [DailyBar(*row) for row in rows]

    def flagged_bars(self, since: dt.date, until: dt.date) -> list[DailyBar]:
        """Bars carrying a corporate-action code between the dates."""
        rows = self._conn.execute(
            f"select {FLOAT_COLUMNS} from universe_bars "
            "where bar_date between %s and %s and coalesce(trim(corp_ind), '') <> ''",
            [since, until],
        ).fetchall()
        return [DailyBar(*row) for row in rows]
