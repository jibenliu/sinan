"""One isolated correction per policy action, with durable D4 recovery."""
from __future__ import annotations

import json
import re
from dataclasses import asdict
from typing import TYPE_CHECKING

from node.core.ports.harness import HarnessResult
from node.verification.candidates import CandidateError

from .acceptance import REWORK, check_rework, write_origin
from .command_policy import parse_steer_timestamp
from .managed_turn import run_managed_turn

if TYPE_CHECKING:
    from .runtime import NodeRuntime


def _execute(
    runtime: NodeRuntime, command: dict, claim: dict, remote: dict, now_text: str,
) -> tuple[HarnessResult, bool] | None:
    payload, command_id = command["payload"], command["commandId"]
    fields = (
        "actionId", "attemptId", "contractDigest", "artifactRef", "candidateDigest",
        "baselineDigest", "workspaceRev", "grantDigest", "deadline",
    )
    if (
        not all(isinstance(payload.get(k), str) and payload[k] for k in fields)
        or any(payload.get(k) != remote.get(k) for k in (*fields, "feedback", "remainingBudget"))
        or not isinstance(payload.get("feedback"), list) or not payload["feedback"]
        or not isinstance(payload.get("remainingBudget"), dict)
        or payload.get("payloadDigest") != payload["grantDigest"]
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", payload["grantDigest"])
    ):
        raise CandidateError("invalid rework grant")
    task = runtime.coordinator.get_task(claim["taskId"])
    check_rework(runtime, command, claim, task, before_consume=True)
    workspace = runtime.store.get_workspace(claim["runId"])
    prior = write_origin(runtime, claim["lease"], task, workspace, payload)
    try:
        consumption = runtime.coordinator.consume_command(
            command_id, run_id=claim["runId"], epoch=int(claim["epoch"]),
            observed_workspace_rev=prior.workspace_rev, bound_digest=payload["grantDigest"],
            capability_ref=runtime.capability_ref,
            idempotency_key=f"node:{runtime.node_id}:{command_id}:consume",
        )
    except Exception as error:
        # Transport failures need a command read, never an immediate retry.
        if getattr(error, "status", None) in {400, 403, 404, 409, 410, 412, 422}:
            raise CandidateError("rework authorization refused") from error
        raise
    if not runtime.store.reserve_rework(command_id):
        return None
    runtime._record("CommandConsumed", {
        "commandId": command_id, "consumptionId": consumption.get("consumptionId"),
        "validUntil": consumption.get("validUntil"),
    }, now_text)
    return run_managed_turn(
        runtime, command=command, claim={**claim, "consumption": consumption},
        workspace=workspace, approval=None, now_text=now_text,
    )


def _remember(runtime: NodeRuntime, command: dict, result: HarnessResult, now_text: str) -> dict:
    payload = command["payload"]
    record = {
        "actionId": payload["actionId"], "attemptId": payload["attemptId"],
        "result": asdict(result), "observedAt": now_text,
    }
    if result.status == "APPLIED":
        workspace = runtime.store.get_workspace(payload["runId"])
        snapshot = runtime.workspace_manager.snapshot(workspace)
        record.update(workspaceId=workspace.workspace_id, manifestDigest=snapshot["manifestDigest"])
    runtime.store.set_meta(f"acceptance:rework:{command['commandId']}", json.dumps(record))
    return record


def handle_rework(runtime: NodeRuntime, command: dict, now_text: str) -> dict | None:
    command_id, payload = command["commandId"], command["payload"]
    local = runtime.store.get_current_lease()
    if local and local["runId"] != payload["runId"]:
        return None
    claim = command.get("claim") or runtime._claim(
        command, now_text, event_type="ReworkClaimed", expected_epoch=int(payload["epoch"]),
    )
    if claim is None:
        return None
    remote = runtime.coordinator.get_command(command_id)
    lease = claim["lease"]
    if (
        remote.get("kind") != REWORK or remote.get("claimedBy") != runtime.node_id
        or any(remote.get(k) != payload.get(k) or str(remote[k]) != str(claim[k])
               for k in ("commandId", "taskId", "runId", "epoch"))
        or lease.get("activationRef") != command_id
    ):
        raise CandidateError("coordinator rework binding changed")
    saved = json.loads(runtime.store.get_meta(f"acceptance:rework:{command_id}") or "null")
    status = remote["status"]
    if status in {"REJECTED", "UNKNOWN", "EXPIRED", "UNSUPPORTED"}:
        runtime.store.mark_receipt(command_id, remote, now=now_text)
        runtime.store.set_current_lease_if_matches(lease, {})
        return {"claimed": None, "executed": None}
    if status not in {"ACCEPTED", "APPLIED"}:
        return None
    if command.get("claim") and not local:
        # A crash can leave D3 in the inbox before the local lease is installed.
        expiry = parse_steer_timestamp(lease.get("expiresAt"))
        if expiry and expiry > runtime.clock() and runtime.store.set_current_lease_if_matches({}, lease):
            runtime.heartbeat()
    current = runtime.store.get_current_lease()
    if current and current.get("activationRef") != command_id:
        return None
    if not current and not remote["consumedAt"]:
        return None  # An expired D3 cannot authorize a write.

    invoked = False
    if saved:
        result = HarnessResult(**saved["result"])
        if saved["actionId"] != remote["actionId"] or saved["attemptId"] != remote["attemptId"]:
            raise CandidateError("local rework receipt binding changed")
    elif status == "APPLIED":
        raise CandidateError("confirmed rework has no local execution record")
    else:
        if remote["consumedAt"] is not None:
            result = HarnessResult(status="UNKNOWN", reason="consumed rework has no durable outcome", observed_at=now_text)
        else:
            try:
                outcome = _execute(runtime, command, claim, remote, now_text)
                if outcome is None:
                    return None
                result, invoked = outcome
            except CandidateError as error:
                result = HarnessResult(status="REJECTED", reason=str(error), observed_at=now_text)
        saved = _remember(runtime, command, result, now_text)
    confirmed = None
    if status == "APPLIED":
        if result.status != "APPLIED" or (remote.get("nativeReceipt") or {}).get("nativeRef") != result.native_ref:
            raise CandidateError("coordinator receipt differs from the local outcome")
        confirmed = {"commandId": command_id, "taskId": claim["taskId"], "commandStatus": status}
    if result.status == "APPLIED":
        current = runtime.store.get_current_lease()
        expiry = parse_steer_timestamp(current.get("expiresAt"))
        if current.get("activationRef") != command_id or not expiry or expiry <= runtime.clock():
            # Keep the local result for reconciliation. A superseded lease
            # cannot confirm a write or block the next command on the node.
            runtime.store.set_current_lease_if_matches(lease, {})
            return None
    runtime._submit_receipt(command, claim, result, saved["observedAt"], confirmed=confirmed)
    if result.status != "APPLIED":
        runtime.store.set_current_lease_if_matches(lease, {})
    return {"claimed": command_id, "executed": command_id if invoked else None}
