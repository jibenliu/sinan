"""Check approval bindings and consume commands before executing them."""

from __future__ import annotations

from typing import Any, Mapping, TYPE_CHECKING

from .approval_previews import approval_workspace_mismatch
from .command_policy import APPROVAL_CANCEL_IDLE_APPLIED_REASON, _approval_consumed_key
from .control_commands import submit_control_receipt
from .managed_turn import run_managed_turn

if TYPE_CHECKING:
    from .runtime import NodeRuntime


def resolve_final_return_approval(
    runtime: NodeRuntime,
    lease: Mapping[str, Any],
    now_text: str,
) -> Mapping[str, Any] | None:
    """Find the decided FINAL RETURN approval for the active run.

    E2 creates FINAL approvals atomically on the coordinator, so the node
    has no local A1-style binding for them. When a RETURN_FOR_REVISION
    command arrives, resolve that approval from the task view before A4
    consumption so the binding (and its untrusted decisionReason
    guidance) is available. This only reads existing state; approval
    authority and consumption/guard rules are unchanged.
    """
    task_id = lease.get("taskId")
    run_id = lease.get("runId")
    if not isinstance(task_id, str) or not task_id:
        return None
    if not isinstance(run_id, str) or not run_id:
        return None
    try:
        task = runtime.coordinator.get_task(task_id)
    except Exception as error:
        runtime._record(
            "ApprovalReadFailed",
            {
                "commandId": None,
                "taskId": task_id,
                "error": f"task read failed: {error}",
            },
            now_text,
        )
        return None
    if not isinstance(task, Mapping):
        return None
    candidates: list[Mapping[str, Any]] = []
    for approval in task.get("approvals") or []:
        if not isinstance(approval, Mapping):
            continue
        if (
            approval.get("kind") == "FINAL"
            and approval.get("runId") == run_id
            and approval.get("state") == "DECIDED"
            and approval.get("choice") == "RETURN"
        ):
            candidates.append(approval)
    if not candidates:
        return None
    # Latest decision/approval revision wins; task approvals are a small
    # bounded list and normally contain at most one FINAL RETURN for a run.
    return max(
        candidates,
        key=lambda item: (
            int(item.get("approvalRev") or 0),
            str(item.get("approvalId") or ""),
        ),
    )


def handle_approval_command(
    runtime: NodeRuntime,
    command: dict[str, Any],
    now_text: str,
) -> dict[str, Any] | None:
    if runtime.workspace_manager is None:
        return None
    if (
        runtime.harness is None
        and command.get("kind") != "CANCEL_RUN"
    ):
        return None
    lease = runtime.store.get_current_lease()
    if not lease or lease.get("runId") != command["payload"].get("runId"):
        return None
    run_id = lease["runId"]
    binding = runtime.store.get_approval_binding(run_id)
    if command["kind"] == "RETURN_FOR_REVISION":
        # FINAL approvals are opened atomically by E2, not through the
        # node's A1 open path. Resolve the decided FINAL RETURN approval
        # for this run and use it when the local binding is absent, still
        # points at a consumed A1 CORRECTION approval, or is otherwise not
        # the FINAL RETURN approval. Without this, A1 CORRECT -> E2 FINAL
        # -> RETURN would try to consume with the old A1 boundDigest and
        # fail with CommandConsumeFailed.
        resolved = resolve_final_return_approval(runtime, lease, now_text)
        if resolved is not None:
            resolved_id = str(resolved.get("approvalId") or "")
            current_id = (
                binding.get("approvalId")
                if isinstance(binding, Mapping)
                else None
            )
            current_consumed = bool(
                current_id
                and runtime.store.get_meta(
                    _approval_consumed_key(str(current_id))
                )
                is not None
            )
            # The local binding stores approvalId/boundDigest/state (not
            # the approval choice); matching the resolved FINAL approvalId
            # is sufficient once it has not already been consumed.
            binding_is_final_return = current_id == resolved_id
            if (
                resolved_id
                and (
                    not binding_is_final_return
                    or current_consumed
                )
            ):
                try:
                    runtime.refresh_approval_binding(resolved_id)
                except Exception as error:
                    runtime._record(
                        "ApprovalReadFailed",
                        {
                            "commandId": command.get("commandId"),
                            "approvalId": resolved.get("approvalId"),
                            "error": str(error),
                        },
                        now_text,
                    )
                    return None
                binding = runtime.store.get_approval_binding(run_id)
    if binding is None:
        return None
    workspace = runtime.store.get_workspace(run_id)
    if workspace is None:
        return None
    try:
        observed = runtime.workspace_manager.observe_revision(workspace)
    except Exception as error:
        runtime._record(
            "WorkspaceObservationFailed",
            {
                "commandId": command["commandId"],
                "error": str(error),
            },
            now_text,
        )
        return None
    if observed != binding["workspaceRev"]:
        runtime._record(
            "WorkspaceRevisionMismatch",
            {
                "commandId": command["commandId"],
                "expectedWorkspaceRev": binding["workspaceRev"],
                "observedWorkspaceRev": observed,
            },
            now_text,
        )
        return None
    try:
        approval = runtime.refresh_approval_binding(binding["approvalId"])
    except Exception as error:
        runtime._record(
            "ApprovalReadFailed",
            {
                "commandId": command["commandId"],
                "approvalId": binding["approvalId"],
                "error": str(error),
            },
            now_text,
        )
        return None
    if approval["state"] != "DECIDED":
        return None
    if command["kind"] == "CANCEL_RUN":
        if approval.get("choice") != "CANCEL":
            runtime._record(
                "ApprovalCancelRejected",
                {
                    "commandId": command["commandId"],
                    "approvalId": binding["approvalId"],
                    "reason": "approval choice is not CANCEL",
                    "choice": approval.get("choice"),
                },
                now_text,
            )
            return None
        if str(approval.get("taskId") or "") != str(
            binding.get("taskId") or ""
        ):
            runtime._record(
                "ApprovalCancelRejected",
                {
                    "commandId": command["commandId"],
                    "approvalId": binding["approvalId"],
                    "reason": "approval task does not match binding",
                },
                now_text,
            )
            return None
        try:
            task = runtime.coordinator.get_task(str(binding["taskId"]))
        except Exception as error:
            runtime._record(
                "ApprovalCancelRejected",
                {
                    "commandId": command["commandId"],
                    "approvalId": binding["approvalId"],
                    "reason": f"task read failed: {error}",
                },
                now_text,
            )
            return None
        if task.get("phase") != "STOPPING":
            runtime._record(
                "ApprovalCancelRejected",
                {
                    "commandId": command["commandId"],
                    "approvalId": binding["approvalId"],
                    "taskId": binding.get("taskId"),
                    "phase": task.get("phase"),
                    "reason": (
                        "approval-bound CANCEL_RUN requires STOPPING "
                        "task phase"
                    ),
                },
                now_text,
            )
            return None

    baseline_mismatch = approval_workspace_mismatch(
        runtime,
        approval=approval,
        binding=binding,
        workspace=workspace,
        observed=observed,
        now_text=now_text,
    )
    if baseline_mismatch is not None:
        runtime._record(
            "WorkspaceRevisionMismatch",
            {
                "commandId": command["commandId"],
                "approvalId": binding["approvalId"],
                "expectedWorkspaceRev": binding["workspaceRev"],
                "observedWorkspaceRev": observed,
                **baseline_mismatch,
            },
            now_text,
        )
        return None

    claim = runtime._claim(command, now_text, event_type="CommandClaimed")
    if claim is None:
        return None
    try:
        consumption = runtime.coordinator.consume_command(
            command["commandId"],
            run_id=claim["runId"],
            epoch=int(claim["epoch"]),
            observed_workspace_rev=observed,
            bound_digest=binding["boundDigest"],
            capability_ref=runtime.capability_ref,
            idempotency_key=(
                f"node:{runtime.node_id}:{command['commandId']}:consume"
            ),
        )
    except Exception as error:
        runtime._record(
            "CommandConsumeFailed",
            {
                "commandId": command["commandId"],
                "error": str(error),
            },
            now_text,
        )
        return {"claimed": command["commandId"], "executed": None}
    runtime._record(
        "CommandConsumed",
        {
            "commandId": command["commandId"],
            "consumptionId": consumption.get("consumptionId"),
            "validUntil": consumption.get("validUntil"),
        },
        now_text,
    )
    runtime.store.set_meta(
        _approval_consumed_key(binding["approvalId"]),
        command["commandId"],
    )
    if command["kind"] in {"CORRECT", "RETURN_FOR_REVISION"}:
        result, invoked = run_managed_turn(
            runtime,
            command=command,
            claim=claim,
            workspace=workspace,
            approval=approval,
            now_text=now_text,
        )
        runtime._submit_receipt(command, claim, result, now_text)
        return {
            "claimed": command["commandId"],
            "executed": command["commandId"] if invoked else None,
        }
    if command["kind"] == "CANCEL_RUN":
        # A3 approval-bound CANCEL_RUN is only decidable while
        # WAITING_DECISION, so no model turn is active. Confirm the idle
        # stop directly after A4 validation/consumption; never invoke the
        # harness for CANCEL_RUN.
        submit_control_receipt(
            runtime,
            command,
            claim,
            status="APPLIED",
            reason=APPROVAL_CANCEL_IDLE_APPLIED_REASON,
            now_text=now_text,
        )
        runtime.store.set_current_lease({})
        runtime._record(
            "ControlLeaseReleased",
            {
                "commandId": command["commandId"],
                "kind": command["kind"],
                "runId": claim.get("runId"),
                "status": "APPLIED",
                "reason": APPROVAL_CANCEL_IDLE_APPLIED_REASON,
                "approvalBound": True,
            },
            now_text,
        )
        return {"claimed": command["commandId"], "executed": None}
    result = runtime.harness.execute(
        command=command["payload"],
        claim=claim,
        workspace=workspace,
    )
    runtime._submit_receipt(command, claim, result, now_text)
    return {"claimed": command["commandId"], "executed": command["commandId"]}
