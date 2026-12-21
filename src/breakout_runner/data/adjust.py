"""Puts MCapital's adjusted prices and the archive's raw volumes on one footing.

After a bonus or split the source halves every earlier price but leaves every earlier volume
as traded, so a baseline built from them would sit at half the true level and fake a volume
surge. The archive's close of the same day, divided by the adjusted close, is the factor the
shares multiplied by; earlier volumes are scaled by it.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable

from ..client.endpoints import PriceBar
from ..client.nse import DailyBar


def rescale_volumes(
    adjusted: Iterable[PriceBar], raw: Iterable[DailyBar]
) -> tuple[list[PriceBar], list[str]]:
    """Bars with volumes on the adjusted basis and `raw_close` set to the archive's close, plus
    the dates the archive had no bar for. A date with no archive bar keeps its volume as it is,
    and the caller must treat it as a data gap."""
    closes = {bar.day.isoformat(): bar.close for bar in raw}
    scaled, unmatched = [], []
    for bar in adjusted:
        raw_close = closes.get(bar.date)
        if raw_close is None or not bar.close or bar.volume is None:
            unmatched.append(bar.date)
            scaled.append(bar)
            continue
        factor = raw_close / bar.close
        scaled.append(
            dataclasses.replace(bar, volume=round(bar.volume * factor), raw_close=raw_close)
        )
    return scaled, unmatched
