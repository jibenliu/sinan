"""Canonical encoding, timestamps and domain row conversion."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from node.core.domain.model import Task, TaskPhase


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _digest(value: Any) -> str:
    return "sha256:" + hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _node_is_online(
    row: Any,
    *,
    now: datetime,
    window_seconds: int,
) -> bool:
    last_seen = row["last_seen"]
    if not isinstance(last_seen, str) or not last_seen:
        return False
    try:
        seen = _parse_time(last_seen)
    except (TypeError, ValueError):
        return False
    return (now - seen).total_seconds() <= window_seconds


def _task_from_row(row: Any) -> Task:
    return Task(
        task_id=row["task_id"],
        project_id=row["project_id"],
        creator=row["creator"],
        client_task_id=row["client_task_id"],
        goal_version=row["goal_version"],
        phase=TaskPhase(row["phase"]),
        rev=row["rev"],
        current_run_id=row["current_run_id"],
    )
