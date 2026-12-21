"""Errors shared by every source client."""

from __future__ import annotations


class ApiError(Exception):
    """A non-retryable response, such as a 400 or 404 for one symbol."""

    def __init__(self, route: str, status: int, code: str | None, message: str = ""):
        self.route = route
        self.status = status
        self.code = code
        super().__init__(f"{route}: HTTP {status} {code or ''} {message}".strip())


class ServiceUnavailable(Exception):
    """Retries ran out on network errors or 5xx responses."""
