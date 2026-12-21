"""The run record the audit routine checks, written on its own connection.

The tracker's session is read-only in shadow mode and may be rolled back after a failure, so
the record cannot share it.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from ..rules.types import Decision

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AuditRecord:
    run_ref: str
    mode: str
    data_date: str | None
    status: str
    coverage: float | None
    report: dict[str, Any]


def verdict_entry(decision: Decision, action: str) -> dict[str, Any]:
    """One evaluated signal with the numbers the routine recomputes."""
    raw = decision.raw
    measures = raw.get("measures") or {}
    return {
        "symbol": decision.symbol,
        "signal_date": decision.signal_date.isoformat(),
        "verdict": decision.verdict.value,
        "provisional": decision.provisional,
        "action": action,
        "close": decision.signal_close,
        "pivot": decision.pivot,
        "vol_mult": decision.vol_mult,
        "sma13": decision.sma13,
        "dist_sma_pct": decision.dist_sma_pct,
        "size_pct": decision.size_pct,
        "stop": decision.stop,
        "why_grade": decision.why_grade,
        "why": measures.get("why"),
        "rules_fired": raw.get("rules_fired", []),
        "data_gaps": raw.get("data_gaps", []),
        "notes": decision.notes,
    }


def write_audit(url: str, record: AuditRecord) -> bool:
    """False when the record could not be stored. A lost record never changes the run."""
    try:
        with psycopg.connect(url, autocommit=True, prepare_threshold=None) as conn:
            conn.execute(
                "insert into runner_audit(run_ref, mode, data_date, status, coverage, report) "
                "values (%s, %s, %s, %s, %s, %s)",
                [
                    record.run_ref,
                    record.mode,
                    record.data_date,
                    record.status,
                    record.coverage,
                    Jsonb(json.loads(json.dumps(record.report, default=str))),
                ],
            )
    except psycopg.Error as exc:
        logger.error("audit record not written: %s", type(exc).__name__)
        return False
    return True
