"""The Render web service: an authenticated request starts one scan in a background thread.

The service has no scheduler. cron-job.org (or the owner) calls it; during the observation
phase the Claude audit routine calls it too, with a secret that can only start dry runs. The
reply is 202 at once, carrying a `run_ref` that the run's audit record also carries.
"""

from __future__ import annotations

import datetime as dt
import hmac
import json
import logging
import os
import threading
import uuid
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import cli
from .units import DEFAULT_PORT

logger = logging.getLogger("breakout_runner.service")

SECRET_HEADER = "X-Runner-Secret"
OWNER_SECRET_ENV = "RUNNER_SECRET"
AUDIT_SECRET_ENV = "AUDIT_SECRET"
PORT_ENV = "PORT"

RUN_PATH = "/run"
HEALTH_PATH = "/health"
ROOT_PATH = "/"
TRUE_WORDS = frozenset({"1", "true", "yes"})
FALSE_WORDS = frozenset({"0", "false", "no"})

Runner = Callable[..., int]


class RunGate:
    """At most one scan at a time. `try_start` returns False while one is running."""

    def __init__(self) -> None:
        self._lock = threading.Lock()

    def try_start(self, work: Callable[[], None]) -> bool:
        if not self._lock.acquire(blocking=False):
            return False

        def wrapped() -> None:
            try:
                work()
            finally:
                self._lock.release()

        threading.Thread(target=wrapped, daemon=True).start()
        return True


def parse_request(query: dict[str, list[str]]) -> tuple[str, bool, dt.date | None]:
    """mode, dry_run (true unless the request says otherwise) and an optional date."""
    mode = (query.get("mode") or [cli.AUTO])[0]
    if mode not in cli.MODES:
        raise ValueError(f"unknown mode: {mode}")
    raw = (query.get("dry_run") or ["true"])[0].lower()
    if raw not in TRUE_WORDS | FALSE_WORDS:
        raise ValueError("dry_run must be true or false")
    today = query.get("today")
    return mode, raw in TRUE_WORDS, dt.date.fromisoformat(today[0]) if today else None


class Service:
    def __init__(self, config_path: Path, runner: Runner = cli.run, env=os.environ) -> None:
        self.config_path = config_path
        self.runner = runner
        self.owner = env.get(OWNER_SECRET_ENV, "")
        self.audit = env.get(AUDIT_SECRET_ENV, "")
        self.gate = RunGate()

    def caller(self, presented: str) -> str | None:
        """'owner', 'audit', or None. An unset secret never matches."""
        for name, secret in (("owner", self.owner), ("audit", self.audit)):
            if secret and hmac.compare_digest(presented.encode(), secret.encode()):
                return name
        return None

    def handle(self, presented: str, query: dict[str, list[str]]) -> tuple[int, dict]:
        if not self.owner:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"error": f"{OWNER_SECRET_ENV} is not set"}
        who = self.caller(presented)
        if who is None:
            return HTTPStatus.UNAUTHORIZED, {"error": "bad or missing secret"}
        try:
            mode, dry_run, today = parse_request(query)
        except ValueError as exc:
            return HTTPStatus.BAD_REQUEST, {"error": str(exc)}
        if who == "audit" and not dry_run:
            return HTTPStatus.FORBIDDEN, {"error": "this secret may only start dry runs"}
        run_ref = uuid.uuid4().hex

        def work() -> None:
            try:
                self.runner(self.config_path, mode, dry_run, today, True, run_ref)
            except BaseException:  # the audit record already carries the failure
                logger.exception("run %s failed", run_ref)

        if not self.gate.try_start(work):
            return HTTPStatus.CONFLICT, {"error": "a scan is already running"}
        return HTTPStatus.ACCEPTED, {
            "run_ref": run_ref,
            "mode": mode,
            "dry_run": dry_run,
            "today": today.isoformat() if today else None,
        }


def make_handler(service: Service) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            if urlsplit(self.path).path in (HEALTH_PATH, ROOT_PATH):
                self._send(HTTPStatus.OK, {"ok": True})
            else:
                self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_HEAD(self) -> None:  # noqa: N802
            """Render and uptime probes send HEAD; answer without a body."""
            known = urlsplit(self.path).path in (HEALTH_PATH, ROOT_PATH)
            self.send_response(HTTPStatus.OK if known else HTTPStatus.NOT_FOUND)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            parts = urlsplit(self.path)
            if parts.path != RUN_PATH:
                self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})
                return
            status, body = service.handle(
                self.headers.get(SECRET_HEADER, ""), parse_qs(parts.query)
            )
            self._send(status, body)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            logger.info("%s %s", self.address_string(), format % args)

    return Handler


def serve(config_path: Path) -> None:
    logging.basicConfig(level=logging.INFO)
    service = Service(config_path)
    port = int(os.environ.get(PORT_ENV, DEFAULT_PORT))
    ThreadingHTTPServer(("0.0.0.0", port), make_handler(service)).serve_forever()  # noqa: S104
