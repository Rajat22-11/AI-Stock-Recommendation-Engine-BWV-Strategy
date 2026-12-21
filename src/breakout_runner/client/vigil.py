"""Promoter pledge from Vigil: encumbered shares as a percentage of the promoter holding.

Vigil holds only the latest filed quarter. Any failure means unknown (None), never zero.
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from collections.abc import Callable
from urllib.parse import quote

import httpx

from ..config.models import Http, VigilSource
from ..units import SECONDS_PER_MINUTE
from .endpoints import PledgeRow
from .http import ServiceUnavailable
from .transport import RateLimiter, get_with_retries

logger = logging.getLogger(__name__)

FILED_QUARTER = "%d-%b-%Y"


class VigilClient:
    def __init__(
        self,
        cfg: VigilSource,
        http_cfg: Http,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._http_cfg = http_cfg
        self._sleep = sleep
        self._limiter = RateLimiter(
            [(SECONDS_PER_MINUTE, cfg.requests_per_minute)], sleep=sleep, clock=clock
        )
        self._http = httpx.Client(
            base_url=cfg.base_url,
            timeout=http_cfg.timeout_seconds,
            headers={"User-Agent": cfg.user_agent},
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def promoter_pledge(self, symbol: str) -> PledgeRow | None:
        try:
            response = get_with_retries(
                self._http,
                "vigil_pledge",
                f"company/{quote(symbol, safe='')}",
                self._http_cfg,
                params={"tables": "pledge_data"},
                limiter=self._limiter,
                sleep=self._sleep,
            )
            if not response.is_success:
                logger.warning("pledge %s: HTTP %s", symbol, response.status_code)
                return None
            rows = response.json()["sections"]["pledge_data"]["data"]
            dated = [
                (dt.datetime.strptime(r["shp_quarter"], FILED_QUARTER).date(), r) for r in rows
            ]
            if not dated:
                return None
            quarter, row = max(dated, key=lambda pair: pair[0])
            value = row["perc_encumbered_promoter"]
            return PledgeRow(symbol, quarter.isoformat(), None if value is None else float(value))
        except ServiceUnavailable as exc:
            logger.warning("pledge %s: %s", symbol, exc)
        except (KeyError, TypeError, ValueError):
            logger.warning("pledge %s: unexpected response", symbol)
        return None
