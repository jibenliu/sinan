"""Goal clause types, response limits and canonical encodings."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


COMPILER_VERSION = "goal-compiler/1.0"
POLICY = "CANDIDATES_ONLY_REQUIRES_CONFIRMATION"
MAX_REQUIREMENT_CHARS = 8000
MAX_REF_ITEMS = 32
MAX_REF_CHARS = 200
MAX_BASE_GOAL_BYTES = 32768
MAX_RESPONSE_BYTES = 60 * 1024
MAX_CLAUSES = 32
MAX_QUESTIONS = 12
MAX_WARNINGS = 12
MAX_QUOTE_CHARS = 180
MAX_STATEMENT_CHARS = 450
MAX_RATIONALE_CHARS = 260
MAX_QUESTION_CHARS = 420
MAX_WARNING_CHARS = 300
MAX_PATH_CHARS = 200
MAX_GOAL_CLAUSES_PER_SIDE = 32


class CompileValidationError(ValueError):
    """Request/input validation error for GoalCompiler."""


@dataclass(frozen=True)
class _Segment:
    text: str
    start: int
    end: int
    question: bool = False


@dataclass(frozen=True)
class _Match:
    start: int
    end: int
    text: str
    kind: str = ""
    label: str = ""


def _now_iso(value: Any) -> str:
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str) and value:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        moment = datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (
        moment.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _canonical(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _digest(value: Any) -> str:
    return "sha256:" + hashlib.sha256(
        _canonical(value).encode("utf-8")
    ).hexdigest()


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"
