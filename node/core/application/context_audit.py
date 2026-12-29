"""Verify manifest publication and record bounded local audit evidence."""

from __future__ import annotations

from typing import Any, Mapping, TYPE_CHECKING

from node.core.application.context import ContextAssembly

if TYPE_CHECKING:
    from .runtime import NodeRuntime


def context_manifest_idempotency_key(
    run_id: str,
    command_id: str | None,
    digest: str,
) -> str:
    """Deterministic E3 idempotency key for a built ContextManifest.

    The manifest digest excludes wall-clock ``createdAt``, so a retry that
    rebuilds the same semantic manifest with a new timestamp replays the
    original audit row instead of creating a duplicate or tripping KEY_REUSED.
    """

    return f"manifest:{run_id}:{command_id or 'none'}:{digest}"


def _validate_context_manifest_audit_response(
    response: Any,
    *,
    run_id: str,
    command_id: str,
    digest: str,
    task_id: str | None = None,
    p0_digest: str | None = None,
    goal_version: str | None = None,
) -> dict[str, Any]:
    """Check a coordinator E3 response before treating the audit as stored."""

    if not isinstance(response, Mapping):
        raise ValueError(
            "coordinator context manifest audit response must be an object"
        )
    manifest_id = response.get("manifestId")
    if not isinstance(manifest_id, str) or not manifest_id.strip():
        raise ValueError(
            "coordinator context manifest audit response is missing manifestId"
        )
    response_digest = response.get("manifestDigest")
    if response_digest is not None and response_digest != digest:
        raise ValueError(
            "coordinator manifestDigest does not match the local "
            "ContextManifest digest"
        )
    response_run = response.get("runId")
    if response_run is not None and response_run != run_id:
        raise ValueError(
            "coordinator runId does not match the published ContextManifest"
        )
    response_command = response.get("commandId")
    if response_command is not None and response_command != command_id:
        raise ValueError(
            "coordinator commandId does not match the published "
            "ContextManifest"
        )
    response_task = response.get("taskId")
    if (
        task_id is not None
        and response_task is not None
        and response_task != task_id
    ):
        raise ValueError(
            "coordinator taskId does not match the published ContextManifest"
        )
    response_p0 = response.get("p0Digest")
    if (
        p0_digest is not None
        and response_p0 is not None
        and response_p0 != p0_digest
    ):
        raise ValueError(
            "coordinator p0Digest does not match the local ContextManifest"
        )
    response_goal = response.get("goalVersion")
    if (
        goal_version is not None
        and response_goal is not None
        and response_goal != goal_version
    ):
        raise ValueError(
            "coordinator goalVersion does not match the published "
            "ContextManifest"
        )
    return dict(response)


def write_context_manifest_evidence(
    runtime: NodeRuntime,
    workspace: Any,
    command_id: str,
    kind: str,
    assembly: ContextAssembly,
    *,
    prompt: str | None = None,
    decision_reason_present: bool = False,
    decision_reason_length: int = 0,
    annotations_present: bool = False,
    annotations_count: int = 0,
    annotations_body_chars: int = 0,
    prompt_redacted: bool | None = None,
) -> str | None:
    if runtime.workspace_manager is None:
        return None
    payload = {
        "commandId": command_id,
        "kind": kind,
        "manifest": assembly.manifest,
        "manifestDigest": assembly.manifest_digest,
        "p0Digest": assembly.p0_digest,
        "promptDigest": assembly.prompt_digest,
        # The evidence copy never contains the reviewer reason body; when
        # a reason was delivered, the guidance body is redacted and only
        # presence/length metadata is retained. promptDigest still covers
        # the actual prompt sent to the harness.
        "prompt": assembly.prompt if prompt is None else prompt,
        "promptRedacted": bool(
            decision_reason_present
            if prompt_redacted is None
            else prompt_redacted
        ),
        "decisionReasonPresent": bool(decision_reason_present),
        "decisionReasonLength": int(decision_reason_length),
        "budgetTokens": assembly.budget_tokens,
        "p0Tokens": assembly.p0_tokens,
        "tokenEstimate": assembly.token_estimate,
        "omittedEntries": list(assembly.omitted),
        "summarySources": list(assembly.summary_sources),
    }
    if annotations_present:
        payload.update(
            {
                "annotationsPresent": True,
                "annotationsCount": int(annotations_count),
                "annotationsBodyChars": int(annotations_body_chars),
            }
        )
    try:
        path = runtime.workspace_manager.record_evidence(
            workspace,
            f"context-{command_id}",
            payload,
        )
        return str(path)
    except Exception:
        return None


def write_context_blocked_evidence(
    runtime: NodeRuntime,
    workspace: Any,
    command_id: str,
    kind: str,
    assembly: ContextAssembly,
) -> str | None:
    if runtime.workspace_manager is None:
        return None
    payload = {
        "commandId": command_id,
        "kind": kind,
        "phase": "blocked",
        "blocked": True,
        "reason": assembly.block_reason,
        "p0Digest": assembly.p0_digest,
        "requiredTokens": assembly.required_tokens,
        "budgetTokens": assembly.budget_tokens,
        "p0Tokens": assembly.p0_tokens,
        "included": [
            {
                "kind": item.kind,
                "ref": item.ref,
                "digest": item.content_digest,
            }
            for item in assembly.included
        ],
    }
    try:
        path = runtime.workspace_manager.record_evidence(
            workspace,
            f"context-blocked-{command_id}",
            payload,
        )
        return str(path)
    except Exception:
        return None


def write_context_audit_failure_evidence(
    runtime: NodeRuntime,
    workspace: Any,
    command_id: str,
    payload: dict[str, Any],
) -> str | None:
    if runtime.workspace_manager is None:
        return None
    try:
        path = runtime.workspace_manager.record_evidence(
            workspace,
            f"context-audit-failed-{command_id}",
            payload,
        )
        return str(path)
    except Exception:
        return None
