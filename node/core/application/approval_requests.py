"""Create and refresh a correction approval for the current lease."""

from __future__ import annotations

from typing import Any, TYPE_CHECKING

from .approval_previews import (
    load_cached_preview,
    save_approval_snapshot,
    save_cached_preview,
)
from .command_policy import _iso

if TYPE_CHECKING:
    from .runtime import NodeRuntime


def request_approval(
    runtime: NodeRuntime,
    *,
    expected_task_rev: int,
    goal_version: str,
    plan_ref: str,
    decision_ref: str,
    original_action_digest: str,
    replacement_plan_digest: str,
    expires_at: str,
    idempotency_key: str,
    choices: list[str] | None = None,
    kind: str = "CORRECTION",
) -> dict[str, Any]:
    if kind != "CORRECTION":
        raise ValueError("phase-1 runtime only opens CORRECTION approvals")
    if runtime.workspace_manager is None:
        raise RuntimeError("workspace manager is not configured")
    lease = runtime.store.get_current_lease()
    if not lease:
        raise RuntimeError("no active lease")
    run_id = lease["runId"]
    workspace = runtime.store.get_workspace(run_id)
    if workspace is None:
        raise RuntimeError("workspace is not prepared for the active run")
    now_text = _iso(runtime.clock())
    preview_result = load_cached_preview(runtime, "a1", idempotency_key)
    if preview_result is None:
        preview_result = runtime._build_approval_preview(
            task_id=str(lease["taskId"]),
            run_id=run_id,
            workspace=workspace,
            now_text=now_text,
        )
        if preview_result is not None:
            save_cached_preview(
                runtime,
                "a1",
                idempotency_key,
                preview_result,
            )
    if preview_result is not None:
        workspace_rev = preview_result.workspace_rev
    else:
        workspace_rev = runtime.workspace_manager.observe_revision(workspace)
    choices = choices or [
        "CORRECT",
        "REPLAN",
        "REQUEST_REVISION",
        "CANCEL",
    ]
    bound_facts = {
        "taskId": lease["taskId"],
        "runId": run_id,
        "nodeId": runtime.node_id,
        "epoch": str(lease["epoch"]),
        "goalVersion": goal_version,
        "planRef": plan_ref,
        "workspaceRev": workspace_rev,
        "decisionRef": decision_ref,
        "originalActionDigest": original_action_digest,
        "replacementPlanDigest": replacement_plan_digest,
        "capabilityRef": runtime.capability_ref,
        "allowedChoiceSet": choices,
        "expiresAt": expires_at,
    }
    if preview_result is not None:
        bound_facts["preview"] = preview_result.preview
    response = runtime.coordinator.open_approval(
        run_id=run_id,
        kind=kind,
        decision_ref=decision_ref,
        expected_task_rev=expected_task_rev,
        bound_facts=bound_facts,
        choices=choices,
        expires_at=expires_at,
        idempotency_key=idempotency_key,
    )
    binding = {
        "approvalId": response["approvalId"],
        "taskId": response["taskId"],
        "runId": response["runId"],
        "boundDigest": response["boundDigest"],
        "workspaceRev": response["boundFacts"]["workspaceRev"],
        "choices": response["choices"],
        "expiresAt": response["expiresAt"],
        "state": response["state"],
        "decisionReason": (
            response.get("decisionReason")
            if isinstance(response.get("decisionReason"), str)
            else None
        ),
    }
    runtime.store.save_approval_binding(binding, now=_iso(runtime.clock()))
    save_approval_snapshot(
        runtime,
        approval_id=str(response["approvalId"]),
        run_id=run_id,
        task_id=str(lease["taskId"]),
        workspace_rev=str(binding["workspaceRev"]),
        preview_result=preview_result,
        workspace=workspace,
    )
    return response


def refresh_approval_binding(runtime: NodeRuntime, approval_id: str) -> dict[str, Any]:
    response = runtime.coordinator.get_approval(approval_id)
    binding = {
        "approvalId": response["approvalId"],
        "taskId": response["taskId"],
        "runId": response["runId"],
        "boundDigest": response["boundDigest"],
        "workspaceRev": response["boundFacts"]["workspaceRev"],
        "choices": response["choices"],
        "expiresAt": response["expiresAt"],
        "state": response["state"],
        "decisionReason": (
            response.get("decisionReason")
            if isinstance(response.get("decisionReason"), str)
            else None
        ),
    }
    runtime.store.save_approval_binding(binding, now=_iso(runtime.clock()))
    return response
