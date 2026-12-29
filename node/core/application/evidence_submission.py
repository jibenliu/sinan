"""Submit verified evidence and its cached workspace preview."""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence, TYPE_CHECKING

from node.core.application.verifier import AssertionSpec

from .approval_previews import load_cached_preview, save_cached_preview
from .command_policy import _iso

if TYPE_CHECKING:
    from .runtime import NodeRuntime


def submit_bundle(
    runtime: NodeRuntime,
    *,
    plan_ref: str,
    bundle_ref: str,
    assertion_results: list[dict[str, Any]],
    artifact_ref: str,
    idempotency_key: str,
) -> dict[str, Any]:
    if runtime.workspace_manager is None:
        raise RuntimeError("workspace manager is not configured")
    lease = runtime.store.get_current_lease()
    if not lease:
        raise RuntimeError("no active lease")
    workspace = runtime.store.get_workspace(lease["runId"])
    if workspace is None:
        raise RuntimeError("workspace is not prepared for the active run")
    task = runtime.coordinator.get_task(lease["taskId"])
    now_text = _iso(runtime.clock())
    goal = task.get("goal") if isinstance(task, Mapping) else None
    preview_result = load_cached_preview(runtime, "e2", idempotency_key)
    if preview_result is None:
        preview_result = runtime._build_workspace_preview(
            task_id=str(lease["taskId"]),
            run_id=str(lease["runId"]),
            workspace=workspace,
            goal=goal,
            now_text=now_text,
        )
        if preview_result is not None:
            save_cached_preview(
                runtime,
                "e2",
                idempotency_key,
                preview_result,
            )
    if preview_result is not None:
        workspace_rev = preview_result.workspace_rev
        workspace_preview = preview_result.preview
    else:
        workspace_rev = runtime.workspace_manager.observe_revision(workspace)
        workspace_preview = None
    return runtime.coordinator.submit_bundle(
        lease["runId"],
        workspace_rev=workspace_rev,
        goal_version=task["goalVersion"],
        plan_ref=plan_ref,
        bundle_ref=bundle_ref,
        assertion_results=assertion_results,
        artifact_ref=artifact_ref,
        idempotency_key=idempotency_key,
        workspace_preview=workspace_preview,
    )


def verify_and_submit_bundle(
    runtime: NodeRuntime,
    *,
    assertions: list[AssertionSpec] | list[dict[str, Any]],
    plan_ref: str,
    bundle_ref: str,
    artifact_ref: str,
    idempotency_key: str,
    counterfactual_mutation: Callable[[Any], None] | None = None,
    goal_materials: Sequence[str] | None = None,
) -> dict[str, Any]:
    if runtime.verifier is None:
        raise RuntimeError("verifier is not configured")
    lease = runtime.store.get_current_lease()
    if not lease:
        raise RuntimeError("no active lease")
    workspace = runtime.store.get_workspace(lease["runId"])
    if workspace is None:
        raise RuntimeError("workspace is not prepared for the active run")
    report = runtime.verifier.verify(
        workspace,
        assertions,
        goal_materials=goal_materials,
    )
    counterfactual = None
    if counterfactual_mutation is not None:
        counterfactual = runtime.verifier.counterfactual_check(
            workspace,
            assertions,
            counterfactual_mutation,
        )
        if not counterfactual.triggered:
            return {
                "report": report.to_dict(),
                "bundle": None,
                "counterfactual": counterfactual.to_dict(),
                "verifierUsable": False,
            }
    bundle = runtime.submit_bundle(
        plan_ref=plan_ref,
        bundle_ref=bundle_ref,
        assertion_results=report.to_bundle_assertions(),
        artifact_ref=artifact_ref,
        idempotency_key=idempotency_key,
    )
    result: dict[str, Any] = {
        "report": report.to_dict(),
        "bundle": bundle,
    }
    if counterfactual is not None:
        result["counterfactual"] = counterfactual.to_dict()
    return result
