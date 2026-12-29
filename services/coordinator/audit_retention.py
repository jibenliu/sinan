"""Operator-controlled, dry-run-first retention for coordinator audit rows.

Run as::

    python -m services.coordinator.audit_retention --db coordinator.sqlite3 \
        --cutoff 2026-01-01T00:00:00Z

Without ``--apply`` this is a read-only dry run that prints the exact rows a
retention pass would remove. ``--apply`` requires an existing, verified audit
export file (``--export``) that covers every candidate row; rows belonging to
active/non-terminal tasks, active runs or unexpired leases are always
protected. In phase 1 this tool only prunes append-only audit tables
(``context_manifests``, ``run_events``, ``outbox``); it never deletes tasks,
goals, approvals, commands, runs, leases or evidence bundles.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import defaultdict
from collections.abc import Mapping as MappingABC
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from .audit_export import (
    TERMINAL_TASK_PHASES,
    AuditToolError,
    _checked_db_path,
    _same_path,
    _write_text,
    check_required_tables,
    format_datetime,
    load_export_file,
    normalize_datetime,
    open_readonly_connection,
)


SCHEMA = "coordinator-retention-plan/v1"
TOOL = "services.coordinator.audit_retention"
TOOL_VERSION = "1"

REQUIRED_TABLES = (
    "tasks",
    "runs",
    "leases",
    "context_manifests",
    "run_events",
    "outbox",
)

SECTION_TABLES: dict[str, dict[str, str]] = {
    "contextManifests": {
        "table": "context_manifests",
        "id": "manifest_id",
        "timestamp": "created_at",
        "exportSection": "contextManifests",
        "exportId": "manifestId",
        "exportTimestamp": "createdAt",
    },
    "runEvents": {
        "table": "run_events",
        "id": "event_id",
        "timestamp": "observed_at",
        "exportSection": "runEvents",
        "exportId": "eventId",
        "exportTimestamp": "observedAt",
    },
    "outbox": {
        "table": "outbox",
        "id": "outbox_id",
        "timestamp": "created_at",
        "exportSection": "taskEvents",
        "exportId": "outboxId",
        "exportTimestamp": "createdAt",
    },
}

SECTION_ORDER = (
    "contextManifests",
    "runEvents",
    "outbox",
)

POLICY_NEVER_DELETES = (
    "tasks",
    "goal_versions",
    "runs",
    "leases",
    "approvals",
    "commands",
    "evidence_bundles",
    "nodes",
    "pairings",
    "devices",
    "idempotency_keys",
)


def _open_write_connection(db_path: str | os.PathLike[str]) -> sqlite3.Connection:
    path = _checked_db_path(db_path)
    try:
        conn = sqlite3.connect(
            str(path),
            timeout=5.0,
            isolation_level=None,
        )
    except sqlite3.Error as error:
        raise AuditToolError(f"cannot open database for retention: {error}") from error
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA foreign_keys = ON")
    except sqlite3.Error as error:
        conn.close()
        raise AuditToolError(f"cannot configure database for retention: {error}") from error
    return conn


def _normalize_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    return normalize_datetime(now, name="now")


def _parse_ts(value: Any, *, context: str) -> datetime | None:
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


def _outbox_payload_task_id(raw: Any) -> str | None:
    if raw is None:
        return None
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    if isinstance(payload, dict):
        task_id = payload.get("taskId")
        if isinstance(task_id, str) and task_id.strip():
            return task_id
    return None


def _task_protection(
    conn: sqlite3.Connection,
    *,
    now: datetime,
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    tasks = {
        row["task_id"]: row["phase"]
        for row in conn.execute(
            "SELECT task_id, phase FROM tasks ORDER BY task_id"
        ).fetchall()
    }
    runs_by_task: dict[str, list[str]] = defaultdict(list)
    for row in conn.execute(
        "SELECT task_id, state FROM runs ORDER BY task_id, run_id"
    ).fetchall():
        runs_by_task[row["task_id"]].append(row["state"])
    leases_by_task: dict[str, list[str]] = defaultdict(list)
    for row in conn.execute(
        "SELECT task_id, expires_at FROM leases ORDER BY task_id"
    ).fetchall():
        leases_by_task[row["task_id"]].append(row["expires_at"])

    protected: dict[str, dict[str, Any]] = {}
    for task_id in sorted(tasks):
        phase = tasks[task_id]
        reasons: list[str] = []
        if phase not in TERMINAL_TASK_PHASES:
            reasons.append(f"phase:{phase}")
        active_run_states = sorted(
            {state for state in runs_by_task.get(task_id, []) if state != "CLOSED"}
        )
        if active_run_states:
            reasons.append("active_run:" + ",".join(active_run_states))
        for expires_at in leases_by_task.get(task_id, []):
            try:
                expiry = _parse_ts(
                    expires_at,
                    context=f"leases.expires_at ({task_id})",
                )
            except AuditToolError:
                reasons.append("lease:invalid_expiry")
                continue
            if expiry is None or expiry > now:
                reasons.append("lease:unexpired")
                break
        if reasons:
            protected[task_id] = {
                "taskId": task_id,
                "phase": phase,
                "reasons": reasons,
            }
    return protected, tasks


def _empty_skipped() -> dict[str, dict[str, int]]:
    return {
        section: {
            "protected": 0,
            "unknownTask": 0,
            "invalidTimestamp": 0,
        }
        for section in SECTION_ORDER
    }


def _collect_plan(
    conn: sqlite3.Connection,
    *,
    cutoff: datetime,
    now: datetime,
) -> dict[str, Any]:
    protected, tasks = _task_protection(conn, now=now)
    candidates: dict[str, list[dict[str, Any]]] = {
        section: [] for section in SECTION_ORDER
    }
    skipped = _empty_skipped()

    def classify(
        *,
        section: str,
        task_id: str | None,
        timestamp_value: Any,
        candidate: dict[str, Any],
    ) -> None:
        try:
            timestamp = _parse_ts(
                timestamp_value,
                context=f"{SECTION_TABLES[section]['table']}.{SECTION_TABLES[section]['timestamp']}",
            )
        except AuditToolError:
            skipped[section]["invalidTimestamp"] += 1
            return
        if timestamp is None or timestamp >= cutoff:
            return
        if task_id is None or task_id not in tasks:
            skipped[section]["unknownTask"] += 1
            return
        if task_id in protected:
            skipped[section]["protected"] += 1
            return
        candidates[section].append(candidate)

    manifest_rows = conn.execute(
        """
        SELECT manifest_id, task_id, created_at
        FROM context_manifests
        ORDER BY created_at, manifest_id
        """
    ).fetchall()
    for row in manifest_rows:
        classify(
            section="contextManifests",
            task_id=row["task_id"],
            timestamp_value=row["created_at"],
            candidate={
                "manifestId": row["manifest_id"],
                "taskId": row["task_id"],
                "createdAt": row["created_at"],
            },
        )

    event_rows = conn.execute(
        """
        SELECT event_id, task_id, observed_at
        FROM run_events
        ORDER BY observed_at, event_id
        """
    ).fetchall()
    for row in event_rows:
        classify(
            section="runEvents",
            task_id=row["task_id"],
            timestamp_value=row["observed_at"],
            candidate={
                "eventId": row["event_id"],
                "taskId": row["task_id"],
                "observedAt": row["observed_at"],
            },
        )

    outbox_rows = conn.execute(
        """
        SELECT outbox_id, task_id, payload_json, created_at
        FROM outbox
        ORDER BY outbox_id
        """
    ).fetchall()
    for row in outbox_rows:
        task_id = row["task_id"]
        if not isinstance(task_id, str) or not task_id.strip():
            task_id = _outbox_payload_task_id(row["payload_json"])
        classify(
            section="outbox",
            task_id=task_id,
            timestamp_value=row["created_at"],
            candidate={
                "outboxId": row["outbox_id"],
                "taskId": task_id,
                "createdAt": row["created_at"],
            },
        )

    counts = {
        section: len(candidates[section]) for section in SECTION_ORDER
    }
    counts["total"] = sum(counts[section] for section in SECTION_ORDER)
    return {
        "protectedTasks": [
            protected[task_id] for task_id in sorted(protected)
        ],
        "candidates": candidates,
        "counts": counts,
        "skipped": skipped,
    }


def _policy() -> dict[str, Any]:
    return {
        "tables": [
            SECTION_TABLES[section]["table"] for section in SECTION_ORDER
        ],
        "timestampFields": {
            SECTION_TABLES[section]["table"]: SECTION_TABLES[section][
                "timestamp"
            ]
            for section in SECTION_ORDER
        },
        "olderThanCutoff": True,
        "terminalTaskPhases": sorted(TERMINAL_TASK_PHASES),
        "protectNonTerminalTasks": True,
        "protectActiveRuns": True,
        "protectUnexpiredLeases": True,
        "neverDeletes": list(POLICY_NEVER_DELETES),
        "automatic": False,
    }


def _export_coverage(
    export_bundle: Mapping[str, Any],
    candidates: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, Any]:
    task_bundles = {
        task_bundle.get("taskId"): task_bundle
        for task_bundle in export_bundle.get("tasks", [])
        if isinstance(task_bundle, MappingABC)
    }
    missing: list[str] = []
    checked = 0
    for section in SECTION_ORDER:
        meta = SECTION_TABLES[section]
        for candidate in candidates.get(section, []):
            checked += 1
            task_id = candidate.get("taskId")
            task_bundle = task_bundles.get(task_id)
            if not isinstance(task_bundle, MappingABC):
                missing.append(
                    f"{section}:{candidate.get(meta['exportId'])} "
                    f"(task {task_id} not exported)"
                )
                continue
            exported = task_bundle.get(meta["exportSection"], [])
            if not isinstance(exported, list):
                missing.append(
                    f"{section}:{candidate.get(meta['exportId'])} "
                    f"(section {meta['exportSection']} missing)"
                )
                continue
            exported_ids = {
                str(item.get(meta["exportId"]))
                for item in exported
                if isinstance(item, MappingABC)
            }
            if str(candidate.get(meta["exportId"])) not in exported_ids:
                missing.append(
                    f"{section}:{candidate.get(meta['exportId'])}"
                )
    return {
        "checked": checked,
        "covered": not missing,
        "missing": missing,
    }


def _export_info(
    export_path: str | os.PathLike[str],
    export_bundle: Mapping[str, Any],
    coverage: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "path": os.fspath(export_path),
        "schema": export_bundle["manifest"].get("schema"),
        "bundleDigest": export_bundle.get("bundleDigest"),
        "checkedCandidates": coverage["checked"],
        "coversCandidates": coverage["covered"],
        "missingCandidates": list(coverage["missing"]),
    }


def _plan_response(
    *,
    mode: str,
    cutoff: datetime,
    raw_plan: Mapping[str, Any],
    export_info: Mapping[str, Any] | None,
) -> dict[str, Any]:
    counts = raw_plan["counts"]
    response: dict[str, Any] = {
        "schema": SCHEMA,
        "tool": TOOL,
        "toolVersion": TOOL_VERSION,
        "mode": mode,
        "dryRun": mode == "dry-run",
        "cutoff": format_datetime(cutoff),
        "policy": _policy(),
        "protectedTasks": raw_plan["protectedTasks"],
        "skipped": raw_plan["skipped"],
        "candidates": raw_plan["candidates"],
        "counts": dict(counts),
        "export": export_info,
        "noop": counts["total"] == 0,
    }
    if mode == "apply":
        response["applied"] = True
        response["deleted"] = dict(counts)
    else:
        response["applied"] = False
        response["wouldDelete"] = dict(counts)
    return response


def build_retention_plan(
    db_path: str | os.PathLike[str],
    cutoff: datetime | str,
    *,
    now: datetime | None = None,
    export_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Read-only retention plan; never mutates the database."""
    cutoff_dt = normalize_datetime(cutoff, name="cutoff")
    now_dt = _normalize_now(now)
    export_bundle = None
    export_info = None
    if export_path is not None:
        export_path_str = os.fspath(export_path)
        export_bundle = load_export_file(export_path_str)
    conn = open_readonly_connection(db_path)
    try:
        check_required_tables(conn, REQUIRED_TABLES)
        try:
            conn.execute("BEGIN")
            raw_plan = _collect_plan(conn, cutoff=cutoff_dt, now=now_dt)
            conn.execute("COMMIT")
        except sqlite3.Error as error:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise AuditToolError(f"cannot read database snapshot: {error}") from error
    finally:
        conn.close()
    if export_bundle is not None:
        coverage = _export_coverage(export_bundle, raw_plan["candidates"])
        export_info = _export_info(export_path or "", export_bundle, coverage)
    return _plan_response(
        mode="dry-run",
        cutoff=cutoff_dt,
        raw_plan=raw_plan,
        export_info=export_info,
    )


def _delete_candidates(
    conn: sqlite3.Connection,
    candidates: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, int]:
    deleted: dict[str, int] = {}
    chunk_size = 500
    for section in SECTION_ORDER:
        meta = SECTION_TABLES[section]
        ids = [candidate[meta["exportId"]] for candidate in candidates[section]]
        deleted_count = 0
        for start in range(0, len(ids), chunk_size):
            chunk = ids[start : start + chunk_size]
            placeholders = ", ".join("?" for _ in chunk)
            cursor = conn.execute(
                f"DELETE FROM {meta['table']} "
                f"WHERE {meta['id']} IN ({placeholders})",
                tuple(chunk),
            )
            if cursor.rowcount != len(chunk):
                raise AuditToolError(
                    f"{meta['table']} changed during apply; rolled back"
                )
            deleted_count += cursor.rowcount
        deleted[section] = deleted_count
    deleted["total"] = sum(deleted[section] for section in SECTION_ORDER)
    return deleted


def apply_retention(
    db_path: str | os.PathLike[str],
    cutoff: datetime | str,
    *,
    export_path: str | os.PathLike[str],
    now: datetime | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    """Prune audit rows after verifying an existing export covers candidates."""
    if export_path is None:
        raise AuditToolError(
            "--apply requires --export <existing audit export file> "
            "(export-before-prune)"
        )
    export_path_str = os.fspath(export_path)
    cutoff_dt = normalize_datetime(cutoff, name="cutoff")
    now_dt = _normalize_now(now)
    export_bundle = load_export_file(export_path_str)
    conn = _open_write_connection(db_path)
    try:
        check_required_tables(conn, REQUIRED_TABLES)
        try:
            conn.execute("BEGIN IMMEDIATE")
            raw_plan = _collect_plan(conn, cutoff=cutoff_dt, now=now_dt)
            coverage = _export_coverage(export_bundle, raw_plan["candidates"])
            if not coverage["covered"]:
                sample = ", ".join(coverage["missing"][:5])
                raise AuditToolError(
                    "export file does not cover retention candidates "
                    f"({len(coverage['missing'])} missing: {sample}); "
                    "run a fresh export before pruning"
                )
            deleted = _delete_candidates(conn, raw_plan["candidates"])
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
    except sqlite3.Error as error:
        raise AuditToolError(f"cannot apply retention: {error}") from error
    finally:
        conn.close()
    export_info = _export_info(export_path_str, export_bundle, coverage)
    response = _plan_response(
        mode="apply",
        cutoff=cutoff_dt,
        raw_plan=raw_plan,
        export_info=export_info,
    )
    if deleted != response["counts"]:
        raise AuditToolError("retention deletion count mismatch")
    return response


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m services.coordinator.audit_retention",
        description=(
            "Dry-run-first retention for append-only coordinator audit rows "
            "(context manifests, run events, outbox). --apply requires an "
            "existing verified audit export covering every candidate."
        ),
    )
    parser.add_argument("--db", required=True, help="Coordinator SQLite DB path.")
    parser.add_argument(
        "--cutoff",
        "--before",
        "--older-than",
        dest="cutoff",
        required=True,
        help="Remove audit rows strictly older than this ISO-8601 UTC time.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        dest="apply",
        action="store_false",
        help="Print the plan only (default; never mutates the DB).",
    )
    mode.add_argument(
        "--apply",
        dest="apply",
        action="store_true",
        help="Delete planned rows; requires --export covering candidates.",
    )
    parser.set_defaults(apply=False)
    parser.add_argument(
        "--export",
        "--export-file",
        dest="export",
        help=(
            "Existing JSON/JSONL audit export file (required with --apply; "
            "optional verification input for --dry-run)."
        ),
    )
    parser.add_argument(
        "--confirm",
        "--yes",
        dest="confirm",
        action="store_true",
        help="Explicit operator confirmation (optional in addition to --export).",
    )
    parser.add_argument(
        "--out",
        help="Write the JSON plan/result to a file (default: stdout).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.out is not None and os.fspath(args.out) != "-":
            if _same_path(args.out, args.db):
                raise AuditToolError(
                    "output path must not overwrite the database file"
                )
            if args.export is not None and _same_path(args.out, args.export):
                raise AuditToolError(
                    "output path must not overwrite the audit export file"
                )
        if args.apply:
            if not args.export:
                raise AuditToolError(
                    "--apply requires --export <existing audit export file> "
                    "(export-before-prune); run --dry-run first"
                )
            result = apply_retention(
                args.db,
                args.cutoff,
                export_path=args.export,
                confirm=args.confirm,
            )
        else:
            result = build_retention_plan(
                args.db,
                args.cutoff,
                export_path=args.export,
            )
        text = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
        _write_text(text, args.out)
        return 0
    except AuditToolError as error:
        print(f"audit retention failed: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
