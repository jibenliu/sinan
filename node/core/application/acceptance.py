"""Freeze managed writes and dispatch read-only, independently verified attempts."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from typing import Any, TYPE_CHECKING

from node.core.ports.workspace import WorkspaceHandle
from node.verification.candidates import CandidateError, CandidateStore, SealedCandidate
from node.verification.dispatch import enqueue_attempt
from node.workspace.local import LocalWorkspaceManager

from .command_policy import _approval_consumed_key, parse_steer_timestamp
from .control_commands import submit_control_receipt

if TYPE_CHECKING:
    from .runtime import NodeRuntime


MODE = "ACCEPTANCE_V1"
REVERIFY = "REVERIFY_CANDIDATE"
REWORK = "REWORK_CANDIDATE"


def _archive(runtime: NodeRuntime) -> CandidateStore:
    if not isinstance(runtime.workspace_manager, LocalWorkspaceManager):
        raise CandidateError("local replay archive is unavailable")
    return CandidateStore(runtime.store, runtime.workspace_manager)


def _check_activation(runtime: NodeRuntime, task: dict, lease: dict) -> None:
    current = runtime.store.get_current_lease()
    expiry = parse_steer_timestamp(current.get("expiresAt"))
    if (
        not expiry or expiry <= runtime.clock()
        or task.get("acceptanceMode") != MODE
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", task.get("contractDigest") or "")
        or not lease.get("activationRef")
        or task.get("taskId") != lease.get("taskId")
        or task.get("currentRunId") != lease.get("runId")
        or str(task.get("currentRunEpoch")) != str(lease.get("epoch"))
        or task.get("currentRunNodeId", runtime.node_id) != runtime.node_id
        or any(current.get(k) != lease.get(k) for k in ("taskId", "runId", "epoch", "activationRef"))
    ):
        raise CandidateError("acceptance run, contract or activation mismatch")


def check_rework(
    runtime: NodeRuntime, command: dict, claim: dict, task: dict, *, before_consume: bool = False,
) -> None:
    """The only eligible writer is an explicitly enabled isolated harness."""
    lease, payload = claim["lease"], command["payload"]
    _check_activation(runtime, task, lease)
    active = task.get("activeAttempt") or {}
    if (
        getattr(runtime.harness, "supports_isolated_rework", False) is not True
        or lease["activationRef"] != command["commandId"]
        or task.get("phase") != ("VERIFYING" if before_consume else "RUNNING")
        or task.get("reportRef") != payload["attemptId"]
        or active.get("state") != "CLOSED" or active.get("attemptId") != payload["attemptId"]
        or active.get("artifactRef") != payload["artifactRef"]
        or task["contractDigest"] != payload["contractDigest"]
    ):
        raise CandidateError("isolated rework is no longer authorized")
    now = runtime.clock()
    deadline = parse_steer_timestamp(payload.get("deadline"))
    if not deadline or now >= deadline:
        raise CandidateError("rework authorization expired")
    if before_consume:
        return
    grant = claim["consumption"]
    start = parse_steer_timestamp(grant.get("consumedAt"))
    expiry = parse_steer_timestamp(grant.get("validUntil"))
    if (
        not grant.get("consumptionId") or not start or not expiry
        or not start <= now < min(expiry, start + timedelta(seconds=60))
        or any(str(grant.get(k)) != str(claim[k]) for k in ("commandId", "taskId", "runId", "epoch"))
    ):
        raise CandidateError("rework start window expired or invalid")


def write_origin(
    runtime: NodeRuntime, lease: dict, task: dict, workspace: WorkspaceHandle, facts: dict,
) -> SealedCandidate:
    if not workspace or facts.get("contractDigest") != task["contractDigest"]:
        raise CandidateError("write is not bound to the contract")
    prior = _archive(runtime).load(
        lease["runId"], facts.get("artifactRef"), contract_digest=task["contractDigest"],
        baseline_digest=facts.get("baselineDigest", workspace.baseline_digest),
        candidate_digest=facts.get("candidateDigest"), workspace_rev=facts.get("workspaceRev"),
    )
    if prior.workspace_id != workspace.workspace_id or prior.baseline_digest != workspace.baseline_digest:
        raise CandidateError("write is not bound to the current candidate")
    return prior


def prepare_write(
    runtime: NodeRuntime, command: dict, claim: dict, task: dict,
    workspace: WorkspaceHandle, approval: dict | None, now_text: str,
) -> WorkspaceHandle:
    """Preserve W0 before the first harness call. A return never unseals W1."""
    lease = claim.get("lease") or {}
    if not (task.get("acceptanceMode") or task.get("contractDigest") or lease.get("activationRef")):
        return workspace
    _check_activation(runtime, task, lease)
    archive = _archive(runtime)
    run_id = lease["runId"]
    kind = command["kind"]
    if kind in {"RETURN_FOR_REVISION", REWORK}:
        if kind == REWORK:
            check_rework(runtime, command, claim, task)
            facts = command["payload"]
        else:
            facts = (approval or {}).get("boundFacts") or {}
        prior = write_origin(runtime, lease, task, workspace, facts)
        fork = archive.workspace.fork_candidate(prior.handle, from_run_id=run_id)
        runtime.store.save_workspace(task["taskId"], run_id, fork, now=now_text)
        return fork
    if kind != "START_RUN" and (
        kind != "CORRECT" or not runtime.store.get_baseline(run_id)
        or archive.workspace.snapshot(workspace)["sealed"]
    ):
        raise CandidateError("write requires the original unsealed workspace")
    archive.save_baseline(run_id, workspace)
    return workspace


def record_ready_write(runtime: NodeRuntime, command: dict, claim: dict) -> None:
    """Called only after an APPLIED D4 and successful command event submission."""
    lease = claim.get("lease") or {}
    if command["kind"] not in {"CORRECT", "RETURN_FOR_REVISION", REWORK} or not lease.get("activationRef"):
        return
    workspace = runtime.store.get_workspace(lease["runId"])
    if workspace is not None:
        runtime.store.set_meta(
            f"acceptance:write:{command['commandId']}",
            json.dumps([lease["runId"], lease["epoch"], lease["activationRef"], workspace.workspace_id]),
        )


def _dispatch_key(run_id: str, artifact: str, action_id: str | None) -> str:
    return "acceptance:dispatch:" + json.dumps([run_id, artifact, action_id])


def _publish(
    runtime: NodeRuntime, candidate: SealedCandidate, attempt_id: str, action_id: str | None,
) -> None:
    key = _dispatch_key(candidate.run_id, candidate.candidate_id, action_id)
    recorded = runtime.store.get_meta(key)
    if recorded:
        if recorded != attempt_id:
            raise CandidateError("conflicting verification attempt")
        return
    enqueue_attempt(
        _archive(runtime).workspace.root, run_id=candidate.run_id,
        attempt_id=attempt_id, artifact_ref=candidate.candidate_id,
    )
    runtime.store.set_meta(key, attempt_id)


def _register(
    runtime: NodeRuntime, task: dict, lease: dict, candidate: SealedCandidate,
    action_id: str | None,
) -> str:
    _check_activation(runtime, task, lease)
    dispatched = runtime.store.get_meta(_dispatch_key(candidate.run_id, candidate.candidate_id, action_id))
    if dispatched:
        return dispatched
    body = {
        **candidate.binding(),
        "expectedTaskRev": int(task["rev"]),
        "epoch": int(lease["epoch"]),
        "activationRef": lease["activationRef"],
        "goalVersion": task["goalVersion"],
        "planRef": runtime.plan_ref,
        "actionId": action_id,
        "methodProposal": task["acceptanceMethod"],
    }
    try:
        response = runtime.coordinator.register_attempt(
            candidate.run_id, body=body,
            idempotency_key=f"attempt:{candidate.candidate_id}:{action_id or 'initial'}",
        )
    except Exception as error:
        # A permanent refusal is a failed dispatch. Transport failures remain
        # unacknowledged until Q1 and the command view can be reconciled.
        if action_id and getattr(error, "status", None) in {400, 403, 404, 409, 410, 412, 422}:
            raise CandidateError("coordinator rejected verification attempt") from error
        raise
    attempt_id = response["attemptId"]
    _publish(runtime, candidate, attempt_id, action_id)
    return attempt_id


def register_write(
    runtime: NodeRuntime, task: dict, lease: dict, approvals: list[dict],
) -> bool:
    """A decision alone does not prove the approved command actually completed."""
    _check_activation(runtime, task, lease)
    action_id = None
    command_id = lease["activationRef"]
    rework = json.loads(runtime.store.get_meta(f"acceptance:rework:{command_id}") or "null")
    if rework and rework["attemptId"] == task.get("reportRef"):
        if rework["result"]["status"] != "APPLIED":
            return False
        action_id = rework["actionId"]
    else:
        decision = next((
            row for row in approvals if row["state"] == "DECIDED"
            and (row.get("kind"), row.get("choice")) in {
                ("CORRECTION", "CORRECT"), ("FINAL", "RETURN"),
            }
        ), None)
        if decision is None:
            return False
        command_id = runtime.store.get_meta(_approval_consumed_key(decision["approvalId"]))
    if not command_id:
        return False
    run_id = lease["runId"]
    workspace = runtime.store.get_workspace(run_id)
    ready = runtime.store.get_meta(f"acceptance:write:{command_id}")
    if not workspace or not ready or json.loads(ready) != [
        run_id, lease["epoch"], lease["activationRef"], workspace.workspace_id,
    ]:
        return False
    archive = _archive(runtime)
    if action_id and workspace.workspace_id != rework["workspaceId"]:
        raise CandidateError("rework workspace differs from the completed write")
    candidate = archive.seal(run_id, workspace, contract_digest=task["contractDigest"])
    if action_id and candidate.candidate_digest != rework["manifestDigest"]:
        raise CandidateError("rework output differs from the completed write")
    _register(runtime, task, lease, candidate, action_id)
    return True


def resume_active(runtime: NodeRuntime, task: dict, lease: dict, active: dict) -> bool:
    """Recover a successful registration whose response or queue write was lost."""
    _check_activation(runtime, task, lease)
    run_id = lease["runId"]
    artifact, action_id = active["artifactRef"], active.get("actionId")
    if active["activationRef"] != lease["activationRef"]:
        raise CandidateError("active verification belongs to a different lease")
    key = _dispatch_key(run_id, artifact, action_id)
    if runtime.store.get_meta(key) == active["attemptId"]:
        return False
    record = runtime.store.get_candidate(artifact)
    if not record:
        raise CandidateError("active verification candidate is unavailable")
    candidate = _archive(runtime).load(
        run_id, artifact, contract_digest=task["contractDigest"],
        baseline_digest=active.get("baselineDigest", record["baseline_digest"]),
        candidate_digest=active.get("candidateDigest", record["candidate_digest"]),
        workspace_rev=active.get("workspaceRev", "W1"),
    )
    _publish(runtime, candidate, active["attemptId"], action_id)
    return True


def _reverify(runtime: NodeRuntime, payload: dict, lease: dict, task: dict) -> str:
    _check_activation(runtime, task, lease)
    required = (
        "taskId", "runId", "actionId", "attemptId", "artifactRef", "contractDigest",
        "baselineDigest", "candidateDigest", "workspaceRev",
    )
    if (
        not all(isinstance(payload.get(k), str) and payload[k] for k in required)
        or payload["taskId"] != lease["taskId"] or payload["runId"] != lease["runId"]
        or int(payload["epoch"]) != int(lease["epoch"])
        or payload["contractDigest"] != task["contractDigest"]
    ):
        raise CandidateError("invalid re-verification binding")
    action_id = payload["actionId"]
    key = _dispatch_key(lease["runId"], payload["artifactRef"], action_id)
    dispatched = runtime.store.get_meta(key)
    if dispatched:
        return dispatched  # D4 was lost after delivery, possibly after E2.
    if task["phase"] != "VERIFYING":
        raise CandidateError("re-verification is no longer authorized")
    active = task.get("activeAttempt") or {}
    if active.get("state") == "ACTIVE":
        if active.get("actionId") != action_id or active["artifactRef"] != payload["artifactRef"]:
            raise CandidateError("a different attempt is already active")
        resume_active(runtime, task, lease, active)
        return active["attemptId"]
    if task.get("reportRef") and task["reportRef"] != payload["attemptId"]:
        raise CandidateError("the previous attempt has changed")
    candidate = _archive(runtime).load(
        lease["runId"], payload["artifactRef"], contract_digest=payload["contractDigest"],
        baseline_digest=payload["baselineDigest"], candidate_digest=payload["candidateDigest"],
        workspace_rev=payload["workspaceRev"],
    )
    return _register(runtime, task, lease, candidate, action_id)


def handle_reverification(
    runtime: NodeRuntime, command: dict[str, Any], now_text: str,
) -> dict[str, Any] | None:
    """D3 → read-only replay dispatch → D4. Never consume A4 or invoke a harness."""
    command_id, payload = command["commandId"], command["payload"]
    local = runtime.store.get_current_lease()
    if local and local["runId"] != payload["runId"]:
        return None
    claim = command.get("claim")
    if claim is not None:
        remote = runtime.coordinator.get_command(command_id)
        if (
            remote.get("commandId") != command_id or remote.get("kind") != REVERIFY
            or remote.get("taskId") != claim["taskId"] or remote.get("runId") != claim["runId"]
            or str(remote.get("epoch")) != str(claim["epoch"])
            or remote.get("claimedBy") != runtime.node_id
        ):
            raise CandidateError("coordinator command binding changed")
        if remote.get("status") in {"APPLIED", "REJECTED", "EXPIRED", "UNKNOWN", "UNSUPPORTED"}:
            runtime.store.mark_receipt(command_id, remote, now=now_text)
            return {"claimed": None, "executed": None}
        if remote.get("status") != "ACCEPTED":
            return None
        if not local:
            # A crash between durable claim and local lease installation.
            lease = claim["lease"]
            expiry = parse_steer_timestamp(lease.get("expiresAt"))
            if not expiry or expiry <= runtime.clock():
                return None
            if not runtime.store.set_current_lease_if_matches({}, lease):
                return None
            runtime.heartbeat()
    else:
        claim = runtime._claim(
            command, now_text, event_type="ReverificationClaimed", expected_epoch=int(payload["epoch"]),
        )
        if claim is None:
            return None
    task = runtime.coordinator.get_task(claim["taskId"])
    try:
        attempt_id = _reverify(runtime, payload, claim["lease"], task)
    except CandidateError as error:
        submit_control_receipt(
            runtime, command, claim, status="REJECTED", reason=str(error), now_text=now_text,
        )
        return {"claimed": command_id, "executed": None}
    submit_control_receipt(
        runtime, command, claim, status="APPLIED", reason=None,
        native_ref=attempt_id, now_text=now_text,
    )
    return {"claimed": command_id, "executed": command_id}
