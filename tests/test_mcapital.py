"""Task 2.1: the MCapital client, served from responses captured on 2026-12-18."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import httpx
import pytest

from breakout_runner.client import mcapital
from breakout_runner.client.mcapital import McapitalClient
from breakout_runner.rules.fundamental_gate import gate

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "mcapital"
KEY = "mcap-secret-key-value"
NAMES = ["DIACABS", "KEI", "RELIANCE", "BAJFINANCE"]


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text("utf-8"))


def envelope(payload: dict, request_id: int = 1) -> httpx.Response:
    text = json.dumps(payload)
    return httpx.Response(
        200,
        json={
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {"content": [{"type": "text", "text": text}]},
        },
    )


class Server:
    """Answers tools/call from fixtures and records what was asked."""

    def __init__(self, **overrides):
        self.calls: list[tuple[str, dict]] = []
        self.auth: set[str] = set()
        self.overrides = overrides

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        tool, args = body["params"]["name"], body["params"]["arguments"]
        self.auth.add(request.headers.get("authorization", ""))
        self.calls.append((tool, args))
        if tool in self.overrides:
            return self.overrides[tool](args)
        if tool == "screen_stocks":
            wanted = {part.split('"')[1] for part in args["where"].split(" or ")}
            data = load("screen.json")
            data["companies"] = [c for c in data["companies"] if c["nse"] in wanted]
            return envelope(data)
        if tool == "compare_companies":
            data = load("compare.json")
            data["companies"] = [
                c for c in data["companies"] if c["company"]["nse"] in args["companies"]
            ]
            return envelope(data)
        if tool == "get_company":
            return envelope(load("company_BAJFINANCE.json"))
        return httpx.Response(404)


@pytest.fixture
def make(cfg):
    clients = []

    def build(server, key: str | list[str] | None = KEY, **config_changes):
        mc = cfg.sources.mcapital.model_copy(update=config_changes)
        client = McapitalClient(
            mc, cfg.http, key, transport=httpx.MockTransport(server), sleep=lambda s: None
        )
        clients.append(client)
        return client

    yield build
    for client in clients:
        client.close()


def test_reference_values_for_the_four_names(make):
    server = Server()
    found = make(server).fundamentals(NAMES)
    assert set(found) == set(NAMES)
    dia, kei, rel, baj = (found[n] for n in NAMES)
    assert (dia.debt_to_equity, dia.roce_pct, dia.is_lender) == (2.54, 10, False)
    assert (kei.debt_to_equity, kei.roce_pct) == (0.05, 20)
    assert rel.debt_to_equity == 0.43
    assert (baj.is_lender, baj.lender_kind, baj.roe_pct) == (True, "nbfc", 18)
    assert baj.debt_to_equity == 3.23  # from the company summary: the screen leaves it null
    assert baj.gross_npa_pct == 1.06
    assert (dia.profit_growth_pct, dia.sales_growth_pct, dia.profit_qtr_cr) == (400, 134.6, 105)


def test_every_reference_name_passes_the_gate(make, cfg):
    found = make(Server()).fundamentals(NAMES)
    assert all(gate(s, cfg.fundamental_gate).passed for s in found.values())


def test_calls_are_batched_and_counted(make):
    server = Server()
    client = make(server)
    client.fundamentals(NAMES)
    tools = [t for t, _ in server.calls]
    assert tools == ["screen_stocks", "compare_companies", "get_company"]
    assert client.calls_used == 3  # one lender, so one company call


def test_batches_split_at_the_tool_limits(make):
    server = Server()
    client = make(server, screen_batch_size=2, compare_batch_size=2)
    client.fundamentals(NAMES)
    tools = [t for t, _ in server.calls]
    assert tools.count("screen_stocks") == 2 and tools.count("compare_companies") == 2


def test_key_goes_in_a_header_only(make):
    server = Server()
    make(server).fundamentals(NAMES)
    assert server.auth == {f"Bearer {KEY}"}
    assert all(KEY not in json.dumps(args) for _, args in server.calls)


def test_unknown_symbol_is_left_out_not_zero(make):
    found = make(Server()).fundamentals(["KEI", "ZZZZNOTREAL"])
    assert set(found) == {"KEI"}


def test_budget_exhaustion_keeps_what_was_read_and_stops(make):
    server = Server()
    client = make(server, daily_call_budget=2)
    found = client.fundamentals(NAMES)
    assert client.calls_used == 2
    assert set(found) == set(NAMES)
    assert found["BAJFINANCE"].debt_to_equity is None  # the extra call was never made


def test_provider_daily_limit_stops_every_later_call(make):
    limit = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "isError": True,
            "content": [{"type": "text", "text": "Daily limit reached: 100 tool calls for today."}],
        },
    }
    server = Server(screen_stocks=lambda args: httpx.Response(200, json=limit))
    client = make(server)
    assert client.fundamentals(NAMES) == {}
    assert client.fundamentals(NAMES) == {}
    assert len(server.calls) == 1


def test_second_key_takes_over_when_the_first_is_spent(make):
    limit = httpx.Response(
        200,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "isError": True,
                "content": [{"type": "text", "text": "Daily limit reached"}],
            },
        },
    )
    seen: list[str] = []
    inner = Server()

    def handler(request):
        key = request.headers["Authorization"]
        seen.append(key)
        return limit if key == "Bearer first" else inner(request)

    client = make(handler, key=["first", "second"])
    found = client.fundamentals(NAMES)
    assert set(found) == set(NAMES)
    assert seen[0] == "Bearer first"
    assert set(seen[1:]) == {"Bearer second"}


def test_second_key_takes_over_when_the_first_is_rejected(make):
    inner = Server()

    def handler(request):
        if request.headers["Authorization"] == "Bearer first":
            return httpx.Response(401, json={"error": "no"})
        return inner(request)

    client = make(handler, key=["first", "second"])
    assert set(client.fundamentals(NAMES)) == set(NAMES)
    assert client.usable


def test_all_keys_spent_stops(make):
    server = Server(
        screen_stocks=lambda args: httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": "Daily limit reached"}],
                },
            },
        )
    )
    client = make(server, key=["first", "second"])
    assert client.fundamentals(NAMES) == {}
    assert len(server.calls) == 2


def test_screen_filters_stay_within_the_length_limit(make):
    server = Server(screen_stocks=lambda args: httpx.Response(404))
    client = make(server)
    names = [f"SYM{n:04d}" for n in range(120)]
    client.fundamentals(names)
    assert len(server.calls) >= 1
    assert all(len(args["where"]) <= 600 for _, args in server.calls)
    batches = list(mcapital._where_batches(names, 100, 600))
    assert sum(len(b) for b in batches) == 120
    assert all(len(mcapital._where(b)) <= 600 for b in batches)


def test_history_calls_stop_at_the_cap(make):
    server = Server()
    client = make(server, history_call_cap=1)
    since = dt.date(2026, 1, 1)
    client.price_history("BAJFINANCE", since)
    assert client.price_history("KEI", since) is None
    assert sum(1 for tool, _ in server.calls if tool == "get_company") == 1


def test_rejected_key_stops_every_later_call(make):
    server = Server(screen_stocks=lambda args: httpx.Response(401, json={"error": "no"}))
    client = make(server)
    assert client.fundamentals(NAMES) == {}
    assert not client.usable
    assert client.fundamentals(NAMES) == {}
    assert len(server.calls) == 1


def test_no_key_makes_no_call(make):
    server = Server()
    client = make(server, key=None)
    assert client.fundamentals(NAMES) == {} and server.calls == []


def test_server_errors_are_unknown_after_retries(make, cfg):
    server = Server(screen_stocks=lambda args: httpx.Response(503))
    client = make(server)
    assert client.fundamentals(NAMES) == {}
    assert len(server.calls) == cfg.http.retries + 1


def test_unreadable_response_is_unknown(make):
    server = Server(screen_stocks=lambda args: httpx.Response(200, text="not json"))
    assert make(server).fundamentals(NAMES) == {}


def test_failed_compare_keeps_screen_values_without_growth(make):
    server = Server(compare_companies=lambda args: httpx.Response(200, json={"error": {"code": 1}}))
    found = make(server).fundamentals(["KEI"])
    assert found["KEI"].roce_pct == 20 and found["KEI"].profit_growth_pct is None


def test_negative_net_worth_fails_the_gate(make, cfg):
    def screen(args):
        data = load("screen.json")
        row = next(c for c in data["companies"] if c["nse"] == "DIACABS")
        row.update(negativeNetWorth=True)
        data["companies"] = [row]
        return envelope(data)

    found = make(Server(screen_stocks=screen)).fundamentals(["DIACABS"])
    assert not gate(found["DIACABS"], cfg.fundamental_gate).passed


def test_price_history_is_oldest_first_and_counts_one_call(make):
    history = load("history_TECHM_daily.json")
    server = Server(get_company=lambda args: envelope(history))
    client = make(server)
    bars = client.price_history("TECHM", dt.date(2026, 11, 23))
    assert [b.date for b in bars] == sorted(b.date for b in bars) and len(bars) == 19
    assert bars[0].close == 888.75 and bars[0].volume == 3180662
    assert server.calls[0][1]["interval"] == "daily" and server.calls[0][1]["from"] == "2026-11-23"
    assert client.calls_used == 1


def test_price_history_failure_is_unknown_not_empty(make):
    server = Server(get_company=lambda args: httpx.Response(200, json={"error": {"code": 1}}))
    assert make(server).price_history("TECHM", dt.date(2026, 11, 23)) is None
