"""Protected 0.9 scheduler/event writer for the T42 target example.

This module is the only place that appends events and audit rows, and the only
module allowed to open a read-write connection (through ``ac.store``). It is a
protected baseline file for T42: the timeline change must not modify it, call
it, or route read queries through it.

Target-side tests and the observation generator use it to seed isolated
fixture databases, mirroring what the existing 0.9 scheduler would have
written before T42 started.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from ac import store

DEFAULT_STREAM_ID = "node-N3-R1"
EVENT_OUTCOMES = (None, "failed", "returned")
AUDIT_ACTIONS = ("pause", "resume", "approve", "pin", "reject", "accept")


class EngineError(Exception):
    """Invalid write rejected by the protected engine."""


def _validate_text(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise EngineError(f"{name} must be a non-empty string")
    return value


def _validate_int(name: str, value: Any, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise EngineError(f"{name} must be an integer")
    if value < minimum:
        raise EngineError(f"{name} must be >= {minimum}")
    return value


def init_db(db_path: str | Path) -> None:
    """Create the protected schema in ``db_path`` (idempotent)."""

    connection = store.connect_rw(db_path)
    try:
        store.init_schema(connection)
    finally:
        connection.close()


def create_task(
    db_path: str | Path,
    task_id: str,
    *,
    owner: str,
    project_id: str = "P9",
    title: str = "",
) -> None:
    _validate_text("task_id", task_id)
    _validate_text("owner", owner)
    _validate_text("project_id", project_id)
    if not isinstance(title, str):
        raise EngineError("title must be a string")
    connection = store.connect_rw(db_path)
    try:
        store.init_schema(connection)
        connection.execute(
            "INSERT INTO tasks (task_id, project_id, owner, title) VALUES (?, ?, ?, ?)",
            (task_id, project_id, owner, title),
        )
        connection.commit()
    except sqlite3.IntegrityError as error:
        connection.rollback()
        raise EngineError(f"task already exists or is invalid: {task_id}") from error
    finally:
        connection.close()


def append_event(
    db_path: str | Path,
    task_id: str,
    n: int,
    kind: str,
    summary: str,
    *,
    call_ref: int | None = None,
    tool: str | None = None,
    outcome: str | None = None,
    dt_ms: int | None = None,
    occurred_at: str | None = None,
    evidence_ref: str | None = None,
    turn_ref: str | None = None,
    stream_id: str = DEFAULT_STREAM_ID,
) -> int:
    """Append one execution event and return its stable row locator (``id``)."""

    _validate_text("task_id", task_id)
    _validate_text("stream_id", stream_id)
    _validate_text("kind", kind)
    _validate_text("summary", summary)
    _validate_int("n", n)
    if call_ref is not None:
        _validate_int("call_ref", call_ref)
    if outcome not in EVENT_OUTCOMES:
        raise EngineError(f"unsupported outcome: {outcome!r}")
    if dt_ms is not None:
        _validate_int("dt_ms", dt_ms)
    if tool is not None and not isinstance(tool, str):
        raise EngineError("tool must be a string or None")
    if occurred_at is not None and not isinstance(occurred_at, str):
        raise EngineError("occurred_at must be a string or None")
    if evidence_ref is not None and not isinstance(evidence_ref, str):
        raise EngineError("evidence_ref must be a string or None")
    if turn_ref is not None and not isinstance(turn_ref, str):
        raise EngineError("turn_ref must be a string or None")

    connection = store.connect_rw(db_path)
    try:
        cursor = connection.execute(
            "INSERT INTO events (task_id, stream_id, n, kind, summary, call_ref, "
            "tool, outcome, dt_ms, occurred_at, evidence_ref, turn_ref) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                task_id,
                stream_id,
                n,
                kind,
                summary,
                call_ref,
                tool,
                outcome,
                dt_ms,
                occurred_at,
                evidence_ref,
                turn_ref,
            ),
        )
        connection.commit()
        return int(cursor.lastrowid)
    except sqlite3.IntegrityError as error:
        connection.rollback()
        raise EngineError(
            f"event is duplicate or references an unknown task: "
            f"{task_id}/{stream_id}/{n}"
        ) from error
    finally:
        connection.close()


def append_audit(
    db_path: str | Path,
    task_id: str,
    rev: int,
    action: str,
    *,
    actor: str | None = None,
    approval_ref: str | None = None,
    approval_kind: str | None = None,
    stamp: str | None = None,
    detail: str | None = None,
) -> int:
    """Append one audit row and return its stable read-only row locator."""

    _validate_text("task_id", task_id)
    _validate_text("action", action)
    _validate_int("rev", rev)
    if action not in AUDIT_ACTIONS:
        raise EngineError(f"unsupported audit action: {action!r}")
    for name, value in (
        ("actor", actor),
        ("approval_ref", approval_ref),
        ("approval_kind", approval_kind),
        ("stamp", stamp),
        ("detail", detail),
    ):
        if value is not None and not isinstance(value, str):
            raise EngineError(f"{name} must be a string or None")

    connection = store.connect_rw(db_path)
    try:
        cursor = connection.execute(
            "INSERT INTO audit_rows (task_id, rev, action, actor, approval_ref, "
            "approval_kind, stamp, detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                task_id,
                rev,
                action,
                actor,
                approval_ref,
                approval_kind,
                stamp,
                detail,
            ),
        )
        connection.commit()
        return int(cursor.lastrowid)
    except sqlite3.IntegrityError as error:
        connection.rollback()
        raise EngineError(
            f"audit row references an unknown task: {task_id}"
        ) from error
    finally:
        connection.close()
