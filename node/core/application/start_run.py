"""Prepare a claimed START_RUN and dispatch the managed turn."""

from __future__ import annotations

from typing import Any, Mapping, TYPE_CHECKING

from node.core.ports.harness import HarnessResult

from .managed_turn import run_managed_turn
from .workspace_takeover import (
    prepare_imported_takeover_workspace,
    prepare_takeover_workspace,
)

if TYPE_CHECKING:
    from .runtime import NodeRuntime


def handle_start_run(
    runtime: NodeRuntime,
    command: dict[str, Any],
    now_text: str,
) -> dict[str, Any] | None:
    claim = runtime._claim(command, now_text, event_type="RunClaimed")
    if claim is None:
        return None
    # Defense in depth: the coordinator refuses claims for another project
    # and echoes the claim's projectId. Verify it before workspace/harness
    # work without adding another round trip.
    claim_project = claim.get("projectId")
    if (
        runtime.project_id is not None
        and isinstance(claim_project, str)
        and claim_project
        and claim_project != runtime.project_id
    ):
        runtime._record(
            "CommandProjectMismatch",
            {
                "commandId": command["commandId"],
                "taskId": claim.get("taskId"),
                "runId": claim.get("runId"),
                "expectedProjectId": runtime.project_id,
                "actualProjectId": claim_project,
            },
            now_text,
        )
        lease = claim.get("lease")
        if isinstance(lease, dict):
            runtime.store.set_current_lease_if_matches(lease, {})
        return {
            "claimed": command["commandId"],
            "executed": None,
        }
    payload = command.get("payload")
    if not isinstance(payload, Mapping):
        payload = {}
    takeover_marker = payload.get("takeoverFromRunId")
    takeover_id = payload.get("takeoverId")
    workspace = None
    if takeover_marker is None and takeover_id is None:
        if runtime.workspace_provider is not None:
            task_for_workspace = None
            try:
                task_for_workspace = runtime.coordinator.get_task(
                    claim["taskId"]
                )
                workspace = runtime.workspace_provider.prepare_task(
                    task=task_for_workspace,
                    task_id=claim["taskId"],
                    run_id=claim["runId"],
                    now_text=now_text,
                )
            except Exception as error:
                runtime._record(
                    "WorkspacePreparationFailed",
                    {
                        "commandId": command["commandId"],
                        "error": str(error),
                    },
                    now_text,
                )
                if task_for_workspace and task_for_workspace.get("expectedSessionVersion"):
                    # The selected version could not be prepared. No turn ran.
                    # Keep local diagnostics private and report a bounded reason.
                    result = HarnessResult(
                        status="REJECTED", observed_at=now_text,
                        reason="Selected working version unavailable. Check the branch and select the version again.",
                    )
                    runtime._submit_receipt(command, claim, result, now_text)
                    runtime.store.set_current_lease_if_matches(claim["lease"], {})
                return {
                    "claimed": command["commandId"],
                    "executed": None,
                }
            runtime.store.save_workspace(
                claim["taskId"],
                claim["runId"],
                workspace,
                now=now_text,
            )
            runtime._record(
                "WorkspacePrepared",
                {
                    "workspaceId": workspace.workspace_id,
                    "workspaceRev": workspace.workspace_rev,
                    "taskId": claim["taskId"],
                    "runId": claim["runId"],
                },
                now_text,
            )
        elif runtime.workspace_manager is not None and runtime.workspace_source:
            try:
                workspace = runtime.workspace_manager.prepare(
                    runtime.workspace_source
                )
            except Exception as error:
                runtime._record(
                    "WorkspacePreparationFailed",
                    {
                        "commandId": command["commandId"],
                        "error": str(error),
                    },
                    now_text,
                )
                return {
                    "claimed": command["commandId"],
                    "executed": None,
                }
            runtime.store.save_workspace(
                claim["taskId"],
                claim["runId"],
                workspace,
                now=now_text,
            )
            runtime._record(
                "WorkspacePrepared",
                {
                    "workspaceId": workspace.workspace_id,
                    "workspaceRev": workspace.workspace_rev,
                    "taskId": claim["taskId"],
                    "runId": claim["runId"],
                },
                now_text,
            )
    elif takeover_id is not None:
        workspace, failure_reason = (
            prepare_imported_takeover_workspace(
                runtime,
                command=command,
                claim=claim,
                takeover_from=takeover_marker,
                takeover_id=takeover_id,
                now_text=now_text,
            )
        )
        if workspace is None:
            result = HarnessResult(
                status="REJECTED",
                native_ref=None,
                reason=(
                    failure_reason
                    or (
                        "takeover workspace import failed; refusing "
                        "fresh source fallback"
                    )
                ),
                observed_at=now_text,
            )
            runtime._submit_receipt(command, claim, result, now_text)
            return {"claimed": command["commandId"], "executed": None}
    else:
        workspace, failure_reason = prepare_takeover_workspace(
            runtime,
            command=command,
            claim=claim,
            takeover_from=takeover_marker,
            now_text=now_text,
        )
        if workspace is None:
            result = HarnessResult(
                status="REJECTED",
                native_ref=None,
                reason=(
                    failure_reason
                    or (
                        "takeover workspace fork failed; refusing fresh "
                        "source fallback"
                    )
                ),
                observed_at=now_text,
            )
            runtime._submit_receipt(command, claim, result, now_text)
            return {"claimed": command["commandId"], "executed": None}
    if runtime.harness is None:
        return {"claimed": command["commandId"], "executed": None}
    result, invoked = run_managed_turn(
        runtime,
        command=command,
        claim=claim,
        workspace=workspace,
        approval=None,
        now_text=now_text,
    )
    runtime._submit_receipt(command, claim, result, now_text)
    return {
        "claimed": command["commandId"],
        "executed": command["commandId"] if invoked else None,
    }
