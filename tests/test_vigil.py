import httpx

from breakout_runner.client.vigil import VigilClient
from conftest import FIXTURES


def client(cfg, handler):
    return VigilClient(
        cfg.sources.vigil, cfg.http, transport=httpx.MockTransport(handler), sleep=lambda _: None
    )


def answering(name, seen=None):
    body = (FIXTURES / "vigil" / name).read_bytes()

    def handler(request):
        if seen is not None:
            seen.append(request.url)
        return httpx.Response(200, content=body)

    return handler


def test_zero_encumbrance_is_reported_as_zero(cfg):
    seen = []
    row = client(cfg, answering("diacabs.json", seen)).promoter_pledge("DIACABS")
    assert row.promoter_pledged_pct == 0.0  # 1.38% of shares are pledged, none by the promoter
    assert row.quarter_end == "2026-09-30"
    assert seen[0].path == "/vigil/v1/company/DIACABS"


def test_unknown_symbol_is_unknown_not_zero(cfg):
    assert client(cfg, answering("unknown.json")).promoter_pledge("ZZNOSUCH") is None


def test_outage_and_bad_body_are_unknown(cfg):
    assert client(cfg, lambda r: httpx.Response(503)).promoter_pledge("X") is None
    assert client(cfg, lambda r: httpx.Response(200, json={})).promoter_pledge("X") is None


def test_symbol_is_escaped_in_the_path(cfg):
    seen = []
    client(cfg, answering("unknown.json", seen)).promoter_pledge("M&M")
    assert seen[0].raw_path.startswith(b"/vigil/v1/company/M%26M?")
