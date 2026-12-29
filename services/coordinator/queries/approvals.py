"""Approval state, bounded decisions and legacy approval views."""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from node.core.domain.model import TaskPhase

from ..approval_annotations import annotation_view_entries, stored_annotations
from ..approval_policy import _approval_required_approvals
from ..approval_reason import normalize_approval_reason
from ..service.types import Clock, NotFound, Reader
from ..service.values import _parse_time


def _load_approval_decisions(
    store: Reader,
    approval_ids: Iterable[str],
) -> dict[str, list[dict[str, Any]]]:
    """Load decision records for approvals, old-DB safe (no table -> empty)."""
    ids = [approval_id for approval_id in approval_ids]
    if not ids:
        return {}
    if not store.query_all(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' "
        "AND name = 'approval_decisions'"
    ):
        return {}
    decision_columns = {
        row["name"]
        for row in store.query_all("PRAGMA table_info(approval_decisions)")
    }
    annotations_expr = (
        "annotations_json"
        if "annotations_json" in decision_columns
        else "NULL AS annotations_json"
    )
    placeholders = ", ".join("?" for _ in ids)
    rows = store.query_all(
        f"""
        SELECT decision_id, approval_id, decision_seq, actor, choice, reason,
               {annotations_expr}, created_at
        FROM approval_decisions
        WHERE approval_id IN ({placeholders})
        ORDER BY approval_id, decision_seq
        """,
        tuple(ids),
    )
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row["approval_id"], []).append(
            {
                "decisionId": row["decision_id"],
                "decisionSeq": int(row["decision_seq"]),
                "actor": row["actor"],
                "choice": row["choice"],
                "reason": normalize_approval_reason(
                    row["reason"],
                    strict=False,
                ),
                "annotations": stored_annotations(
                    row["annotations_json"]
                ),
                "decidedAt": row["created_at"],
            }
        )
    return grouped


def _approval_decision_views(
    approval_row: Any,
    decision_rows: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Return decision views with normalized reasons, synthesizing legacy DECIDED."""
    rows = list(decision_rows or [])
    if rows:
        ordered = sorted(
            rows,
            key=lambda item: (item.get("decisionSeq", 0), item["decisionId"]),
        )
        return [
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
            for item in ordered
        ]
    if approval_row["state"] == "DECIDED":
        approval_rev = int(approval_row["approval_rev"] or 1)
        seq = max(1, approval_rev - 1)
        return [
            {
                "decisionId": (
                    f"{approval_row['approval_id']}:decision:{seq}"
                ),
                "actor": approval_row["actor"],
                "choice": approval_row["choice"],
                "reason": None,
                "annotations": [],
                "decidedAt": approval_row["updated_at"],
            }
        ]
    return []


def _approval_invalid_reason(
    row: Any,
    effective_state: str | None,
) -> str | None:
    """Map an invalidated approval row to its fail-closed reason code."""
    if row is None:
        return None
    state = row["state"]
    if effective_state == "EXPIRED" or state == "EXPIRED":
        return "APPROVAL_EXPIRED"
    if state == "REVOKED":
        return "APPROVAL_REVOKED"
    if state == "SUPERSEDED":
        return "APPROVAL_SUPERSEDED"
    return None


def _approval_invalid_message(code: str | None) -> str:
    return {
        "APPROVAL_EXPIRED": "approval expired before a decision",
        "APPROVAL_REVOKED": "approval was revoked before a decision",
        "APPROVAL_SUPERSEDED": "approval was superseded before a decision",
    }.get(code or "", "approval is not actionable")


def _approval_view(
    approval_row: Any,
    task_row: Any,
    now: datetime,
    *,
    decisions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    expires = _parse_time(approval_row["expires_at"])
    remaining = max(0, int((expires - now).total_seconds()))
    state = approval_row["state"]
    if state == "PENDING" and remaining <= 0:
        state = "EXPIRED"
    expected_phase = (
        TaskPhase.WAITING_DECISION.value
        if approval_row["kind"] == "CORRECTION"
        else TaskPhase.AWAITING_ACCEPTANCE.value
    )
    executable = (
        state == "PENDING"
        and remaining > 0
        and task_row["phase"] == expected_phase
        and task_row["rev"] == approval_row["task_rev"]
    )
    required_approvals = _approval_required_approvals(approval_row)
    decision_views = _approval_decision_views(approval_row, decisions)
    decision_count = len(decision_views)
    decision_reason = (
        decision_views[-1].get("reason") if decision_views else None
    )
    approvals_remaining = (
        max(0, required_approvals - decision_count)
        if state in {"PENDING", "EXPIRED"}
        else 0
    )
    return {
        "approvalId": approval_row["approval_id"],
        "taskId": approval_row["task_id"],
        "runId": approval_row["run_id"],
        "kind": approval_row["kind"],
        "state": state,
        "approvalRev": str(approval_row["approval_rev"]),
        "taskRev": str(task_row["rev"]),
        "boundDigest": approval_row["bound_digest"],
        "expiresAt": approval_row["expires_at"],
        "choices": json.loads(approval_row["choices_json"]),
        "boundFacts": json.loads(approval_row["bound_facts_json"]),
        "decisionRef": approval_row["decision_ref"],
        "actor": approval_row["actor"],
        "decidedBy": approval_row["actor"],
        "choice": approval_row["choice"],
        "requiredApprovals": required_approvals,
        "decisionCount": decision_count,
        "approvalsRemaining": approvals_remaining,
        "decisionReason": decision_reason,
        "decisions": decision_views,
        "remainingSeconds": remaining,
        "executable": executable,
    }


def get_approval(reader: Reader, *, approval_id: str, clock: Clock) -> dict[str, Any]:
    approval_row = reader.query_one(
        "SELECT * FROM approvals WHERE approval_id = ?",
        (approval_id,),
    )
    if approval_row is None:
        raise NotFound("approval not found")
    task_row = reader.query_one(
        "SELECT * FROM tasks WHERE task_id = ?",
        (approval_row["task_id"],),
    )
    if task_row is None:
        raise NotFound("task not found")
    decision_rows = _load_approval_decisions(
        reader,
        [approval_id],
    ).get(approval_id, [])
    return _approval_view(
        approval_row,
        task_row,
        clock.now(),
        decisions=decision_rows,
    )
