"""SOP catalog and consistent retrieval of plan and run facts."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from ..service.types import Conflict, Connection, Reader, ValidationError
from ..sops import (
    SOP_ID_PATTERN,
    SOP_REF_LOOPBACK,
    SOP_SCHEMA_VERSION,
    SOP_STAGE2_PROFILE,
    SOP_VERSION_PATTERN,
    SopRegistry,
    _sop_definition_from_db_row,
    compute_plan_digest,
    definition_response as sop_definition_response,
    workflow_digest,
)
from .approvals import _load_approval_decisions
from .lookups import (
    TransactionReader,
    _load_plan_row,
    _select_projection_run,
    _table_exists,
)
from .sop_projection import project_task_sop


def _latest_start_sop_ref(
    conn: Connection,
    task_id: str,
    run: Any | None,
) -> str | None:
    if run is not None:
        row = conn.execute(
            """
            SELECT sop_ref FROM commands
            WHERE task_id = ? AND run_id = ? AND kind = 'START_RUN'
            ORDER BY rowid DESC LIMIT 1
            """,
            (task_id, run["run_id"]),
        ).fetchone()
        if row is not None and row["sop_ref"]:
            return str(row["sop_ref"])
    row = conn.execute(
        """
        SELECT sop_ref FROM commands
        WHERE task_id = ? AND kind = 'START_RUN'
        ORDER BY rowid DESC LIMIT 1
        """,
        (task_id,),
    ).fetchone()
    if row is not None and row["sop_ref"]:
        return str(row["sop_ref"])
    return None


def list_sops(reader: Reader) -> dict[str, Any]:
    if not reader.query_all(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' "
        "AND name = 'sop_versions'"
    ):
        return {"schemaVersion": SOP_SCHEMA_VERSION, "sops": []}
    rows = reader.query_all(
        """
        SELECT sop_id, version, sop_ref, name, description,
               workflow_json, workflow_digest
        FROM sop_versions
        ORDER BY sop_id ASC, version ASC
        """
    )
    items: list[dict[str, Any]] = []
    for row in rows:
        try:
            workflow = json.loads(row["workflow_json"])
            stage_count = len(workflow.get("steps", []))
        except (TypeError, json.JSONDecodeError):
            continue
        items.append(
            {
                "id": row["sop_id"],
                "version": row["version"],
                "sopRef": row["sop_ref"],
                "name": row["name"],
                "description": row["description"],
                "stageCount": stage_count,
                "workflowDigest": row["workflow_digest"],
            }
        )
    return {"schemaVersion": SOP_SCHEMA_VERSION, "sops": items}


def get_sop_definition(
    reader: Reader,
    *,
    sop_id: str,
    version: str,
) -> dict[str, Any] | None:
    if not isinstance(sop_id, str) or not SOP_ID_PATTERN.match(sop_id):
        raise ValidationError("sopId is invalid")
    if not isinstance(version, str) or not SOP_VERSION_PATTERN.match(version):
        raise ValidationError("version is invalid")
    if not reader.query_all(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' "
        "AND name = 'sop_versions'"
    ):
        return None
    row = reader.query_one(
        "SELECT * FROM sop_versions WHERE sop_id = ? AND version = ?",
        (sop_id, version),
    )
    if row is None:
        return None
    try:
        workflow = json.loads(row["workflow_json"])
    except (TypeError, json.JSONDecodeError):
        raise Conflict(
            "SOP_CONFLICT",
            "stored SOP workflow is corrupted",
        )
    definition = _sop_definition_from_db_row(row, workflow)
    if definition["workflowDigest"] != row["workflow_digest"]:
        raise Conflict(
            "SOP_CONFLICT",
            "stored SOP workflow digest does not match its workflow",
        )
    return sop_definition_response(definition)


def get_task_sop(
    conn: Connection,
    *,
    task_id: str,
    run_id: str | None,
    sop_registry: SopRegistry,
    now: datetime,
    now_iso: str,
    task_row: Any,
) -> dict[str, Any]:
    run = _select_projection_run(conn, task_row, run_id)
    task_rev = str(task_row["rev"])
    goal_version = str(
        run["goal_version"]
        if run is not None
        else task_row["goal_version"]
    )
    historical = bool(
        run is not None
        and run["run_id"] != task_row["current_run_id"]
    )
    current_eval = run is None or not historical
    facts_cursor = (
        f"task:{task_id}:rev:{task_rev}:goal:{goal_version}:"
        f"run:{run['run_id'] if run is not None else '-'}"
    )
    run_summary = (
        {
            "runId": run["run_id"],
            "epoch": str(run["epoch"]),
            "state": run["state"],
            "planRef": run["plan_ref"],
            "historical": historical,
        }
        if run is not None
        else None
    )
    plan_row = _load_plan_row(conn, task_id, goal_version)
    if plan_row is None:
        sop_ref = _latest_start_sop_ref(conn, task_id, run)
        if sop_ref and not sop_registry.has_ref(sop_ref):
            state = "UNSUPPORTED_SOP_REF"
            degraded = {
                "code": "UNSUPPORTED_SOP_REF",
                "message": (
                    "sopRef is not a seeded SOP version; SOP progress "
                    "is unavailable"
                ),
            }
        else:
            state = "LEGACY_UNAVAILABLE"
            degraded = {
                "code": "LEGACY_UNAVAILABLE",
                "message": (
                    "no pinned SOP plan exists for this task/goal; "
                    "SOP progress is unavailable for legacy tasks"
                ),
            }
        return {
            "schemaVersion": "1",
            "taskId": task_id,
            "taskRev": task_rev,
            "evaluatedAt": now_iso,
            "factsCursor": facts_cursor,
            "profile": SOP_STAGE2_PROFILE,
            "sopState": state,
            "degraded": degraded,
            "sop": None,
            "plan": None,
            "run": run_summary,
            "currentStage": None,
            "stages": [],
            "gates": [],
            "allowedActions": [],
            "evidenceRefs": [],
            "blockedReason": None,
        }

    # Load the immutable SOP definition from DB (plan-owned version).
    conflict_reasons: list[str] = []
    sop_row = (
        conn.execute(
            """
            SELECT * FROM sop_versions
            WHERE sop_id = ? AND version = ?
            """,
            (plan_row["sop_id"], plan_row["sop_version"]),
        ).fetchone()
        if _table_exists(conn, "sop_versions")
        else None
    )
    workflow: dict[str, Any] | None = None
    definition: dict[str, Any] | None = None
    if sop_row is None:
        conflict_reasons.append("plan references an unknown SOP version")
    else:
        try:
            workflow = json.loads(sop_row["workflow_json"])
            if not isinstance(workflow, dict):
                raise ValueError("workflow is not an object")
        except (TypeError, ValueError, json.JSONDecodeError):
            workflow = None
            conflict_reasons.append("stored SOP workflow is corrupted")
        if workflow is not None:
            try:
                definition = _sop_definition_from_db_row(
                    sop_row,
                    workflow,
                )
            except Exception:  # noqa: BLE001 - corrupt/malformed definition
                definition = None
                conflict_reasons.append("stored SOP definition is invalid")
        if definition is not None:
            expected_workflow_digest = workflow_digest(workflow)
            if sop_row["workflow_digest"] != expected_workflow_digest:
                conflict_reasons.append(
                    "SOP workflow digest does not match its workflow"
                )
            if plan_row["workflow_digest"] != sop_row["workflow_digest"]:
                conflict_reasons.append(
                    "plan workflow digest does not match the SOP"
                )
            if plan_row["sop_ref"] != sop_row["sop_ref"]:
                conflict_reasons.append(
                    "plan sopRef does not match the SOP"
                )
    try:
        expected_plan_digest = compute_plan_digest(
            {
                "task_id": plan_row["task_id"],
                "goal_version": plan_row["goal_version"],
                "sop_id": plan_row["sop_id"],
                "sop_version": plan_row["sop_version"],
                "sop_ref": plan_row["sop_ref"],
                "plan_version": plan_row["plan_version"],
                "plan_ref": plan_row["plan_ref"],
                "workflow_digest": plan_row["workflow_digest"],
                "goal_digest": plan_row["goal_digest"],
                "step_graph_json": plan_row["step_graph_json"],
                "budget_json": plan_row["budget_json"],
            }
        )
    except (TypeError, ValueError, json.JSONDecodeError):
        expected_plan_digest = None
        conflict_reasons.append("stored plan digest inputs are invalid")
    if (
        expected_plan_digest is not None
        and plan_row["plan_digest"] != expected_plan_digest
    ):
        conflict_reasons.append(
            "plan digest does not match its pinned fields"
        )
    if goal_version != str(plan_row["goal_version"]):
        conflict_reasons.append("plan goalVersion does not match the run/goal")
    if plan_row["plan_ref"] != SOP_REF_LOOPBACK:
        conflict_reasons.append("plan planRef is not the supported S1 alias")
    planned_plan_ref = str(plan_row["plan_ref"])
    if run is not None:
        if run["plan_ref"] != planned_plan_ref:
            conflict_reasons.append(
                "run planRef does not match the pinned plan"
            )

    # Gather authoritative facts for the selected run/goal only.
    approvals = (
        conn.execute(
            """
            SELECT rowid AS _rowid, * FROM approvals
            WHERE task_id = ? AND run_id = ?
            ORDER BY created_at ASC, _rowid ASC
            """,
            (task_id, run["run_id"]),
        ).fetchall()
        if run is not None
        else []
    )
    decision_map = _load_approval_decisions(
        TransactionReader(conn),
        [row["approval_id"] for row in approvals],
    )
    commands = (
        conn.execute(
            """
            SELECT rowid AS _rowid, * FROM commands
            WHERE task_id = ? AND run_id = ?
            ORDER BY rowid ASC
            """,
            (task_id, run["run_id"]),
        ).fetchall()
        if run is not None
        else []
    )
    lease_row = conn.execute(
        "SELECT * FROM leases WHERE task_id = ?",
        (task_id,),
    ).fetchone()
    bundles = (
        conn.execute(
            """
            SELECT rowid AS _rowid, * FROM evidence_bundles
            WHERE task_id = ? AND run_id = ? AND goal_version = ?
            ORDER BY created_at ASC, _rowid ASC
            """,
            (
                task_id,
                run["run_id"],
                run["goal_version"],
            ),
        ).fetchall()
        if run is not None and _table_exists(conn, "evidence_bundles")
        else []
    )
    manifests = (
        conn.execute(
            """
            SELECT * FROM context_manifests
            WHERE task_id = ? AND run_id = ?
            ORDER BY rowid ASC
            """,
            (task_id, run["run_id"]),
        ).fetchall()
        if run is not None and _table_exists(conn, "context_manifests")
        else []
    )
    # PlanRef consistency of current-run facts (defensive; writes
    # reject mismatches, but tampered/legacy rows become CONFLICT).
    for bundle in bundles:
        if bundle["plan_ref"] != planned_plan_ref:
            conflict_reasons.append(
                "evidence bundle planRef does not match the plan"
            )
            break
    for manifest_row in manifests:
        try:
            manifest = json.loads(manifest_row["manifest_json"])
        except (TypeError, json.JSONDecodeError):
            conflict_reasons.append("stored context manifest is corrupted")
            break
        if (
            isinstance(manifest, dict)
            and manifest.get("planRef") != planned_plan_ref
        ):
            conflict_reasons.append(
                "context manifest planRef does not match the plan"
            )
            break
    for approval in approvals:
        try:
            bound = json.loads(approval["bound_facts_json"])
        except (TypeError, json.JSONDecodeError):
            conflict_reasons.append("stored approval boundFacts are corrupted")
            break
        if (
            isinstance(bound, dict)
            and "planRef" in bound
            and bound.get("planRef") != planned_plan_ref
        ):
            conflict_reasons.append(
                "approval boundFacts.planRef does not match the plan"
            )
            break

    projection = project_task_sop(
        task_id=task_id,
        task_rev=task_rev,
        task_row=task_row,
        goal_version=goal_version,
        plan_row=plan_row,
        sop_row=sop_row,
        definition=definition,
        workflow=workflow,
        run=run,
        run_summary=run_summary,
        lease_row=lease_row,
        approvals=approvals,
        decision_map=decision_map,
        commands=commands,
        bundles=bundles,
        conflict_reasons=conflict_reasons,
        current_eval=current_eval,
        facts_cursor=facts_cursor,
        now=now,
        now_iso=now_iso,
    )
    if run is not None and _table_exists(conn, "verification_attempts"):
        attempt = conn.execute(
            """SELECT attempt_id, state, outcome, report_json FROM verification_attempts
               WHERE run_id=? ORDER BY attempt_no DESC LIMIT 1""", (run["run_id"],)
        ).fetchone()
        if attempt:
            report = json.loads(attempt["report_json"] or "{}")
            projection["reportRef"] = attempt["attempt_id"] if report else None
            for stage in projection.get("stages", []):
                if stage["stageId"] in {"S60", "S70"}:
                    stage["acceptance"] = {
                        "attemptId": attempt["attempt_id"], "state": attempt["state"],
                        "outcome": attempt["outcome"], "eligible": report.get("eligible", False),
                        "blockers": report.get("blockers", []),
                    }
    return projection
