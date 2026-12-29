"""Task bundle assembly, export entry point and bundle digests.

Filters/group projected rows into per-task bundles and computes the
canonical SHA-256 bundle digest verified by the codec and push layers.
"""

from __future__ import annotations

import hmac
import os
import sqlite3
from datetime import datetime
from typing import Any, Iterable, Mapping, Sequence

from ..approval_annotations import stored_annotations
from ..approval_reason import normalize_approval_reason
from .common import (
    REQUIRED_TABLES,
    SCHEMA,
    SECTION_ORDER,
    SECTION_TIMESTAMP_FIELDS,
    TOOL,
    TOOL_VERSION,
    AuditToolError,
    _matches_window,
    _natural_version_key,
    _normalize_task_ids,
    canonical_json,
    check_required_tables,
    format_datetime,
    normalize_time_window,
    open_readonly_connection,
    sha256_digest,
)
from .views import (
    _approval_view,
    _command_view,
    _context_manifest_view,
    _evidence_bundle_view,
    _goal_view,
    _group_rows_by_task,
    _handoff_view,
    _issue_origin_view,
    _latest_control_command,
    _lease_view,
    _load_audit_rows,
    _run_event_view,
    _run_view,
    _takeover_audit_view,
    _task_event_view,
    _task_projection,
)


def _build_task_bundle(
    task_row: Mapping[str, Any],
    rows: Mapping[str, list[Any]],
    *,
    since: datetime | None,
    until: datetime | None,
    include_full_manifests: bool,
    explicit: bool,
) -> dict[str, Any] | None:
    task_id = task_row["task_id"]
    runs = [_run_view(row) for row in rows["runs"]]
    handoff_views = [_handoff_view(row) for row in rows["handoffs"]]
    takeover_views = [
        _takeover_audit_view(row) for row in rows["takeovers"]
    ]
    commands = [_command_view(row) for row in rows["commands"]]
    latest_control = _latest_control_command(rows["commands"])
    current_run_id = task_row["current_run_id"]
    current_run_epoch: str | None = None
    current_run_node_id: str | None = None
    for run in runs:
        if run["runId"] == current_run_id:
            current_run_epoch = run["epoch"]
            current_run_node_id = run["nodeId"]
            break

    goal_views = [
        _goal_view(row)
        for row in sorted(
            rows["goals"],
            key=lambda row: (
                _natural_version_key(str(row["version"])),
                row["version"],
            ),
        )
    ]
    lease_views = [_lease_view(row) for row in rows["leases"]]
    decisions_by_approval: dict[str, list[dict[str, Any]]] = {}
    for decision_row in rows.get("approval_decisions", []):
        decisions_by_approval.setdefault(
            decision_row["approval_id"],
            [],
        ).append(
            {
                "decisionId": decision_row["decision_id"],
                "decisionSeq": int(decision_row["decision_seq"]),
                "actor": decision_row["actor"],
                "choice": decision_row["choice"],
                "reason": normalize_approval_reason(
                    decision_row["reason"],
                    strict=False,
                ),
                "annotations": stored_annotations(
                    decision_row["annotations_json"]
                ),
                "decidedAt": decision_row["created_at"],
            }
        )
    approval_views = [
        _approval_view(
            row,
            decisions_by_approval.get(row["approval_id"], []),
        )
        for row in rows["approvals"]
    ]
    task_event_views = [
        _task_event_view(row, task_id=resolved_task_id)
        for row, resolved_task_id in rows["outbox"]
    ]
    run_event_views = [_run_event_view(row) for row in rows["run_events"]]
    bundle_views = [
        _evidence_bundle_view(row) for row in rows["evidence_bundles"]
    ]
    manifest_views = [
        _context_manifest_view(
            row,
            include_full_manifests=include_full_manifests,
        )
        for row in rows["context_manifests"]
    ]

    sections: dict[str, list[dict[str, Any]]] = {
        "goalVersions": goal_views,
        "runs": runs,
        "handoffs": handoff_views,
        "takeovers": takeover_views,
        "leases": lease_views,
        "approvals": approval_views,
        "commands": commands,
        "taskEvents": task_event_views,
        "runEvents": run_event_views,
        "evidenceBundles": bundle_views,
        "contextManifests": manifest_views,
    }
    filtered_sections: dict[str, list[dict[str, Any]]] = {}
    for section in SECTION_ORDER:
        items = sections[section]
        fields = SECTION_TIMESTAMP_FIELDS[section]
        filtered_sections[section] = [
            item
            for item in items
            if _matches_window(
                item,
                fields,
                since,
                until,
                context=f"{section}.{task_id}",
            )
        ]

    latest_handoff: dict[str, Any] | None = None
    if current_run_id:
        for view in filtered_sections["handoffs"]:
            if view.get("toRunId") == current_run_id:
                latest_handoff = view
    latest_takeover: dict[str, Any] | None = None
    latest_takeover_id = (
        task_row["latest_takeover_id"]
        if "latest_takeover_id" in task_row.keys()
        else None
    )
    if isinstance(latest_takeover_id, str) and latest_takeover_id:
        for view in filtered_sections["takeovers"]:
            if view.get("takeoverId") == latest_takeover_id:
                latest_takeover = view
                break
    issue_origin_rows = rows.get("issue_tasks", [])
    issue_origin = _issue_origin_view(
        issue_origin_rows[0] if issue_origin_rows else None
    )
    task_projection = _task_projection(
        task_row,
        current_run_epoch=current_run_epoch,
        current_run_node_id=current_run_node_id,
        latest_control_command=latest_control,
        latest_handoff=latest_handoff,
        latest_takeover=latest_takeover,
        issue_origin=issue_origin,
    )

    if not explicit and (since is not None or until is not None):
        task_in_window = _matches_window(
            task_projection,
            ("createdAt", "updatedAt"),
            since,
            until,
            context=f"task.{task_id}",
        )
        has_related = any(filtered_sections[section] for section in SECTION_ORDER)
        if not task_in_window and not has_related:
            return None

    return {
        "taskId": task_id,
        "task": task_projection,
        **filtered_sections,
    }


def _bundle_counts(task_bundles: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts = {"tasks": len(task_bundles)}
    for section in SECTION_ORDER:
        counts[section] = sum(
            len(task_bundle.get(section, []))
            for task_bundle in task_bundles
        )
    return counts


def compute_bundle_digest(bundle: Mapping[str, Any]) -> str:
    """Digest canonical JSON of the bundle excluding ``bundleDigest``."""
    payload = {
        key: value
        for key, value in bundle.items()
        if key != "bundleDigest"
    }
    return sha256_digest(canonical_json(payload))


def verify_bundle_digest(bundle: Mapping[str, Any]) -> bool:
    digest = bundle.get("bundleDigest")
    if not isinstance(digest, str) or not digest.startswith("sha256:"):
        return False
    return hmac.compare_digest(digest, compute_bundle_digest(bundle))


def export_audit_bundle(
    db_path: str | os.PathLike[str],
    *,
    task_ids: str | Iterable[str] | None = None,
    since: datetime | str | None = None,
    until: datetime | str | None = None,
    include_full_manifests: bool = True,
    include_prompts: bool = False,
) -> dict[str, Any]:
    """Build a deterministic audit bundle for selected/all tasks (read-only)."""
    requested_tasks = _normalize_task_ids(task_ids)
    since_dt, until_dt = normalize_time_window(since, until)
    if not isinstance(include_full_manifests, bool):
        raise AuditToolError("include_full_manifests must be a boolean")
    if not isinstance(include_prompts, bool):
        raise AuditToolError("include_prompts must be a boolean")
    filters = {
        "taskIds": requested_tasks,
        "since": format_datetime(since_dt) if since_dt is not None else None,
        "until": format_datetime(until_dt) if until_dt is not None else None,
        "includeFullManifests": include_full_manifests,
        "includePrompts": include_prompts,
    }
    prompt_handling = {
        "included": include_prompts,
        "available": False,
        "note": (
            "Coordinator stores references and digests, not prompt bodies; "
            "no prompt text is stored or exported in phase 1."
        ),
    }

    conn = open_readonly_connection(db_path)
    try:
        check_required_tables(conn, REQUIRED_TABLES)
        try:
            conn.execute("BEGIN")
            raw_rows = _load_audit_rows(conn)
            conn.execute("COMMIT")
        except sqlite3.Error as error:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise AuditToolError(f"cannot read database snapshot: {error}") from error
    finally:
        conn.close()

    all_task_ids = [row["task_id"] for row in raw_rows["tasks"]]
    if requested_tasks is not None:
        missing_tasks = sorted(set(requested_tasks) - set(all_task_ids))
        if missing_tasks:
            raise AuditToolError(
                "task not found: " + ", ".join(missing_tasks)
            )
        selected_task_ids = requested_tasks
        explicit = True
    else:
        selected_task_ids = sorted(all_task_ids)
        explicit = False

    grouped = _group_rows_by_task(raw_rows)
    task_bundles: list[dict[str, Any]] = []
    for task_id in selected_task_ids:
        task_row = next(
            row for row in raw_rows["tasks"] if row["task_id"] == task_id
        )
        bundle = _build_task_bundle(
            task_row,
            grouped[task_id],
            since=since_dt,
            until=until_dt,
            include_full_manifests=include_full_manifests,
            explicit=explicit,
        )
        if bundle is not None:
            task_bundles.append(bundle)

    manifest = {
        "schema": SCHEMA,
        "tool": TOOL,
        "toolVersion": TOOL_VERSION,
        "filters": filters,
        "counts": _bundle_counts(task_bundles),
        "promptHandling": prompt_handling,
    }
    bundle = {
        "manifest": manifest,
        "tasks": task_bundles,
    }
    bundle["bundleDigest"] = compute_bundle_digest(bundle)
    return bundle
