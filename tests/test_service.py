"""Task 6.2: the trigger endpoint answers 202, runs one scan at a time and guards live runs."""

import threading
from pathlib import Path

import pytest

from breakout_runner.service import Service

ENV = {"RUNNER_SECRET": "owner-secret", "AUDIT_SECRET": "audit-secret"}


class Recorder:
    def __init__(self, hold=None):
        self.calls = []
        self.started = threading.Event()
        self.hold = hold

    def __call__(self, *args):
        self.calls.append(args)
        self.started.set()
        if self.hold:
            self.hold.wait(5)
        return 0


def make(runner, env=ENV):
    return Service(Path("config.yaml"), runner, env)


def wait_idle(service):
    assert service.gate._lock.acquire(timeout=5)
    service.gate._lock.release()


def test_missing_server_secret_refuses_everything():
    service = make(Recorder(), {})
    status, _ = service.handle("", {})
    assert status == 503 and not service.gate._lock.locked()


def test_wrong_or_missing_secret_starts_nothing():
    run = Recorder()
    service = make(run)
    assert service.handle("", {})[0] == 401
    assert service.handle("nope", {})[0] == 401
    assert run.calls == []


def test_default_request_is_a_dry_run_and_returns_a_run_ref():
    run = Recorder()
    service = make(run)
    status, body = service.handle("owner-secret", {})
    wait_idle(service)
    assert status == 202 and body["dry_run"] is True and body["run_ref"]
    path, mode, dry, today, audit, ref = run.calls[0]
    assert (mode, dry, today, audit, ref) == ("auto", True, None, True, body["run_ref"])


def test_owner_may_ask_for_a_live_run():
    run = Recorder()
    service = make(run)
    status, body = service.handle("owner-secret", {"dry_run": ["false"]})
    wait_idle(service)
    assert status == 202 and body["dry_run"] is False and run.calls[0][2] is False


def test_audit_secret_cannot_start_a_live_run():
    run = Recorder()
    service = make(run)
    assert service.handle("audit-secret", {"dry_run": ["false"]})[0] == 403
    assert run.calls == []
    assert service.handle("audit-secret", {"dry_run": ["true"]})[0] == 202
    wait_idle(service)


def test_a_slow_scan_blocks_a_second_one_and_the_caller_is_not_kept_waiting():
    release = threading.Event()
    run = Recorder(hold=release)
    service = make(run)
    first, _ = service.handle("owner-secret", {})
    assert run.started.wait(5) and first == 202
    second, body = service.handle("owner-secret", {})
    assert second == 409 and "running" in body["error"]
    release.set()
    wait_idle(service)
    assert len(run.calls) == 1


def test_a_crashing_scan_frees_the_gate():
    def boom(*args):
        raise RuntimeError("x")

    service = make(boom)
    assert service.handle("owner-secret", {})[0] == 202
    wait_idle(service)
    assert service.handle("owner-secret", {})[0] == 202
    wait_idle(service)


@pytest.mark.parametrize(
    "query", [{"mode": ["bogus"]}, {"dry_run": ["maybe"]}, {"today": ["not-a-date"]}]
)
def test_bad_input_is_rejected(query):
    run = Recorder()
    assert make(run).handle("owner-secret", query)[0] == 400
    assert run.calls == []


def test_probes_get_an_answer_on_health_and_root_and_head():
    import http.client
    from http.server import HTTPServer

    from breakout_runner.service import make_handler

    server = HTTPServer(("127.0.0.1", 0), make_handler(make(Recorder())))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_address[1]
        seen = {}
        for method, path in [("GET", "/health"), ("GET", "/"), ("HEAD", "/"), ("GET", "/x")]:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(method, path)
            seen[(method, path)] = conn.getresponse().status
            conn.close()
    finally:
        server.shutdown()
    assert seen == {
        ("GET", "/health"): 200,
        ("GET", "/"): 200,
        ("HEAD", "/"): 200,
        ("GET", "/x"): 404,
    }
