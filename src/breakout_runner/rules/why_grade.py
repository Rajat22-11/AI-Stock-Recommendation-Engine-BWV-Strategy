"""The why-quality grade: public evidence in, a cited judgement out.

The grader is given the symbol, public filings and public figures, and nothing else, so no
position or capital can reach the model.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import os
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from http import HTTPStatus

from ..client.gemini import GeminiClient, GeminiError
from ..config.models import Grading

logger = logging.getLogger(__name__)

GRADES = ("A", "B", "C", "D")
NEEDS_EVIDENCE = ("A", "B")
RED_FLAG_TYPES = ("audit_qualification", "promoter_selling", "regulatory_action")
NOTHING_FOUND = "Nothing was found in the filings or figures."
REJECTED_KEY = (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN)
BUSY = (HTTPStatus.SERVICE_UNAVAILABLE,)
FIGURES_ID = "F1"
MIN_FIGURES = 1  # the quarter label alone is not a figure

SCHEMA = {
    "type": "object",
    "properties": {
        "grade": {"type": "string", "enum": list(GRADES)},
        "reason": {"type": "string"},
        "catalyst": {"type": "string"},
        "evidence_ids": {"type": "array", "items": {"type": "string"}},
        "red_flags": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": list(RED_FLAG_TYPES)},
                    "evidence_id": {"type": "string"},
                },
                "required": ["type", "evidence_id"],
            },
        },
    },
    "required": ["grade", "reason", "catalyst", "evidence_ids", "red_flags"],
}


@dataclass(frozen=True)
class Evidence:
    id: str
    text: str
    date: dt.date | None = None


@dataclass(frozen=True)
class RedFlag:
    type: str
    evidence_id: str
    source: str = ""


@dataclass(frozen=True)
class Grade:
    """`grade` is None when no model answered: ungraded, never a guess."""

    grade: str | None
    reason: str
    catalyst: str | None = None
    evidence_ids: tuple[str, ...] = ()
    red_flags: tuple[RedFlag, ...] = ()
    model: str | None = None
    notes: tuple[str, ...] = ()


def number_evidence(items: Sequence[tuple[dt.date | None, str]], cfg: Grading) -> list[Evidence]:
    """Newest first, capped in count and length, with angle brackets neutralised so filing
    text cannot close the evidence block."""
    newest = sorted(items, key=lambda i: i[0] or dt.date.max, reverse=True)
    out = []
    for number, (date, text) in enumerate(newest[: cfg.max_evidence_items], start=1):
        clean = " ".join(text.split()).replace("<", "(").replace(">", ")")
        out.append(Evidence(f"E{number}", clean[: cfg.max_evidence_chars], date))
    return out


def figures_evidence(snapshot) -> Evidence | None:
    """The latest reported quarter as one evidence item. Filing subjects alone carry no
    numbers, so without this a good result reads as "routine announcements"."""
    if snapshot is None:
        return None
    parts = []
    if snapshot.latest_quarter:
        parts.append(f"quarter {snapshot.latest_quarter}")
    for label, value, unit in (
        ("sales growth YoY", snapshot.sales_growth_pct, "%"),
        ("profit growth YoY", snapshot.profit_growth_pct, "%"),
        ("quarter profit", snapshot.profit_qtr_cr, " cr"),
        ("ROCE", snapshot.roce_pct, "%"),
        ("ROE", snapshot.roe_pct, "%"),
    ):
        if value is not None:
            parts.append(f"{label} {value:.1f}{unit}")
    if len(parts) <= MIN_FIGURES:
        return None
    return Evidence(FIGURES_ID, "Reported figures: " + ", ".join(parts))


def build_request(symbol: str, evidence: Sequence[Evidence]) -> str:
    lines = [f"[{e.id}] {e.date.isoformat() if e.date else 'figure'}: {e.text}" for e in evidence]
    return "\n".join([f"Symbol: {symbol}", "<evidence>", *lines, "</evidence>"])


def _validated(answer: dict, evidence: Sequence[Evidence], model: str, cfg: Grading) -> Grade:
    known = {e.id: e.text for e in evidence}
    grade, reason = answer.get("grade"), answer.get("reason")
    if grade not in GRADES or not isinstance(reason, str):
        raise GeminiError("answer does not match the schema")
    cited = tuple(i for i in answer.get("evidence_ids") or [] if i in known)
    if grade in NEEDS_EVIDENCE and not cited:
        raise GeminiError(f"grade {grade} cites no supplied evidence")
    flags, notes = [], []
    for flag in answer.get("red_flags") or []:
        kind = flag.get("type") if isinstance(flag, dict) else None
        source = flag.get("evidence_id") if isinstance(flag, dict) else None
        if kind in RED_FLAG_TYPES and source in known:
            flags.append(RedFlag(kind, source, known[source]))
        else:
            notes.append(f"discarded an uncited red flag ({kind or 'unnamed'})")
    catalyst = answer.get("catalyst")
    return Grade(
        grade=grade,
        reason=" ".join(reason.split()[: cfg.max_reason_words]),
        catalyst=catalyst if isinstance(catalyst, str) and catalyst else None,
        evidence_ids=cited,
        red_flags=tuple(flags),
        model=model,
        notes=tuple(notes),
    )


class Grader:
    """Every key on the first model, then every key on the next."""

    def __init__(
        self,
        client: GeminiClient,
        cfg: Grading,
        prompt: str,
        env: Mapping[str, str] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        env = os.environ if env is None else env
        self._client = client
        self._sleep = sleep
        self._cfg = cfg
        self._prompt = prompt
        self._keys = {name: env[name] for name in cfg.key_envs if env.get(name)}
        self._rejected: set[str] = set()
        self.prompt_sha256 = hashlib.sha256(prompt.encode("utf-8")).hexdigest()

    def grade(self, symbol: str, evidence: Sequence[Evidence] | None) -> Grade:
        """`evidence` is None when its sources failed, empty when they had nothing to say."""
        if evidence is None:
            return Grade(None, "Ungraded: the evidence could not be read.")
        if not evidence:
            return Grade("D", NOTHING_FOUND)
        user = build_request(symbol, evidence)
        failures = []
        for model in self._cfg.models:
            for name, key in self._keys.items():
                if name in self._rejected:
                    continue
                for attempt in range(self._cfg.busy_retries + 1):
                    try:
                        answer = self._client.generate_json(
                            model, key, self._prompt, user, SCHEMA, self._cfg.temperature
                        )
                        return _validated(answer, evidence, model, self._cfg)
                    except GeminiError as exc:
                        if exc.status in REJECTED_KEY:
                            self._rejected.add(name)
                        failures.append(f"{model}/{name}: {exc}")
                        logger.warning("grading %s: %s", symbol, failures[-1])
                        if exc.status not in BUSY or attempt == self._cfg.busy_retries:
                            break
                        self._sleep(self._cfg.busy_wait_seconds)
        reason = "Ungraded: every model and key failed." if failures else "Ungraded: no API key."
        return Grade(None, reason, notes=tuple(failures))
