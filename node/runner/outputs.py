"""Mirror once on acceptance. Report only verified metadata, independently of the lease."""
from __future__ import annotations

import json
from typing import Any

from node.adapters.sync.http import CoordinatorHttpError
from node.output_export import (
    OutputExportError, OutputQuarantined, OutputSnapshotMismatch, export_accepted_outputs,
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
    if isinstance(error, OutputExportError):
        return "FAILED", "OUTPUT_INVALID"
    return "FAILED", "EXPORT_FAILED"


def mirror(runner: Any, task: dict[str, Any], run_id: str) -> tuple[str, dict[str, Any]]:
    """Only enum reasons, hashes and counts cross the machine boundary."""
    receipt = {"taskId": task["taskId"], "projectId": task["projectId"]}
    try:
        workspace = runner.store.get_workspace(run_id)
        if runner.output_dir is None:
            status, reason = "SKIPPED", "NOT_CONFIGURED"
        elif workspace is None:
            status, reason = "SKIPPED", "WORKSPACE_MISSING"
        else:
            result = export_accepted_outputs(
                workspace_manager=runner.workspace_manager, workspace=workspace,
                output_dir=runner.output_dir, task=task, run_id=run_id,
                session_index=runner.output_session_index,
                verified_digest=_verified_digest(runner, task, run_id),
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
    except Exception as error:
        status, reason = _failure(error)
        logger.warning("accepted output for %s: %s (%s)", task["taskId"], reason, type(error).__name__)
    receipt.update(status=status, reasonCode=reason)
    action = {"EXPORTED": "output-exported", "SKIPPED": "output-export-skipped",
              "FAILED": "output-export-failed"}[status]
    return action, receipt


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
