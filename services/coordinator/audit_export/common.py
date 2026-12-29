"""Shared constants, errors, settings and time/JSON/SQLite helpers.

Extracted from :mod:`services.coordinator.audit_export` so that row views,
bundle assembly, codecs, push delivery and the CLI can share one definition
of the bundle schema, errors and read-only database access. Every name is
re-exported by the facade module for backwards compatibility.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


SCHEMA = "coordinator-audit-bundle/v1"
TOOL = "services.coordinator.audit_export"
TOOL_VERSION = "1"

PUSH_USER_AGENT = "AgentConsistency-AuditExport/1.0"
PUSH_EVENT = "audit-export"
PUSH_URL_ENV = "AC_AUDIT_PUSH_URL"
PUSH_SECRET_ENV = "AC_AUDIT_PUSH_SECRET"
DEFAULT_PUSH_TIMEOUT = 10.0
MIN_PUSH_TIMEOUT = 1.0
MAX_PUSH_TIMEOUT = 120.0
PUSH_MAX_RESPONSE_BYTES = 4096
PUSH_FAILURE_EXIT = 3
PUSH_STATE_SCHEMA = "agentconsistency-audit-push-state/v1"
PUSH_DLQ_SCHEMA = "agentconsistency-audit-dlq/v1"
PUSH_SUMMARY_SCHEMA = "agentconsistency-audit-push-summary/v1"
DEFAULT_PUSH_MAX_ATTEMPTS = 1
MAX_PUSH_MAX_ATTEMPTS = 10
DEFAULT_PUSH_RETRY_BASE_MS = 250
DEFAULT_PUSH_RETRY_MAX_MS = 5000
MAX_PUSH_RETRY_WINDOW_MS = 60000
DEFAULT_PUSH_OVERLAP_SECONDS = 300
MAX_PUSH_OVERLAP_SECONDS = 86400
MAX_RETRY_AFTER_SECONDS = 3600.0

TERMINAL_TASK_PHASES = frozenset({"DONE", "CANCELLED", "FAILED"})
CONTROL_COMMAND_KINDS = frozenset(
    {"REQUEST_STOP", "CANCEL_RUN", "REQUEST_REPLAN", "STEER_RUN"}
)

REQUIRED_TABLES = (
    "tasks",
    "goal_versions",
    "runs",
    "leases",
    "approvals",
    "commands",
    "outbox",
    "run_events",
    "evidence_bundles",
    "context_manifests",
    "run_handoffs",
    "takeover_requests",
    "takeover_bundles",
)

SECTION_ORDER = (
    "goalVersions",
    "runs",
    "handoffs",
    "takeovers",
    "leases",
    "approvals",
    "commands",
    "taskEvents",
    "runEvents",
    "evidenceBundles",
    "contextManifests",
)

SECTION_TIMESTAMP_FIELDS: dict[str, tuple[str, ...]] = {
    "goalVersions": ("createdAt",),
    "runs": ("createdAt", "updatedAt"),
    "handoffs": ("createdAt",),
    "takeovers": ("createdAt", "updatedAt"),
    "leases": ("createdAt", "updatedAt"),
    "approvals": ("createdAt", "updatedAt"),
    "commands": ("createdAt", "updatedAt"),
    "taskEvents": ("createdAt",),
    "runEvents": ("observedAt",),
    "evidenceBundles": ("createdAt",),
    "contextManifests": ("createdAt",),
}


class AuditToolError(Exception):
    """Expected operator-facing export/retention error."""


class AuditPushError(AuditToolError):
    """Delivery failure for a signed audit push (mapped to exit 3).

    ``retryable``/``status``/``retry_after``/``attempts`` are additive
    operator-tooling metadata; ``str(error)`` keeps the legacy fixed message
    so default (no new flags) output is byte-identical.
    """

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        retryable: bool = False,
        retry_after: float | None = None,
        attempts: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.retry_after = retry_after
        self.attempts = attempts or []


@dataclass(frozen=True)
class AuditPushSettings:
    url: str
    secret: str = field(repr=False)
    timeout: float = DEFAULT_PUSH_TIMEOUT


# ---------------------------------------------------------------------------
# Time and canonical JSON helpers (shared with audit_retention)


def normalize_datetime(value: datetime | str, *, name: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise AuditToolError(
                f"{name} must be a non-empty ISO-8601 date-time"
            )
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as error:
            raise AuditToolError(
                f"{name} must be an ISO-8601 date-time: {value!r}"
            ) from error
    else:
        raise AuditToolError(f"{name} must be an ISO-8601 date-time")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def format_datetime(value: datetime) -> str:
    return (
        value.astimezone(timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


def normalize_time_window(
    since: datetime | str | None,
    until: datetime | str | None,
) -> tuple[datetime | None, datetime | None]:
    since_dt = (
        normalize_datetime(since, name="since") if since is not None else None
    )
    until_dt = (
        normalize_datetime(until, name="until") if until is not None else None
    )
    if since_dt is not None and until_dt is not None and since_dt > until_dt:
        raise AuditToolError("since must not be after until")
    return since_dt, until_dt


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def sha256_digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Database access


def _checked_db_path(db_path: str | os.PathLike[str]) -> Path:
    if not isinstance(db_path, (str, os.PathLike)):
        raise AuditToolError("db must be a filesystem path")
    raw = os.fspath(db_path)
    if not isinstance(raw, str) or not raw.strip():
        raise AuditToolError("db must be a non-empty filesystem path")
    if raw == ":memory:":
        raise AuditToolError(
            "audit tooling requires a SQLite file, not :memory:"
        )
    path = Path(raw).expanduser()
    if not path.exists():
        raise AuditToolError(f"database file not found: {raw}")
    if not path.is_file():
        raise AuditToolError(f"database path is not a regular file: {raw}")
    return path


def open_readonly_connection(db_path: str | os.PathLike[str]) -> sqlite3.Connection:
    """Open an existing coordinator SQLite file strictly read-only."""
    path = _checked_db_path(db_path)
    resolved = path.resolve()
    uri = resolved.as_uri() + "?mode=ro"
    # When no committed WAL data is pending, immutable read-only mode avoids
    # creating transient -wal/-shm sidecars (and works on read-only dirs).
    # If a non-empty WAL exists, use a normal read-only connection so pending
    # commits are visible.
    wal_path = Path(str(resolved) + "-wal")
    try:
        has_wal_data = wal_path.exists() and wal_path.stat().st_size > 0
    except OSError:
        has_wal_data = True
    if not has_wal_data:
        uri += "&immutable=1"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0, isolation_level=None)
    except sqlite3.Error as error:
        raise AuditToolError(f"cannot open database read-only: {error}") from error
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
    except sqlite3.Error as error:
        conn.close()
        raise AuditToolError(f"cannot configure read-only database: {error}") from error
    return conn


def check_required_tables(
    conn: sqlite3.Connection,
    tables: Sequence[str],
) -> None:
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    except sqlite3.Error as error:
        raise AuditToolError(f"cannot inspect database schema: {error}") from error
    names = {str(row[0]) for row in rows}
    missing = sorted(set(tables) - names)
    if missing:
        raise AuditToolError(
            "not a coordinator database (missing tables: "
            + ", ".join(missing)
            + ")"
        )


# ---------------------------------------------------------------------------
# Input/config normalization


def _normalize_task_ids(
    task_ids: str | Iterable[str] | None,
) -> list[str] | None:
    if task_ids is None:
        return None
    if isinstance(task_ids, str):
        raw_values: Iterable[str] = task_ids.split(",")
    else:
        raw_values = task_ids
    normalized: list[str] = []
    for raw in raw_values:
        if not isinstance(raw, str):
            raise AuditToolError("task ids must be strings")
        for part in raw.split(","):
            value = part.strip()
            if not value:
                raise AuditToolError("task ids must be non-empty")
            if value not in normalized:
                normalized.append(value)
    if not normalized:
        return None
    return sorted(normalized)


def _safe_json(raw: Any, *, context: str) -> Any:
    if raw is None:
        return None
    if isinstance(raw, (dict, list, int, float, bool)):
        return raw
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError) as error:
        raise AuditToolError(f"invalid JSON in {context}") from error


def _parse_db_timestamp(value: Any, *, context: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise AuditToolError(f"invalid timestamp for {context}: {value!r}")
    try:
        return normalize_datetime(value, name=context)
    except AuditToolError as error:
        raise AuditToolError(
            f"invalid timestamp for {context}: {value!r}"
        ) from error


def _timestamp_matches(
    record: Mapping[str, Any],
    fields: Sequence[str],
    since: datetime | None,
    until: datetime | None,
    *,
    context: str,
) -> bool:
    if since is None and until is None:
        return True
    for field in fields:
        value = record.get(field)
        parsed = _parse_db_timestamp(value, context=f"{context}.{field}")
        if parsed is None:
            continue
        if since is not None and parsed < since:
            continue
        if until is not None and parsed > until:
            continue
        return True
    return False


def _matches_window(
    record: Mapping[str, Any],
    fields: Sequence[str],
    since: datetime | None,
    until: datetime | None,
    *,
    context: str,
) -> bool:
    return _timestamp_matches(
        record,
        fields,
        since,
        until,
        context=context,
    )


def _natural_version_key(version: str) -> tuple[int, Any]:
    return (0, int(version)) if version.isdigit() else (1, version)
