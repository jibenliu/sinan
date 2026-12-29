"""Bind previews and approval snapshots to the local workspace."""

from __future__ import annotations

import json
from typing import Any, Mapping, TYPE_CHECKING

from node.core.application.preview import (
    WorkspacePreviewResult,
    build_workspace_preview,
)

from .command_policy import _approval_snapshot_key, _preview_cache_key

if TYPE_CHECKING:
    from .runtime import NodeRuntime


def load_cached_preview(
    runtime: NodeRuntime,
    scope: str,
    idempotency_key: str,
) -> WorkspacePreviewResult | None:
    raw = runtime.store.get_meta(
        _preview_cache_key(scope, idempotency_key)
    )
    if not raw:
        return None
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return None
        preview = payload.get("preview")
        workspace_rev = payload.get("workspaceRev")
        content_digest = payload.get("contentDigest")
        baseline_digest = payload.get("baselineDigest")
        if (
            not isinstance(preview, dict)
            or not isinstance(workspace_rev, str)
            or not workspace_rev
            or not isinstance(content_digest, str)
            or not content_digest
            or (
                baseline_digest is not None
                and not isinstance(baseline_digest, str)
            )
        ):
            return None
        return WorkspacePreviewResult(
            preview=preview,
            workspace_rev=workspace_rev,
            baseline_digest=baseline_digest,
            content_digest=content_digest,
        )
    except Exception:
        return None


def save_cached_preview(
    runtime: NodeRuntime,
    scope: str,
    idempotency_key: str,
    result: WorkspacePreviewResult,
) -> None:
    payload = {
        "preview": result.preview,
        "workspaceRev": result.workspace_rev,
        "baselineDigest": result.baseline_digest,
        "contentDigest": result.content_digest,
        "previewDigest": result.preview.get("previewDigest"),
    }
    try:
        runtime.store.set_meta(
            _preview_cache_key(scope, idempotency_key),
            json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
            ),
        )
    except Exception:
        return


def save_approval_snapshot(
    runtime: NodeRuntime,
    *,
    approval_id: str,
    run_id: str,
    task_id: str,
    workspace_rev: str,
    preview_result: WorkspacePreviewResult | None,
    workspace: Any,
) -> None:
    """Persist the A1 workspace fingerprint used for the A4 recheck."""

    content_digest: str | None = None
    baseline_digest: str | None = None
    preview_digest: str | None = None
    if preview_result is not None:
        content_digest = preview_result.content_digest
        baseline_digest = preview_result.baseline_digest
        preview_digest = preview_result.preview.get("previewDigest")
    elif runtime.workspace_manager is not None and workspace is not None:
        try:
            snapshot = runtime.workspace_manager.snapshot(workspace)
            content_digest = snapshot.get("manifestDigest")
            baseline_digest = snapshot.get("baselineDigest")
        except Exception:
            content_digest = None
            baseline_digest = None
    payload = {
        "approvalId": approval_id,
        "runId": run_id,
        "taskId": task_id,
        "workspaceRev": workspace_rev,
        "baselineDigest": baseline_digest,
        "contentDigest": content_digest,
        "previewDigest": preview_digest,
    }
    runtime.store.set_meta(
        _approval_snapshot_key(approval_id),
        json.dumps(payload, sort_keys=True, separators=(",", ":")),
    )


def approval_workspace_mismatch(
    runtime: NodeRuntime,
    *,
    approval: Mapping[str, Any],
    binding: Mapping[str, Any],
    workspace: Any,
    observed: str,
    now_text: str,
) -> dict[str, Any] | None:
    """Recheck the A1 preview baseline before A4 consumption.

    ``workspaceRev`` is coarse (W0 vs W1), so a workspace edited after A1
    can remain W1 while differing from the reviewed preview. Compare the
    full content digest persisted at A1 and, when a preview was bound,
    rebuild the deterministic preview digest from the current workspace.
    """

    if runtime.workspace_manager is None:
        return None
    approval_id = str(binding.get("approvalId") or "")
    try:
        snapshot = runtime.workspace_manager.snapshot(workspace)
    except Exception as error:
        return {
            "reason": f"workspace baseline recheck failed: {error}",
        }
    mismatch: dict[str, Any] = {}
    current_content = snapshot.get("manifestDigest")
    current_baseline = snapshot.get("baselineDigest")
    bound_facts = approval.get("boundFacts")
    bound_preview = (
        bound_facts.get("preview")
        if isinstance(bound_facts, Mapping)
        else None
    )
    content_changed = False
    baseline_changed = False
    expected_preview_digest: str | None = None
    if isinstance(bound_preview, Mapping):
        expected_preview_digest = bound_preview.get("previewDigest")
        expected_baseline = bound_preview.get("baselineDigest")
        if (
            isinstance(expected_baseline, str)
            and expected_baseline
            and current_baseline
            and expected_baseline != current_baseline
        ):
            baseline_changed = True
            mismatch["reason"] = (
                "workspace baseline changed after approval preview"
            )
            mismatch["expectedBaselineDigest"] = expected_baseline
            mismatch["observedBaselineDigest"] = current_baseline
    expected_meta: Mapping[str, Any] | None = None
    raw_meta = runtime.store.get_meta(
        _approval_snapshot_key(approval_id)
    )
    if raw_meta:
        try:
            loaded = json.loads(raw_meta)
            if isinstance(loaded, Mapping):
                expected_meta = loaded
        except Exception:
            expected_meta = None
    if expected_meta is not None:
        expected_content = expected_meta.get("contentDigest")
        if (
            isinstance(expected_content, str)
            and expected_content
            and current_content
            and expected_content != current_content
        ):
            content_changed = True
            mismatch["reason"] = mismatch.get("reason") or (
                "workspace content changed after approval preview"
            )
            mismatch["expectedContentDigest"] = expected_content
            mismatch["observedContentDigest"] = current_content
        expected_baseline = expected_meta.get("baselineDigest")
        if (
            isinstance(expected_baseline, str)
            and expected_baseline
            and current_baseline
            and expected_baseline != current_baseline
        ):
            baseline_changed = True
            mismatch["reason"] = mismatch.get("reason") or (
                "workspace baseline changed after approval preview"
            )
            mismatch["expectedBaselineDigest"] = expected_baseline
            mismatch["observedBaselineDigest"] = current_baseline
    if expected_preview_digest:
        observed_preview_digest: str | None = None
        goal = None
        try:
            task = runtime.coordinator.get_task(str(binding["taskId"]))
            if isinstance(task, Mapping):
                goal = task.get("goal")
        except Exception:
            goal = None
        try:
            current_preview = build_workspace_preview(
                workspace=workspace,
                workspace_manager=runtime.workspace_manager,
                goal=goal if isinstance(goal, Mapping) else None,
                generated_at=now_text,
            ).preview
            observed_preview_digest = current_preview.get(
                "previewDigest"
            )
        except Exception as error:
            mismatch["reason"] = mismatch.get("reason") or (
                f"workspace preview recheck failed: {error}"
            )
            mismatch["expectedPreviewDigest"] = expected_preview_digest
        else:
            if observed_preview_digest != expected_preview_digest:
                mismatch["reason"] = mismatch.get("reason") or (
                    "workspace preview changed after approval preview"
                )
                mismatch["expectedPreviewDigest"] = expected_preview_digest
                if observed_preview_digest:
                    mismatch["observedPreviewDigest"] = (
                        observed_preview_digest
                    )
    if not mismatch:
        return None
    mismatch["expectedWorkspaceRev"] = binding.get("workspaceRev")
    mismatch["observedWorkspaceRev"] = observed
    return mismatch
