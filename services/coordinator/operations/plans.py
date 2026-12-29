"""Pin an immutable SOP plan to a goal on the task transaction."""

from __future__ import annotations

from typing import Any

from ..queries.lookups import _table_exists
from ..service.types import Connection, IdGenerator
from ..sops import (
    SOP_REF_LOOPBACK,
    SopRegistry,
    compute_plan_digest,
    canonical_json as sop_canonical_json,
)


def _create_plan_for_goal(
    conn: Connection,
    *,
    ids: IdGenerator,
    sop_registry: SopRegistry,
    task_id: str,
    goal_version: str,
    goal_digest: str,
    sop_ref: Any,
    created_by: str,
    now_text: str,
) -> Any | None:
    """Create the immutable S1 plan for a goal when sopRef resolves.

    Unknown/empty sopRef is not an error: no plan is created and Stage 2
    degrades to UNSUPPORTED_SOP_REF/LEGACY_UNAVAILABLE.
    """
    if not _table_exists(conn, "plans"):
        return None
    if not isinstance(sop_ref, str) or not sop_ref:
        return None
    definition = sop_registry.get_by_ref(sop_ref)
    if definition is None:
        return None
    existing = conn.execute(
        """
        SELECT * FROM plans
        WHERE task_id = ? AND goal_version = ?
        """,
        (task_id, str(goal_version)),
    ).fetchone()
    if existing is not None:
        return existing
    workflow = definition["workflow"]
    step_graph = {
        "start": workflow["start"],
        "steps": workflow["steps"],
        "edges": workflow["edges"],
        "checkers": workflow.get("checkers", []),
        "maxAutoCorrections": workflow.get("maxAutoCorrections"),
    }
    budget = {
        "maxAutoCorrections": workflow.get("maxAutoCorrections"),
        "maxAttempts": {
            step["id"]: step.get("maxAttempts", 1)
            for step in workflow["steps"]
            if step.get("maxAttempts") is not None
        },
    }
    step_graph_json = sop_canonical_json(step_graph)
    budget_json = sop_canonical_json(budget)
    plan_id = ids.new_id("plan")
    plan_fields = {
        "task_id": task_id,
        "goal_version": str(goal_version),
        "sop_id": definition["id"],
        "sop_version": definition["version"],
        "sop_ref": definition["sopRef"],
        "plan_version": 1,
        "plan_ref": SOP_REF_LOOPBACK,
        "workflow_digest": definition["workflowDigest"],
        "goal_digest": goal_digest,
        "step_graph_json": step_graph_json,
        "budget_json": budget_json,
    }
    plan_digest = compute_plan_digest(plan_fields)
    conn.execute(
        """
        INSERT INTO plans(
            plan_id, task_id, goal_version, sop_id, sop_version,
            sop_ref, plan_version, plan_ref, workflow_digest,
            goal_digest, step_graph_json, budget_json, plan_digest,
            created_at, created_by
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            plan_id,
            plan_fields["task_id"],
            plan_fields["goal_version"],
            plan_fields["sop_id"],
            plan_fields["sop_version"],
            plan_fields["sop_ref"],
            plan_fields["plan_version"],
            plan_fields["plan_ref"],
            plan_fields["workflow_digest"],
            plan_fields["goal_digest"],
            step_graph_json,
            budget_json,
            plan_digest,
            now_text,
            created_by,
        ),
    )
    return conn.execute(
        "SELECT * FROM plans WHERE plan_id = ?",
        (plan_id,),
    ).fetchone()
