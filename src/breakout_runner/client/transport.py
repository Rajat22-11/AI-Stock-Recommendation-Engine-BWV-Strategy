"""Rate limiting and retries shared by the source clients."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from http import HTTPStatus

import httpx

from ..config.models import Http
from .http import ServiceUnavailable


class RateLimiter:
    """Sliding windows of (seconds, maximum requests); a call waits until all of them allow it."""

    def __init__(
        self,
        windows: list[tuple[float, int]],
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._windows = windows
        self._sleep = sleep
        self._clock = clock
        self._sent: deque[float] = deque()

    def wait(self) -> None:
        for seconds, maximum in self._windows:
            while True:
                now = self._clock()
                recent = [t for t in self._sent if now - t < seconds]
                if len(recent) < maximum:
                    break
                self._sleep(seconds - (now - recent[-maximum]))
        now = self._clock()
        self._sent.append(now)
        longest = max((seconds for seconds, _ in self._windows), default=0)
        while self._sent and now - self._sent[0] >= longest:
            self._sent.popleft()


def get_with_retries(
    http: httpx.Client,
    route: str,
    url: str,
    cfg: Http,
    *,
    params: dict | None = None,
    headers: dict | None = None,
    limiter: RateLimiter | None = None,
    sleep: Callable[[float], None] = time.sleep,
    method: str = "GET",
) -> httpx.Response:
    """GET (or `method`) that retries network errors, 429 and 5xx.

    Other statuses are returned to the caller.

    Errors name the route only, so a URL or header holding a token never reaches a log.
    """
    steps = cfg.backoff_seconds
    for attempt in range(cfg.retries + 1):
        if limiter:
            limiter.wait()
        try:
            response = http.request(method, url, params=params, headers=headers)
        except httpx.TransportError as exc:
            problem = type(exc).__name__
        else:
            status = response.status_code
            if status != HTTPStatus.TOO_MANY_REQUESTS and status < HTTPStatus.INTERNAL_SERVER_ERROR:
                return response
            problem = f"HTTP {status}"
        if attempt < cfg.retries:
            sleep(steps[min(attempt, len(steps) - 1)])
    raise ServiceUnavailable(f"{route}: {problem}")
