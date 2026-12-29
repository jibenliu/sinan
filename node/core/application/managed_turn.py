"""Run a context-bound harness turn under the existing execution guard."""

from __future__ import annotations

import inspect
from typing import Any, Mapping, TYPE_CHECKING

from node.core.application.context import manifest_digest
from node.core.application.context_builder import (
    approval_guidance_metadata,
    build_managed_turn_context,
    redact_approval_guidance,
)
from node.core.application.guard import (
    ExecutionGuardError,
    WritePolicy,
    derive_write_policy,
    harness_guard_profile,
)
from node.core.domain.code_starter import code_goal_allowed, code_roots
from node.core.ports.harness import HarnessResult

from .acceptance import REWORK, check_rework, prepare_write
from .command_policy import NATIVE_CANCEL_REQUESTED_KEY
from .context_audit import (
    _validate_context_manifest_audit_response,
    context_manifest_idempotency_key,
    write_context_audit_failure_evidence,
    write_context_blocked_evidence,
    write_context_manifest_evidence,
)

if TYPE_CHECKING:
    from .runtime import NodeRuntime


def run_managed_turn(
    runtime: NodeRuntime,
    *,
    command: dict[str, Any],
    claim: dict[str, Any],
    workspace: Any,
    approval: dict[str, Any] | None,
    now_text: str,
) -> tuple[HarnessResult, bool]:
    """Assemble context and run one guarded managed write turn.

    Returns ``(HarnessResult, harness_invoked)``. Any context block, guard
    rejection or post-turn violation becomes an explicit ``REJECTED``
    result so the runtime can never report an unproven write as
    ``APPLIED``.
    """

    command_id = str(command["commandId"])
    kind = command.get("kind")
    if workspace is None:
        reason = (
            "managed turn blocked: execution guard has no isolated "
            "workspace to bound"
        )
        runtime._record(
            "ExecutionGuardRejected",
            {
                "commandId": command_id,
                "kind": kind,
                "category": "UNSUPPORTED",
                "reason": reason,
            },
            now_text,
        )
        return (
            HarnessResult(
                status="REJECTED",
                reason=reason,
                observed_at=now_text,
            ),
            False,
        )
    try:
        task = runtime.coordinator.get_task(claim["taskId"])
    except Exception as error:
        reason = f"managed turn blocked: task read failed: {error}"
        runtime._record(
            "ContextAssemblyFailed",
            {"commandId": command_id, "kind": kind, "error": str(error)},
            now_text,
        )
        return (
            HarnessResult(
                status="REJECTED",
                reason=reason,
                observed_at=now_text,
            ),
            False,
        )
    try:
        workspace = prepare_write(runtime, command, claim, task, workspace, approval, now_text)
    except Exception as error:
        reason = f"acceptance workspace unavailable: {error}"
        runtime._record(
            "AcceptanceWorkspaceRejected",
            {"commandId": command_id, "kind": kind, "reason": reason},
            now_text,
        )
        return HarnessResult(status="REJECTED", reason=reason, observed_at=now_text), False
    goal = task.get("goal") or {}
    try:
        # Also check revised or taken-over tasks, independently of the client
        # and the worker catalog that was available when the task was created.
        for item in runtime.capabilities:
            if isinstance(item, dict) and item.get("type") == "acceptanceCatalog":
                roots = code_roots(item.get("checks", []))
                if roots and not code_goal_allowed(goal, roots[0]):
                    raise ValueError("the code starter requires one reviewed source path and its original checks")
        write_policy = derive_write_policy(goal)
    except Exception as error:
        reason = f"managed turn blocked: invalid goal write policy: {error}"
        runtime._record(
            "ExecutionGuardRejected",
            {
                "commandId": command_id,
                "kind": kind,
                "category": "POLICY",
                "reason": reason,
            },
            now_text,
        )
        return (
            HarnessResult(
                status="REJECTED",
                reason=reason,
                observed_at=now_text,
            ),
            False,
        )
    try:
        events = runtime.store.events()
    except Exception:
        events = []
    try:
        inputs = build_managed_turn_context(
            task=task,
            goal=goal,
            command=command["payload"],
            claim=claim,
            approval=approval,
            workspace=workspace,
            workspace_manager=runtime.workspace_manager,
            assertion_specs=runtime.assertion_specs,
            events=events,
            write_policy=write_policy,
            plan_ref=runtime.plan_ref,
            node_id=runtime.node_id,
            capability_ref=runtime.capability_ref,
        )
        assembly = runtime.context_policy.build(inputs, created_at=now_text)
    except Exception as error:
        reason = f"managed turn blocked: context assembly failed: {error}"
        runtime._record(
            "ContextAssemblyFailed",
            {"commandId": command_id, "kind": kind, "error": str(error)},
            now_text,
        )
        return (
            HarnessResult(
                status="REJECTED",
                reason=reason,
                observed_at=now_text,
            ),
            False,
        )
    if assembly.blocked:
        evidence_path = write_context_blocked_evidence(
            runtime,
            workspace,
            command_id,
            str(kind),
            assembly,
        )
        runtime._record(
            "ContextManifestBlocked",
            {
                "commandId": command_id,
                "kind": kind,
                "reason": assembly.block_reason,
                "p0Digest": assembly.p0_digest,
                "requiredTokens": assembly.required_tokens,
                "budgetTokens": assembly.budget_tokens,
                "p0Tokens": assembly.p0_tokens,
                "evidencePath": evidence_path,
            },
            now_text,
        )
        return (
            HarnessResult(
                status="REJECTED",
                reason=f"managed turn blocked: {assembly.block_reason}",
                observed_at=now_text,
            ),
            False,
        )
    evidence_prompt = assembly.prompt
    guidance_meta = (
        approval_guidance_metadata(approval)
        if isinstance(approval, Mapping)
        else {
            "reasonPresent": False,
            "reasonLength": 0,
            "annotationsPresent": False,
            "annotationsCount": 0,
            "annotationsBodyChars": 0,
        }
    )
    decision_reason_present = bool(guidance_meta["reasonPresent"])
    decision_reason_length = int(guidance_meta["reasonLength"])
    annotations_present = bool(guidance_meta["annotationsPresent"])
    annotations_count = int(guidance_meta["annotationsCount"])
    annotations_body_chars = int(guidance_meta["annotationsBodyChars"])
    prompt_redacted = False
    if isinstance(approval, Mapping) and isinstance(assembly.prompt, str):
        (
            evidence_prompt,
            prompt_redacted,
            _redacted_reason_length,
        ) = redact_approval_guidance(assembly.prompt, approval)
    manifest_evidence = write_context_manifest_evidence(
        runtime,
        workspace,
        command_id,
        str(kind),
        assembly,
        prompt=evidence_prompt,
        decision_reason_present=decision_reason_present,
        decision_reason_length=decision_reason_length,
        annotations_present=annotations_present,
        annotations_count=annotations_count,
        annotations_body_chars=annotations_body_chars,
        prompt_redacted=prompt_redacted,
    )
    assert assembly.manifest is not None
    recorded_payload = {
        "commandId": command_id,
        "kind": kind,
        "manifest": assembly.manifest,
        "manifestDigest": assembly.manifest_digest,
        "p0Digest": assembly.p0_digest,
        "promptDigest": assembly.prompt_digest,
        "tokenEstimate": assembly.token_estimate,
        "budgetTokens": assembly.budget_tokens,
        "renderer": assembly.manifest["renderer"],
        "includedCount": len(assembly.manifest["includedEvidence"]),
        "omittedCount": len(assembly.manifest["omittedEntries"]),
        "summaryCount": len(assembly.manifest["summarySources"]),
        "evidencePath": manifest_evidence,
        "decisionReasonPresent": decision_reason_present,
        "decisionReasonLength": decision_reason_length,
        "promptRedacted": prompt_redacted,
    }
    # Keep pre-5B event/evidence shape byte-compatible when no annotations
    # are present; annotation metadata is only added when there are bounded
    # annotations to deliver (bodies never recorded).
    if annotations_present:
        recorded_payload.update(
            {
                "annotationsPresent": True,
                "annotationsCount": annotations_count,
                "annotationsBodyChars": annotations_body_chars,
            }
        )
    runtime._record(
        "ContextManifestRecorded",
        recorded_payload,
        now_text,
    )
    manifest = assembly.manifest
    assert manifest is not None
    run_id = str(claim.get("runId") or "")
    local_digest = str(
        assembly.manifest_digest or manifest_digest(manifest)
    )
    idempotency_key = context_manifest_idempotency_key(
        run_id,
        command_id,
        local_digest,
    )
    audit_error: Exception | None = None
    published: dict[str, Any] | None = None
    try:
        audit_response = runtime.coordinator.store_context_manifest(
            run_id,
            manifest=manifest,
            command_id=command_id,
            idempotency_key=idempotency_key,
        )
        published = _validate_context_manifest_audit_response(
            audit_response,
            run_id=run_id,
            command_id=command_id,
            digest=local_digest,
            task_id=str(claim.get("taskId") or ""),
            p0_digest=assembly.p0_digest,
            goal_version=str(manifest.get("goalVersion") or ""),
        )
    except Exception as error:
        audit_error = error
    if audit_error is not None:
        audit_reason = (
            "managed turn blocked: context manifest audit publish "
            f"failed: {audit_error}"
        )
        audit_evidence = write_context_audit_failure_evidence(
            runtime,
            workspace,
            command_id,
            {
                "commandId": command_id,
                "kind": kind,
                "runId": run_id,
                "manifestDigest": local_digest,
                "p0Digest": assembly.p0_digest,
                "idempotencyKey": idempotency_key,
                "error": str(audit_error),
                "errorType": type(audit_error).__name__,
                "status": getattr(audit_error, "status", None),
                "code": getattr(audit_error, "code", None),
                "manifestEvidencePath": manifest_evidence,
                "recordedAt": now_text,
            },
        )
        runtime._record(
            "ContextManifestPublishFailed",
            {
                "commandId": command_id,
                "kind": kind,
                "runId": run_id,
                "manifestDigest": local_digest,
                "p0Digest": assembly.p0_digest,
                "idempotencyKey": idempotency_key,
                "error": str(audit_error),
                "errorType": type(audit_error).__name__,
                "status": getattr(audit_error, "status", None),
                "code": getattr(audit_error, "code", None),
                "manifestEvidencePath": manifest_evidence,
                "evidencePath": audit_evidence,
            },
            now_text,
        )
        return (
            HarnessResult(
                status="REJECTED",
                reason=audit_reason,
                observed_at=now_text,
            ),
            False,
        )
    assert published is not None
    runtime._record(
        "ContextManifestPublished",
        {
            "commandId": command_id,
            "kind": kind,
            "runId": run_id,
            "manifestDigest": local_digest,
            "p0Digest": assembly.p0_digest,
            "idempotencyKey": idempotency_key,
            "manifestId": published.get("manifestId"),
            "taskId": published.get("taskId"),
            "responseCommandId": published.get("commandId"),
            "goalVersion": published.get("goalVersion"),
            "createdAt": published.get("createdAt"),
            "coordinatorManifestDigest": published.get("manifestDigest"),
            "manifestEvidencePath": manifest_evidence,
        },
        now_text,
    )
    if runtime.execution_guard is None:
        reason = "managed turn blocked: no execution guard configured"
        runtime._record(
            "ExecutionGuardRejected",
            {
                "commandId": command_id,
                "kind": kind,
                "category": "UNSUPPORTED",
                "reason": reason,
            },
            now_text,
        )
        return (
            HarnessResult(
                status="REJECTED",
                reason=reason,
                observed_at=now_text,
            ),
            False,
        )
    profile, profile_error = harness_guard_profile(runtime.harness)
    try:
        session = runtime.execution_guard.begin(
            handle=workspace,
            policy=write_policy,
            profile=profile,
            profile_error=profile_error,
            command_id=command_id,
            command_kind=str(kind),
            now_text=now_text,
        )
    except ExecutionGuardError as error:
        runtime._record(
            "ExecutionGuardRejected",
            {
                "commandId": command_id,
                "kind": kind,
                "category": error.kind,
                "reason": error.reason,
                "details": error.details,
                "evidencePath": error.details.get("evidencePath"),
            },
            now_text,
        )
        return (
            HarnessResult(
                status="REJECTED",
                reason=(
                    "managed turn blocked: execution guard rejected: "
                    f"{error.reason}"
                ),
                observed_at=now_text,
            ),
            False,
        )
    except Exception as error:
        reason = f"managed turn blocked: execution guard failed: {error}"
        runtime._record(
            "ExecutionGuardRejected",
            {
                "commandId": command_id,
                "kind": kind,
                "category": "UNSUPPORTED",
                "reason": reason,
            },
            now_text,
        )
        return (
            HarnessResult(
                status="REJECTED",
                reason=reason,
                observed_at=now_text,
            ),
            False,
        )

    if kind == REWORK:
        try:
            # Context registration and guard setup can consume the rest of
            # the launch window. Check once more immediately before execution.
            latest = runtime.coordinator.get_task(claim["taskId"])
            check_rework(runtime, command, claim, latest)
        except Exception as error:
            runtime.execution_guard.finish(session, now_text=now_text)
            return HarnessResult(status="REJECTED", reason=str(error), observed_at=now_text), False

    harness_error: Exception | None = None
    try:
        result = invoke_harness(
            runtime,
            command=command["payload"],
            claim=claim,
            workspace=workspace,
            prompt=assembly.prompt,
            write_policy=write_policy,
        )
    except Exception as error:
        harness_error = error
        result = HarnessResult(
            status="REJECTED",
            reason=f"harness error: {error}",
            observed_at=now_text,
        )
    try:
        outcome = runtime.execution_guard.finish(session, now_text=now_text)
    except Exception as error:
        reason = f"managed turn blocked: post-turn guard failed: {error}"
        quarantined = False
        if runtime.workspace_manager is not None:
            try:
                runtime.workspace_manager.quarantine(workspace, reason)
                quarantined = True
            except Exception:
                quarantined = False
        runtime._record(
            "ExecutionGuardViolation",
            {
                "commandId": command_id,
                "kind": kind,
                "reason": reason,
                "violations": [
                    {
                        "kind": "POST_GUARD_FAILED",
                        "path": "",
                        "detail": str(error),
                    }
                ],
                "changedPaths": [],
                "quarantined": quarantined,
            },
            now_text,
        )
        return (
            HarnessResult(
                status="REJECTED",
                reason=reason,
                observed_at=now_text,
            ),
            True,
        )
    if not outcome.passed:
        runtime._record(
            "ExecutionGuardViolation",
            {
                "commandId": command_id,
                "kind": kind,
                "reason": outcome.reason,
                "violations": list(outcome.violations),
                "changedPaths": list(outcome.changed_paths),
                "quarantined": outcome.quarantined,
                "evidencePath": outcome.evidence_path,
            },
            now_text,
        )
        return (
            HarnessResult(
                status="REJECTED",
                reason=f"managed turn rejected: {outcome.reason}",
                observed_at=now_text,
            ),
            True,
        )
    runtime._record(
        "ExecutionGuardPassed",
        {
            "commandId": command_id,
            "kind": kind,
            "harness": session.profile.harness,
            "writeMode": session.profile.write_mode,
            "allowedWritePaths": list(write_policy.allowed_write_paths),
            "deniedPaths": list(write_policy.denied_paths),
            "changedPaths": list(outcome.changed_paths),
            "evidencePath": outcome.evidence_path,
        },
        now_text,
    )
    if harness_error is not None:
        return (
            HarnessResult(
                status="UNKNOWN" if kind == REWORK else "REJECTED",
                reason=f"harness error: {harness_error}",
                observed_at=now_text,
            ),
            True,
        )
    cancellation_marker = (
        runtime.store.get_meta(NATIVE_CANCEL_REQUESTED_KEY, "") or ""
    )
    cancellation_requested = bool(run_id) and cancellation_marker == run_id
    if cancellation_requested:
        harness_status = result.status
        native_ref = result.native_ref
        harness_reason = result.reason
        if result.status == "APPLIED":
            # Defence in depth: a cancellation requested for the active
            # run must never surface as an APPLIED original turn even if
            # a harness fails to mark its interrupted result.
            result = HarnessResult(
                status="REJECTED",
                native_ref=result.native_ref,
                reason="turn interrupted by native cancellation",
                observed_at=result.observed_at or now_text,
            )
        runtime._record(
            "NativeTurnInterrupted",
            {
                "commandId": command_id,
                "kind": kind,
                "runId": run_id,
                "harnessStatus": harness_status,
                "nativeRef": native_ref,
                "harnessReason": harness_reason,
                "receiptStatus": result.status,
            },
            now_text,
        )
    return result, True


def invoke_harness(
    runtime: NodeRuntime,
    *,
    command: dict[str, Any],
    claim: dict[str, Any],
    workspace: Any,
    prompt: str | None,
    write_policy: WritePolicy | None = None,
) -> HarnessResult:
    """Call ``harness.execute``, keeping compatibility with legacy fakes.

    Production adapters receive the exact bounded prompt. A legacy test
    harness whose ``execute`` signature does not accept ``prompt`` still
    runs under the same context manifest and guard boundary.
    """

    execute = runtime.harness.execute
    accepts_prompt = True
    try:
        parameters = inspect.signature(execute).parameters
    except (TypeError, ValueError):
        parameters = None
    if parameters is not None:
        accepts_prompt = "prompt" in parameters or any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in parameters.values()
        )
    if not accepts_prompt:
        return execute(
            command=command,
            claim=claim,
            workspace=workspace,
        )
    # Only explicit opt-ins get the guard's immutable policy. Legacy **kwargs
    # adapters may forward every key to their vendor transport.
    options = {}
    policy_arg = parameters.get("write_policy") if parameters else None
    if policy_arg and policy_arg.kind in (
        inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD,
    ):
        options["write_policy"] = write_policy
    return execute(
        command=command,
        claim=claim,
        workspace=workspace,
        prompt=prompt,
        **options,
    )
