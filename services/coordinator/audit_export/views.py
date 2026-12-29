"""Row projections, audit-table loading and per-task grouping.

Reads already-open read-only SQLite connections and converts coordinator
rows into the deterministic view dicts used by the export bundle. This
module never assembles a bundle or touches push/CLI state.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping as MappingABC
from typing import Any, Mapping, Sequence

from ..approval_annotations import annotation_view_entries
from .common import (
    CONTROL_COMMAND_KINDS,
    AuditToolError,
    _safe_json,
)
from ..scenario_packs import scenario_pack_origin_from_row


# ---------------------------------------------------------------------------
# Row projections


def _task_projection(
    row: Mapping[str, Any],
    *,
    current_run_epoch: str | None,
    current_run_node_id: str | None,
    latest_control_command: dict[str, Any] | None,
    latest_handoff: dict[str, Any] | None = None,
    latest_takeover: dict[str, Any] | None = None,
    issue_origin: dict[str, Any] | None = None,
) -> dict[str, Any]:
    try:
        row_keys = row.keys()
    except AttributeError:
        row_keys = row
    maker_checker = bool(
        row["maker_checker_required"]
        if "maker_checker_required" in row_keys
        else False
    )
    required_approvals = (
        int(row["required_approvals"])
        if "required_approvals" in row_keys
        and isinstance(row["required_approvals"], int)
        and not isinstance(row["required_approvals"], bool)
        else 1
    )
    return {
        "taskId": row["task_id"],
        "projectId": row["project_id"],
        "creator": row["creator"],
        "clientTaskId": row["client_task_id"],
        "goalVersion": row["goal_version"],
        "phase": row["phase"],
        "rev": str(row["rev"]),
        "currentRunId": row["current_run_id"],
        "currentRunEpoch": current_run_epoch,
        "currentRunNodeId": current_run_node_id,
        "latestControlCommand": latest_control_command,
        "latestHandoff": latest_handoff,
        "latestTakeover": latest_takeover,
        "scenarioPack": scenario_pack_origin_from_row(row),
        "issueOrigin": issue_origin,
        "makerCheckerRequired": maker_checker,
        "requiredApprovals": required_approvals,
        "approvalPolicy": {
            "correction": "required",
            "final": "required",
            "makerChecker": maker_checker,
            "requiredApprovals": required_approvals,
        },
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _goal_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "taskId": row["task_id"],
        "version": row["version"],
        "parentVersion": row["parent_version"],
        "instructionRef": row["instruction_ref"],
        "allow": _safe_json(
            row["allow_json"],
            context=f"goal_versions.allow_json ({row['task_id']}:{row['version']})",
        ),
        "deny": _safe_json(
            row["deny_json"],
            context=f"goal_versions.deny_json ({row['task_id']}:{row['version']})",
        ),
        "acceptanceRefs": _safe_json(
            row["acceptance_refs_json"],
            context=f"goal_versions.acceptance_refs_json ({row['task_id']}:{row['version']})",
        ),
        "sourceRefs": _safe_json(
            row["source_refs_json"],
            context=f"goal_versions.source_refs_json ({row['task_id']}:{row['version']})",
        ),
        "digest": row["digest"],
        "createdAt": row["created_at"],
    }


def _run_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "runId": row["run_id"],
        "taskId": row["task_id"],
        "goalVersion": row["goal_version"],
        "planRef": row["plan_ref"],
        "nodeId": row["node_id"],
        "epoch": str(row["epoch"]),
        "nativeRef": row["native_ref"],
        "state": row["state"],
        "baseRef": row["base_ref"],
        "candidateRef": row["candidate_ref"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _handoff_view(row: Mapping[str, Any]) -> dict[str, Any]:
    summary = _safe_json(
        row["summary_json"],
        context=f"run_handoffs.summary_json ({row['handoff_id']})",
    )
    if not isinstance(summary, dict):
        raise AuditToolError(
            f"run_handoffs.summary_json ({row['handoff_id']}) is not an object"
        )
    return summary


def _takeover_audit_view(row: Mapping[str, Any]) -> dict[str, Any]:
    """Takeover metadata only; bundle archive bytes are never exported."""
    return {
        "takeoverId": row["takeover_id"],
        "taskId": row["task_id"],
        "state": row["state"],
        "fromRunId": row["from_run_id"],
        "fromEpoch": str(row["from_epoch"]),
        "fromGoalVersion": row["from_goal_version"],
        "sourceNodeId": row["source_node_id"],
        "targetNodeId": row["target_node_id"],
        "exportCommandId": row["export_command_id"],
        "startCommandId": row["start_command_id"],
        "toRunId": row["to_run_id"],
        "bundleDigest": row["bundle_digest"],
        "bundleSize": row["bundle_size"],
        "error": row["error"],
        "reason": row["reason"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _lease_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "taskId": row["task_id"],
        "runId": row["run_id"],
        "epoch": str(row["epoch"]),
        "holder": row["holder"],
        "expiresAt": row["expires_at"],
        "lastAck": row["last_ack"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _approval_view(
    row: Mapping[str, Any],
    decisions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    required_approvals = 1
    try:
        candidate = row["required_approvals"]
        if (
            isinstance(candidate, int)
            and not isinstance(candidate, bool)
            and 1 <= candidate <= 5
        ):
            required_approvals = candidate
    except (KeyError, IndexError, TypeError):
        required_approvals = 1
    decision_views = [
        {
            "decisionId": item["decisionId"],
            "actor": item["actor"],
            "choice": item["choice"],
            "reason": item.get("reason"),
            "annotations": annotation_view_entries(
                item.get("annotations"),
                item["actor"],
            ),
            "decidedAt": item["decidedAt"],
        }
        for item in sorted(
            decisions or [],
            key=lambda entry: (
                entry.get("decisionSeq", 0),
                entry["decisionId"],
            ),
        )
    ]
    if not decision_views and row["state"] == "DECIDED":
        approval_rev = int(row["approval_rev"] or 1)
        decision_views = [
            {
                "decisionId": (
                    f"{row['approval_id']}:decision:{max(1, approval_rev - 1)}"
                ),
                "actor": row["actor"],
                "choice": row["choice"],
                "reason": None,
                "annotations": [],
                "decidedAt": row["updated_at"],
            }
        ]
    decision_count = len(decision_views)
    decision_reason = (
        decision_views[-1].get("reason") if decision_views else None
    )
    approvals_remaining = (
        max(0, required_approvals - decision_count)
        if row["state"] in {"PENDING", "EXPIRED"}
        else 0
    )
    return {
        "approvalId": row["approval_id"],
        "taskId": row["task_id"],
        "runId": row["run_id"],
        "kind": row["kind"],
        "decisionRef": row["decision_ref"],
        "taskRev": str(row["task_rev"]),
        "approvalRev": str(row["approval_rev"]),
        "state": row["state"],
        "boundDigest": row["bound_digest"],
        "boundFacts": _safe_json(
            row["bound_facts_json"],
            context=f"approvals.bound_facts_json ({row['approval_id']})",
        ),
        "choices": _safe_json(
            row["choices_json"],
            context=f"approvals.choices_json ({row['approval_id']})",
        ),
        "expiresAt": row["expires_at"],
        "actor": row["actor"],
        "decidedBy": row["actor"],
        "choice": row["choice"],
        "requiredApprovals": required_approvals,
        "decisionCount": decision_count,
        "approvalsRemaining": approvals_remaining,
        "decisionReason": decision_reason,
        "decisions": decision_views,
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _issue_origin_view(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "provider": str(row["provider"] or "github"),
        "repo": str(row["repo"]),
        "issueNumber": int(row["issue_number"]),
        "issueUrl": str(row["issue_url"]),
        "title": str(row["issue_title"] or ""),
        "author": str(row["issue_author"] or "unknown"),
    }


def _native_receipt(row: Mapping[str, Any]) -> Any:
    raw = row["native_receipt_json"]
    if raw is None:
        return None
    return _safe_json(
        raw,
        context=f"commands.native_receipt_json ({row['command_id']})",
    )


def _command_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "commandId": row["command_id"],
        "taskId": row["task_id"],
        "runId": row["run_id"],
        "epoch": None if row["epoch"] is None else str(row["epoch"]),
        "kind": row["kind"],
        "expectedPhase": row["expected_phase"],
        "instruction": (
            row["instruction"] if "instruction" in row.keys() else None
        ),
        "takeoverFromRunId": (
            row["takeover_from_run_id"]
            if "takeover_from_run_id" in row.keys()
            else None
        ),
        "takeoverId": (
            row["takeover_id"] if "takeover_id" in row.keys() else None
        ),
        "targetNodeId": row["target_node_id"],
        "capabilityRef": row["capability_ref"],
        "harness": row["harness"],
        "mode": row["mode"],
        "sopRef": row["sop_ref"],
        "payloadDigest": row["payload_digest"],
        "status": row["status"],
        "approvalId": row["approval_id"],
        "claimedBy": row["claimed_by"],
        "claimedAt": row["claimed_at"],
        "consumedAt": row["consumed_at"],
        "consumptionValidUntil": row["consumption_valid_until"],
        "consumptionId": row["consumption_id"],
        "consumptionObservedWorkspaceRev": row[
            "consumption_observed_workspace_rev"
        ],
        "consumptionBoundDigest": row["consumption_bound_digest"],
        "consumptionCapabilityRef": row["consumption_capability_ref"],
        "nativeReceipt": _native_receipt(row),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _task_event_view(
    row: Mapping[str, Any],
    *,
    task_id: str | None,
) -> dict[str, Any]:
    payload = _safe_json(
        row["payload_json"],
        context=f"outbox.payload_json ({row['outbox_id']})",
    )
    return {
        "outboxId": row["outbox_id"],
        "taskId": task_id,
        "aggregateType": row["aggregate_type"],
        "aggregateId": row["aggregate_id"],
        "eventType": row["event_type"],
        "payload": payload,
        "status": row["status"],
        "createdAt": row["created_at"],
        "publishedAt": row["published_at"],
    }


def _run_event_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "eventId": row["event_id"],
        "runId": row["run_id"],
        "taskId": row["task_id"],
        "epoch": str(row["epoch"]),
        "goalVersion": row["goal_version"],
        "streamId": row["stream_id"],
        "seq": str(row["seq"]),
        "kind": row["kind"],
        "effect": row["effect"],
        "callId": row["call_id"],
        "contentDigest": row["content_digest"],
        "payload": _safe_json(
            row["payload_json"],
            context=f"run_events.payload_json ({row['event_id']})",
        ),
        "observedAt": row["observed_at"],
        "receivedAt": row["received_at"],
        "late": bool(row["late"]),
    }


def _evidence_bundle_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "bundleId": row["bundle_id"],
        "runId": row["run_id"],
        "taskId": row["task_id"],
        "workspaceRev": row["workspace_rev"],
        "goalVersion": row["goal_version"],
        "planRef": row["plan_ref"],
        "bundleRef": row["bundle_ref"],
        "artifactRef": row["artifact_ref"],
        "assertionResults": _safe_json(
            row["assertion_results_json"],
            context=f"evidence_bundles.assertion_results_json ({row['bundle_id']})",
        ),
        "unresolvedEffects": _safe_json(
            row["unresolved_effects_json"],
            context=f"evidence_bundles.unresolved_effects_json ({row['bundle_id']})",
        ),
        "missingAssertionIds": _safe_json(
            row["missing_assertions_json"],
            context=f"evidence_bundles.missing_assertions_json ({row['bundle_id']})",
        ),
        "acceptanceEligible": bool(row["acceptance_eligible"]),
        "digest": row["digest"],
        "createdAt": row["created_at"],
    }


def _context_manifest_view(
    row: Mapping[str, Any],
    *,
    include_full_manifests: bool,
) -> dict[str, Any]:
    view: dict[str, Any] = {
        "manifestId": row["manifest_id"],
        "taskId": row["task_id"],
        "runId": row["run_id"],
        "commandId": row["command_id"],
        "goalVersion": row["goal_version"],
        "p0Digest": row["p0_digest"],
        "manifestDigest": row["manifest_digest"],
        "createdAt": row["created_at"],
    }
    if include_full_manifests:
        view["manifest"] = _safe_json(
            row["manifest_json"],
            context=f"context_manifests.manifest_json ({row['manifest_id']})",
        )
    return view


def _latest_control_command(
    command_rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    control_rows = [
        row
        for row in command_rows
        if row["kind"] in CONTROL_COMMAND_KINDS
    ]
    if not control_rows:
        return None
    latest = max(control_rows, key=lambda row: row["_rowid"])
    return {
        "commandId": latest["command_id"],
        "kind": latest["kind"],
        "status": latest["status"],
        "runId": latest["run_id"],
        "epoch": None if latest["epoch"] is None else str(latest["epoch"]),
        "expectedPhase": latest["expected_phase"],
        "instruction": (
            latest["instruction"]
            if "instruction" in latest.keys()
            else None
        ),
        "targetNodeId": latest["target_node_id"],
        "claimedBy": latest["claimed_by"],
        "nativeReceipt": _native_receipt(latest),
        "createdAt": latest["created_at"],
        "updatedAt": latest["updated_at"],
    }


def _resolve_outbox_task_id(
    row: Mapping[str, Any],
    payload: Any,
) -> str | None:
    if isinstance(row["task_id"], str) and row["task_id"].strip():
        return row["task_id"]
    if isinstance(payload, MappingABC):
        task_id = payload.get("taskId")
        if isinstance(task_id, str) and task_id.strip():
            return task_id
    return None


# ---------------------------------------------------------------------------
# Export loading / filtering / bundle assembly


def _load_audit_approval_decisions(
    conn: sqlite3.Connection,
) -> list[sqlite3.Row]:
    """Old-DB safe: 019 approval_decisions lacks annotations_json."""
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' "
        "AND name = 'approval_decisions'"
    ).fetchone() is None:
        return []
    columns = {
        row[1]
        for row in conn.execute("PRAGMA table_info(approval_decisions)").fetchall()
    }
    annotations_expr = (
        "annotations_json"
        if "annotations_json" in columns
        else "NULL AS annotations_json"
    )
    return conn.execute(
        "SELECT approval_id, decision_id, decision_seq, actor, choice, "
        f"reason, {annotations_expr}, created_at FROM approval_decisions "
        "ORDER BY approval_id, decision_seq"
    ).fetchall()


def _load_audit_rows(conn: sqlite3.Connection) -> dict[str, Any]:
    try:
        return {
            "tasks": conn.execute(
                "SELECT * FROM tasks ORDER BY task_id"
            ).fetchall(),
            "goals": conn.execute(
                "SELECT * FROM goal_versions ORDER BY task_id, version"
            ).fetchall(),
            "runs": conn.execute(
                "SELECT * FROM runs ORDER BY task_id, epoch, run_id"
            ).fetchall(),
            "handoffs": conn.execute(
                "SELECT rowid AS _rowid, * FROM run_handoffs "
                "ORDER BY task_id, created_at, handoff_id"
            ).fetchall(),
            "takeover_requests": conn.execute(
                "SELECT * FROM takeover_requests "
                "ORDER BY task_id, created_at, takeover_id"
            ).fetchall(),
            "leases": conn.execute(
                "SELECT * FROM leases ORDER BY task_id"
            ).fetchall(),
            "approvals": conn.execute(
                "SELECT * FROM approvals "
                "ORDER BY task_id, created_at, approval_id"
            ).fetchall(),
            "approval_decisions": _load_audit_approval_decisions(conn),
            "issue_tasks": (
                conn.execute(
                    "SELECT task_id, provider, repo, issue_number, issue_url, "
                    "issue_title, issue_author FROM issue_tasks "
                    "ORDER BY task_id"
                ).fetchall()
                if conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                    "AND name = 'issue_tasks'"
                ).fetchone()
                is not None
                else []
            ),
            "commands": conn.execute(
                "SELECT rowid AS _rowid, * FROM commands "
                "ORDER BY task_id, created_at, command_id"
            ).fetchall(),
            "outbox": conn.execute(
                "SELECT * FROM outbox ORDER BY outbox_id"
            ).fetchall(),
            "run_events": conn.execute(
                "SELECT * FROM run_events "
                "ORDER BY task_id, observed_at, run_id, epoch, stream_id, seq, event_id"
            ).fetchall(),
            "evidence_bundles": conn.execute(
                "SELECT * FROM evidence_bundles "
                "ORDER BY task_id, created_at, bundle_id"
            ).fetchall(),
            "context_manifests": conn.execute(
                "SELECT rowid AS _rowid, * FROM context_manifests "
                "ORDER BY rowid"
            ).fetchall(),
        }
    except sqlite3.Error as error:
        raise AuditToolError(f"cannot read audit tables: {error}") from error


def _group_rows_by_task(
    rows: Mapping[str, Any],
) -> dict[str, dict[str, list[Any]]]:
    grouped: dict[str, dict[str, list[Any]]] = {}
    for task_row in rows["tasks"]:
        grouped[task_row["task_id"]] = {
            "goals": [],
            "runs": [],
            "handoffs": [],
            "takeovers": [],
            "leases": [],
            "approvals": [],
            "approval_decisions": [],
            "issue_tasks": [],
            "commands": [],
            "outbox": [],
            "run_events": [],
            "evidence_bundles": [],
            "context_manifests": [],
        }

    def bucket(key: str, task_id: Any) -> dict[str, list[Any]] | None:
        if not isinstance(task_id, str) or not task_id:
            return None
        return grouped.get(task_id)

    for row in rows["goals"]:
        target = bucket("goals", row["task_id"])
        if target is not None:
            target["goals"].append(row)
    for row in rows["runs"]:
        target = bucket("runs", row["task_id"])
        if target is not None:
            target["runs"].append(row)
    for row in rows["handoffs"]:
        target = bucket("handoffs", row["task_id"])
        if target is not None:
            target["handoffs"].append(row)
    for row in rows["takeover_requests"]:
        target = bucket("takeovers", row["task_id"])
        if target is not None:
            target["takeovers"].append(row)
    for row in rows["leases"]:
        target = bucket("leases", row["task_id"])
        if target is not None:
            target["leases"].append(row)
    for row in rows["approvals"]:
        target = bucket("approvals", row["task_id"])
        if target is not None:
            target["approvals"].append(row)
    approval_task_ids = {
        row["approval_id"]: row["task_id"] for row in rows["approvals"]
    }
    for row in rows.get("approval_decisions", []):
        target = bucket(
            "approval_decisions",
            approval_task_ids.get(row["approval_id"]),
        )
        if target is not None:
            target["approval_decisions"].append(row)
    for row in rows.get("issue_tasks", []):
        target = bucket("issue_tasks", row["task_id"])
        if target is not None:
            target["issue_tasks"].append(row)
    for row in rows["commands"]:
        target = bucket("commands", row["task_id"])
        if target is not None:
            target["commands"].append(row)
    for row in rows["run_events"]:
        target = bucket("run_events", row["task_id"])
        if target is not None:
            target["run_events"].append(row)
    for row in rows["evidence_bundles"]:
        target = bucket("evidence_bundles", row["task_id"])
        if target is not None:
            target["evidence_bundles"].append(row)
    for row in rows["context_manifests"]:
        target = bucket("context_manifests", row["task_id"])
        if target is not None:
            target["context_manifests"].append(row)
    for row in rows["outbox"]:
        payload = _safe_json(
            row["payload_json"],
            context=f"outbox.payload_json ({row['outbox_id']})",
        )
        task_id = _resolve_outbox_task_id(row, payload)
        target = bucket("outbox", task_id)
        if target is not None:
            target["outbox"].append((row, task_id))
    return grouped
