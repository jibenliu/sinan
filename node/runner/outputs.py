"""Mirror once on acceptance. Report only verified metadata, independently of the lease."""
from __future__ import annotations

import json
from typing import Any

from node.adapters.sync.http import CoordinatorHttpError
from node.output_export import (
    OutputExportError, OutputQuarantined, OutputSnapshotMismatch, export_accepted_outputs,
)
from node.source_apply import (
    SourceApplyConflict, SourceApplyError, apply_accepted_outputs,
)
from node.workspace import WorkspaceModifiedAfterSeal, WorkspaceNotFound, WorkspaceQuarantined
from .common import logger

_MAX_REPORT_ATTEMPTS = 12


def _verified_digest(runner: Any, task: dict[str, Any], run_id: str) -> str | None:
    if task.get("acceptanceMode") is not None:
        # Independent acceptance carries the authoritative binding in Q1.
        return None
    final = next((item for item in task.get("approvals", ())
                  if item.get("runId") == run_id and item.get("kind") == "FINAL"
                  and item.get("state") == "DECIDED" and item.get("choice") == "ACCEPT"), None)
    bundle = (final or {}).get("boundFacts", {}).get("bundleId")
    digest = runner.store.get_meta(f"output-candidate:{run_id}:{bundle}") if bundle else None
    if not digest:
        raise OutputSnapshotMismatch("verified candidate fingerprint unavailable")
    return digest


def _failure(error: Exception) -> tuple[str, str]:
    if isinstance(error, (OutputQuarantined, WorkspaceQuarantined)):
        return "SKIPPED", "QUARANTINED"
    if isinstance(error, WorkspaceNotFound):
        return "SKIPPED", "WORKSPACE_MISSING"
    if isinstance(error, (WorkspaceModifiedAfterSeal, OutputSnapshotMismatch)):
        return "FAILED", "SNAPSHOT_MISMATCH"
    if isinstance(error, PermissionError) or isinstance(error.__cause__, PermissionError):
        return "FAILED", "PERMISSION_DENIED"
    if isinstance(error, SourceApplyConflict):
        return "FAILED", "APPLY_CONFLICT"
    if isinstance(error, SourceApplyError):
        return "FAILED", "APPLY_FAILED"
    if isinstance(error, OutputExportError):
        return "FAILED", "OUTPUT_INVALID"
    return "FAILED", "EXPORT_FAILED"


def _source_apply_report(
    task: dict[str, Any],
    attempt: int,
    *,
    result: dict[str, Any] | None = None,
    error: Exception | None = None,
) -> dict[str, Any]:
    """Build only enum, count and bounded relative path facts."""
    report: dict[str, Any] = {
        "taskId": task["taskId"],
        "projectId": task["projectId"],
        "attempt": attempt,
        "conflictCount": 0,
        "conflictPaths": [],
    }
    if error is not None:
        report["status"] = "FAILED"
        if isinstance(error, SourceApplyConflict):
            paths = list(error.paths)
            report.update(
                reasonCode="APPLY_CONFLICT",
                conflictCount=max(error.total, len(paths)),
                conflictPaths=paths,
            )
        else:
            report["reasonCode"] = "APPLY_FAILED"
        return report
    reason = (result or {}).get("reasonCode")
    if reason in {"APPLIED", "ALREADY_APPLIED"}:
        report.update(status="APPLIED", reasonCode="APPLIED")
    else:
        report.update(status="SKIPPED", reasonCode="NO_CHANGES")
    return report


def mirror(
    runner: Any, task: dict[str, Any], run_id: str,
) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
    """Preserve the accepted mirror first, then try the optional project apply."""
    receipt = {"taskId": task["taskId"], "projectId": task["projectId"]}
    source_apply: dict[str, Any] | None = None
    try:
        workspace = runner.store.get_workspace(run_id)
        if runner.output_dir is None:
            status, reason = "SKIPPED", "NOT_CONFIGURED"
        elif workspace is None:
            status, reason = "SKIPPED", "WORKSPACE_MISSING"
        else:
            verified_digest = _verified_digest(runner, task, run_id)
            result = export_accepted_outputs(
                workspace_manager=runner.workspace_manager, workspace=workspace,
                output_dir=runner.output_dir, task=task, run_id=run_id,
                session_index=runner.output_session_index,
                verified_digest=verified_digest,
            )
            receipt.update(
                fileCount=len(result["files"]), deletedCount=len(result["deleted"]),
                manifestDigest=result["manifestDigest"], baselineDigest=result["baselineDigest"],
            )
            if result["reasonCode"] == "NO_CHANGES":
                status, reason = "SKIPPED", "NO_CHANGES"
            else:
                receipt["markerDigest"] = result["markerDigest"]
                status, reason = "EXPORTED", "EXPORTED"
                if getattr(runner, "apply_to_source", False):
                    try:
                        apply_result = apply_accepted_outputs(
                            workspace_manager=runner.workspace_manager,
                            workspace=workspace,
                            task=task,
                            run_id=run_id,
                            verified_digest=verified_digest,
                            exclude_names=runner.workspace_manager.default_exclude,
                        )
                        source_apply = _source_apply_report(
                            task, 0, result=apply_result
                        )
                        if apply_result["reasonCode"] in {
                            "APPLIED", "ALREADY_APPLIED",
                        }:
                            receipt["appliedToSource"] = True
                    except Exception as error:
                        # The accepted mirror was already preserved. A project
                        # conflict is separate state and never discards it.
                        source_apply = _source_apply_report(
                            task, 0, error=error
                        )
                        logger.warning(
                            "apply accepted output for %s: %s (%s)",
                            task["taskId"],
                            source_apply["reasonCode"],
                            type(error).__name__,
                        )
    except Exception as error:
        status, reason = _failure(error)
        logger.warning("accepted output for %s: %s (%s)", task["taskId"], reason, type(error).__name__)
    receipt.update(status=status, reasonCode=reason)
    action = {"EXPORTED": "output-exported", "SKIPPED": "output-export-skipped",
              "FAILED": "output-export-failed"}[status]
    return action, receipt, source_apply


def retry_output_apply(
    runner: Any, task: dict[str, Any], run_id: str, attempt: int,
) -> tuple[bool, dict[str, Any]]:
    """Retry only the project apply of an already preserved mirror."""
    try:
        workspace = runner.store.get_workspace(run_id)
        if workspace is None:
            raise SourceApplyError("accepted workspace is missing")
        result = apply_accepted_outputs(
            workspace_manager=runner.workspace_manager,
            workspace=workspace,
            task=task,
            run_id=run_id,
            verified_digest=_verified_digest(runner, task, run_id),
            exclude_names=runner.workspace_manager.default_exclude,
        )
        report = _source_apply_report(task, attempt, result=result)
        applied = result["reasonCode"] in {"APPLIED", "ALREADY_APPLIED", "NO_CHANGES"}
        return applied, report
    except Exception as error:
        logger.warning(
            "retry apply accepted output for %s: %s",
            task.get("taskId"),
            type(error).__name__,
        )
        return False, _source_apply_report(task, attempt, error=error)


def _send(runner: Any, row: dict[str, Any]) -> bool:
    payload = json.loads(row["payload_json"])
    run_id = row["run_id"]
    saved = None
    if row["attempts"]:
        task = runner.coordinator.read_output_task(payload["taskId"])
        if (task.get("phase") != "DONE" or task.get("currentRunId") != run_id
                or task.get("projectId") != payload["projectId"]
                or task.get("currentRunNodeId") != runner.node_id):
            return False
        saved = task.get("outputReceipt")
    if saved is None:
        # The last reservation may have been interrupted by a process exit.
        if row["attempts"] >= _MAX_REPORT_ATTEMPTS:
            return False
        saved = runner.coordinator.report_output_receipt(runner.node_id, run_id, payload)
    expected = {**payload, "nodeId": runner.node_id, "runId": run_id}
    return all(saved.get(key) == value for key, value in expected.items())


def flush_one(runner: Any) -> None:
    """One bounded delivery per tick. Never re-export on missing acknowledgement."""
    if not callable(getattr(runner.coordinator, "report_output_receipt", None)):
        return
    row = runner.store.claim_output_receipt(runner.node_id, runner.clock().timestamp())
    if not row:
        return
    try:
        ok = _send(runner, row)
    except Exception as error:
        transient = (not isinstance(error, CoordinatorHttpError)
                     or error.status in {0, 408, 429} or error.status >= 500)
        if transient and row["attempts"] + 1 < _MAX_REPORT_ATTEMPTS:
            if not row["attempts"]:
                logger.warning("output receipt pending for %s (%s)", row["run_id"], type(error).__name__)
            return
        ok = False
    runner.store.finish_output_receipt(row, acknowledged=ok)
    if not ok:
        logger.warning("output receipt parked for %s; check the worker store", row["run_id"])


def _send_source_apply(runner: Any, row: dict[str, Any]) -> bool:
    payload = json.loads(row["payload_json"])
    run_id, attempt = row["run_id"], row["attempt"]
    if row["attempts"]:
        task = runner.coordinator.read_output_task(payload["taskId"])
        if (task.get("phase") != "DONE" or task.get("currentRunId") != run_id
                or task.get("projectId") != payload["projectId"]
                or task.get("currentRunNodeId") != runner.node_id):
            return False
        saved = task.get("outputApply")
        if isinstance(saved, dict) and saved.get("runId") == run_id:
            saved_attempt = saved.get("attempt")
            if isinstance(saved_attempt, int) and saved_attempt > attempt:
                return True
            if saved_attempt == attempt:
                expected = {**payload, "nodeId": runner.node_id, "runId": run_id}
                return all(saved.get(key) == value for key, value in expected.items())
    saved = runner.coordinator.report_output_apply(runner.node_id, run_id, payload)
    if (isinstance(saved, dict) and isinstance(saved.get("attempt"), int)
            and saved["attempt"] > attempt):
        return True
    expected = {**payload, "nodeId": runner.node_id, "runId": run_id}
    return all(saved.get(key) == value for key, value in expected.items())


def flush_source_apply(runner: Any) -> None:
    """One bounded source-apply report per tick; never re-run the apply."""
    if not callable(getattr(runner.coordinator, "report_output_apply", None)):
        return
    row = runner.store.claim_source_apply_report(
        runner.node_id, runner.clock().timestamp()
    )
    if not row:
        return
    try:
        ok = _send_source_apply(runner, row)
    except Exception as error:
        transient = (not isinstance(error, CoordinatorHttpError)
                     or error.status in {0, 408, 429} or error.status >= 500)
        if transient and row["attempts"] + 1 < _MAX_REPORT_ATTEMPTS:
            if not row["attempts"]:
                logger.warning(
                    "source apply report pending for %s (%s)",
                    row["run_id"],
                    type(error).__name__,
                )
            return
        ok = False
    runner.store.finish_source_apply_report(row, acknowledged=ok)
    if not ok:
        logger.warning(
            "source apply report parked for %s; check the worker store",
            row["run_id"],
        )
