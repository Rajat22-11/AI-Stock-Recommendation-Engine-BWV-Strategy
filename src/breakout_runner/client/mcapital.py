"""Company fundamentals from MCapital's MCP server, called as plain JSON-RPC over HTTP.

One screen call returns ratios for up to a hundred names, one compare call returns growth and
lender asset quality for up to twenty, and a lender's debt to equity needs one company call.
Every failure leaves the name out of the result: unknown, never a pass. The key travels in a
header and appears in no message.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import time
from collections.abc import Callable, Iterable, Sequence
from http import HTTPStatus
from typing import Any

import httpx

from ..config.models import Http, McapitalSource
from ..rules.fundamental_gate import FundamentalSnapshot, LenderKind
from .endpoints import PriceBar
from .http import ServiceUnavailable

logger = logging.getLogger(__name__)

LENDER_MODEL = "lender"
SCREEN_COLUMNS = [
    "nse",
    "model",
    "industry",
    "debtToEquity",
    "roce",
    "roe",
    "promoterPct",
    "negativeNetWorth",
    "redFlagCount",
    "latestQuarter",
]
JSONRPC = "2.0"
LIMIT_MARKER = "Daily limit reached"


class McapitalError(Exception):
    """A call failed. Messages hold the tool and status only."""


class BudgetExhausted(McapitalError):
    """The configured daily call budget is used up."""


class _ProviderLimit(BudgetExhausted):
    """The provider itself refused: its own daily limit is used up."""


class KeyRejected(McapitalError):
    """The key was refused; further calls in this run would fail the same way."""


def _quote(symbol: str) -> str:
    return '"' + symbol.replace('"', "") + '"'


def _where(symbols: Iterable[str]) -> str:
    return " or ".join(f"nse = {_quote(s)}" for s in symbols)


def _where_batches(symbols: Sequence[str], size: int, max_chars: int) -> Iterable[Sequence[str]]:
    """Batches of at most `size` names whose filter text stays within the tool's length limit."""
    batch: list[str] = []
    for symbol in symbols:
        if batch and (len(batch) >= size or len(_where([*batch, symbol])) > max_chars):
            yield batch
            batch = []
        batch.append(symbol)
    if batch:
        yield batch


def _chunks(items: Sequence[str], size: int) -> Iterable[Sequence[str]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


class McapitalClient:
    def __init__(
        self,
        cfg: McapitalSource,
        http_cfg: Http,
        keys: Sequence[str] | str | None,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._cfg = cfg
        self._http_cfg = http_cfg
        given = [keys] if isinstance(keys, str) else list(keys or [])
        self._keys = [key for key in given if key]
        self._used = [0] * len(self._keys)
        self._history_calls = 0
        self._dead = [False] * len(self._keys)
        self._sleep = sleep
        self._http = httpx.Client(
            timeout=http_cfg.timeout_seconds,
            headers={"User-Agent": cfg.user_agent},
            transport=transport,
        )
        self._next_id = 0

    def close(self) -> None:
        self._http.close()

    @property
    def calls_used(self) -> int:
        return sum(self._used)

    @property
    def usable(self) -> bool:
        return not all(self._dead)  # all([]) is true: no key, not usable

    def _slot(self, name: str) -> int:
        """The first key that is neither rejected nor spent. Later keys are fallbacks."""
        for index in range(len(self._keys)):
            if not self._dead[index] and self._used[index] < self._cfg.daily_call_budget:
                return index
        if all(self._dead):
            raise KeyRejected(name)
        raise BudgetExhausted(f"{name}: daily call budget used")

    def _tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """One call on the first usable key. A key that is rejected or out of calls is
        retired for the run and the same call moves to the next key."""
        while True:
            slot = self._slot(name)
            try:
                return self._call(slot, name, arguments)
            except (KeyRejected, _ProviderLimit):
                continue

    def _call(self, slot: int, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self._used[slot] += 1
        self._next_id += 1
        body = {
            "jsonrpc": JSONRPC,
            "id": self._next_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        headers = {
            "Authorization": f"Bearer {self._keys[slot]}",
            "Accept": "application/json, text/event-stream",
        }
        steps = self._http_cfg.backoff_seconds
        problem = "no response"
        for attempt in range(self._http_cfg.retries + 1):
            try:
                response = self._http.post(self._cfg.url, json=body, headers=headers)
            except httpx.TransportError as exc:
                problem = type(exc).__name__
            else:
                status = response.status_code
                if status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
                    self._dead[slot] = True
                    raise KeyRejected(f"{name}: HTTP {status}")
                if (
                    status != HTTPStatus.TOO_MANY_REQUESTS
                    and status < HTTPStatus.INTERNAL_SERVER_ERROR
                ):
                    try:
                        return self._payload(name, response)
                    except _ProviderLimit:
                        self._used[slot] = self._cfg.daily_call_budget
                        raise
                problem = f"HTTP {status}"
            if attempt < self._http_cfg.retries:
                self._sleep(steps[min(attempt, len(steps) - 1)])
        raise ServiceUnavailable(f"{name}: {problem}")

    @staticmethod
    def _payload(name: str, response: httpx.Response) -> dict[str, Any]:
        try:
            message = response.json()
            if "error" in message:
                raise McapitalError(f"{name}: tool error")
            result = message["result"]
            text = "".join(p.get("text", "") for p in result["content"] if p.get("type") == "text")
            if result.get("isError") and LIMIT_MARKER in text:
                raise _ProviderLimit(f"{name}: provider daily limit reached")
            parsed = json.loads(text)
        except McapitalError:
            raise
        except (ValueError, KeyError, TypeError, AttributeError):
            raise McapitalError(f"{name}: unreadable response") from None
        if result.get("isError") or not isinstance(parsed, dict):
            raise McapitalError(f"{name}: tool error")
        return parsed

    def price_history(self, symbol: str, since: dt.date) -> list[PriceBar] | None:
        """Daily bars from `since`, oldest first. Prices are adjusted for bonuses and splits;
        volumes are NOT, so the caller rescales them (see `data.adjust`). None when the call
        fails: the history is unknown, never empty."""
        if self._history_calls >= self._cfg.history_call_cap:
            logger.warning("mcapital history for %s: per-run cap reached", symbol)
            return None
        self._history_calls += 1
        try:
            out = self._tool(
                "get_company",
                {
                    "company": symbol,
                    "include": ["price_history"],
                    "interval": "daily",
                    "from": since.isoformat(),
                },
            )
            bars = [
                PriceBar(
                    str(c["date"]), c["open"], c["high"], c["low"], c["close"], None, c["volume"]
                )
                for c in out["priceHistory"]["candles"]
            ]
        except (McapitalError, ServiceUnavailable) as exc:
            logger.warning("mcapital history for %s: %s", symbol, type(exc).__name__)
            return None
        except (KeyError, TypeError):
            logger.warning("mcapital history for %s: unexpected shape", symbol)
            return None
        return sorted(bars, key=lambda bar: bar.date)

    def _lender_kind(self, industry: str | None) -> LenderKind | None:
        text = (industry or "").lower()
        if any(m.lower() in text for m in self._cfg.nbfc_industry_markers):
            return "nbfc"
        if any(m.lower() in text for m in self._cfg.bank_industry_markers):
            return "bank"
        return None

    def fundamentals(self, symbols: Sequence[str]) -> dict[str, FundamentalSnapshot]:
        """Latest-quarter snapshots for the names MCapital could read; the rest are omitted."""
        wanted = sorted(set(symbols))
        found: dict[str, FundamentalSnapshot] = {}
        if not wanted or not self.usable:
            return found
        try:
            for batch in _where_batches(
                wanted, self._cfg.screen_batch_size, self._cfg.screen_where_max_chars
            ):
                screen = self._tool(
                    "screen_stocks",
                    {"where": _where(batch), "columns": SCREEN_COLUMNS, "limit": len(batch)},
                )
                for row in screen.get("companies", []):
                    found[row["nse"]] = self._from_screen(row)
            self._add_growth(found)
            self._add_lender_leverage(found)
        except (McapitalError, ServiceUnavailable) as exc:
            logger.warning("fundamentals: %s", exc)
        return found

    def _from_screen(self, row: dict[str, Any]) -> FundamentalSnapshot:
        is_lender = row.get("model") == LENDER_MODEL
        return FundamentalSnapshot(
            symbol=row["nse"],
            is_lender=is_lender if row.get("model") else None,
            lender_kind=self._lender_kind(row.get("industry")) if is_lender else None,
            debt_to_equity=row.get("debtToEquity"),
            roce_pct=row.get("roce"),
            roe_pct=row.get("roe"),
            negative_net_worth=row.get("negativeNetWorth"),
            red_flag_count=row.get("redFlagCount"),
            latest_quarter=row.get("latestQuarter"),
        )

    def _add_growth(self, found: dict[str, FundamentalSnapshot]) -> None:
        symbols = sorted(found)
        for batch in _chunks(symbols, self._cfg.compare_batch_size):
            try:
                compared = self._tool("compare_companies", {"companies": list(batch)})
            except (McapitalError, ServiceUnavailable) as exc:
                if isinstance(exc, (BudgetExhausted, KeyRejected)):
                    raise
                logger.warning("compare: %s", exc)
                continue
            for company in compared.get("companies", []):
                symbol = (company.get("company") or {}).get("nse")
                if symbol not in found:
                    continue
                quarter = company.get("latestQuarter") or {}
                found[symbol] = _replace(
                    found[symbol],
                    profit_growth_pct=quarter.get("profitYoy"),
                    sales_growth_pct=quarter.get("revenueYoy"),
                    profit_qtr_cr=quarter.get("netProfit"),
                    gross_npa_pct=quarter.get("grossNpaPct"),
                )

    def _add_lender_leverage(self, found: dict[str, FundamentalSnapshot]) -> None:
        """The screen gives lenders no debt to equity; the company summary does."""
        for symbol, snap in sorted(found.items()):
            if not snap.is_lender or snap.debt_to_equity is not None:
                continue
            try:
                company = self._tool("get_company", {"company": symbol, "include": ["summary"]})
            except (McapitalError, ServiceUnavailable) as exc:
                if isinstance(exc, (BudgetExhausted, KeyRejected)):
                    raise
                logger.warning("company %s: %s", symbol, exc)
                continue
            valuation = (company.get("summary") or {}).get("valuation") or {}
            found[symbol] = _replace(snap, debt_to_equity=valuation.get("debtToEquity"))


def _replace(snapshot: FundamentalSnapshot, **changes: Any) -> FundamentalSnapshot:
    return FundamentalSnapshot(**{**snapshot.__dict__, **changes})
