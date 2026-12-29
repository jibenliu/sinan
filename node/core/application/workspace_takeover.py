"""Prepare, export and import versioned workspace handoffs."""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from typing import Any, Mapping, TYPE_CHECKING

from node.core.application.context import manifest_digest
from node.core.ports.workspace import TAKEOVER_BUNDLE_FORMAT

if TYPE_CHECKING:
    from .runtime import NodeRuntime


def prepare_takeover_workspace(
    runtime: NodeRuntime,
    *,
    command: dict[str, Any],
    claim: dict[str, Any],
    takeover_from: Any,
    now_text: str,
) -> tuple[Any | None, str | None]:
    """Fork the prior run's workspace for a takeover START_RUN.

    Failure is fail-closed: the runtime records
    ``WorkspaceTakeoverFailed`` and returns a clear reason so the caller
    submits a ``REJECTED`` START_RUN receipt. It never falls back to a
    fresh source copy and never invokes the harness without a forked
    workspace.
    """

    from_run: Any = takeover_from

    def fail(reason: str) -> tuple[None, str]:
        runtime._record(
            "WorkspaceTakeoverFailed",
            {
                "commandId": command.get("commandId"),
                "taskId": claim.get("taskId"),
                "runId": claim.get("runId"),
                "epoch": claim.get("epoch"),
                "fromRunId": from_run if isinstance(from_run, str) else None,
                "reason": reason,
                "error": reason,
            },
            now_text,
        )
        return None, reason

    if not isinstance(takeover_from, str) or not takeover_from.strip():
        return fail(
            "takeover workspace fork failed: invalid takeoverFromRunId; "
            "refusing fresh source fallback"
        )
    from_run = takeover_from.strip()
    if runtime.workspace_manager is None:
        return fail(
            f"takeover workspace fork failed for run {from_run}: workspace "
            "manager is not configured; refusing fresh source fallback"
        )
    try:
        prior = runtime.store.get_workspace(from_run)
    except Exception as error:
        return fail(
            f"takeover workspace fork failed for run {from_run}: prior "
            f"workspace lookup failed: {error}; refusing fresh source "
            "fallback"
        )
    if prior is None:
        return fail(
            f"takeover workspace fork failed for run {from_run}: prior "
            "workspace is missing on this node; refusing fresh source "
            "fallback"
        )
    fork = getattr(runtime.workspace_manager, "fork_candidate", None)
    if not callable(fork):
        fork = getattr(runtime.workspace_manager, "fork", None)
    if not callable(fork):
        return fail(
            f"takeover workspace fork failed for run {from_run}: workspace "
            "manager does not support workspace fork; refusing fresh source "
            "fallback"
        )
    try:
        workspace = fork(prior, from_run_id=from_run)
    except Exception as error:
        return fail(
            f"takeover workspace fork failed for run {from_run}: {error}; "
            "refusing fresh source fallback"
        )
    try:
        runtime.store.save_workspace(
            claim["taskId"],
            claim["runId"],
            workspace,
            now=now_text,
        )
    except Exception as error:
        return fail(
            f"takeover workspace fork failed for run {from_run}: could not "
            f"persist forked workspace: {error}; refusing fresh source "
            "fallback"
        )
    manifest_digest = None
    try:
        snapshot = runtime.workspace_manager.snapshot(workspace)
        if isinstance(snapshot, Mapping):
            manifest_digest = snapshot.get("manifestDigest")
    except Exception:
        manifest_digest = None
    runtime._record(
        "WorkspaceTakeoverPrepared",
        {
            "commandId": command.get("commandId"),
            "taskId": claim.get("taskId"),
            "runId": claim.get("runId"),
            "epoch": claim.get("epoch"),
            "fromRunId": from_run,
            "fromWorkspaceId": getattr(prior, "workspace_id", None),
            "workspaceId": workspace.workspace_id,
            "workspaceRev": workspace.workspace_rev,
            "baselineDigest": workspace.baseline_digest,
            "manifestDigest": manifest_digest,
        },
        now_text,
    )
    return workspace, None


def handle_export_workspace(
    runtime: NodeRuntime,
    command: dict[str, Any],
    now_text: str,
) -> dict[str, Any] | None:
    """Claim EXPORT_WORKSPACE (lease-less), export/upload, send D4 receipt.

    The export command is a workspace relay, not an approval, control or
    harness turn: it never acquires/releases a lease, never starts a
    managed turn and never changes task phase. On success the bundle is
    uploaded and an APPLIED record-only receipt is submitted; any failure
    records ``WorkspaceExportFailed`` and submits REJECTED so the
    coordinator fails closed (takeover FAILED, task BLOCKED, no START_RUN).
    Events contain only digest/size/count metadata, never archive bytes.
    """

    payload = command.get("payload")
    if not isinstance(payload, Mapping):
        payload = {}
    takeover_id = payload.get("takeoverId")
    payload_run_id = payload.get("runId")
    expected_epoch = None
    raw_epoch = payload.get("epoch")
    if isinstance(raw_epoch, bool):
        raw_epoch = None
    if isinstance(raw_epoch, int):
        expected_epoch = raw_epoch
    elif isinstance(raw_epoch, str) and raw_epoch.strip().isdigit():
        expected_epoch = int(raw_epoch.strip())
    claim = runtime._claim(
        command,
        now_text,
        event_type="CommandClaimed",
        update_lease=False,
        expected_epoch=expected_epoch,
    )
    if claim is None:
        return None
    task_id = claim.get("taskId")
    claim_run_id = claim.get("runId")
    claim_epoch = claim.get("epoch")
    from_run_id = (
        claim_run_id
        if isinstance(claim_run_id, str) and claim_run_id
        else payload_run_id
    )
    if not isinstance(from_run_id, str) or not from_run_id:
        from_run_id = None

    def fail(stage: str, detail: str) -> dict[str, Any]:
        reason = (
            "workspace export failed for takeover "
            f"{takeover_id if isinstance(takeover_id, str) else '?'} "
            f"(run {from_run_id or '?'}): {detail}; refusing fresh "
            "source fallback"
        )
        runtime._record(
            "WorkspaceExportFailed",
            {
                "commandId": command.get("commandId"),
                "taskId": task_id,
                "runId": from_run_id,
                "epoch": claim_epoch,
                "fromRunId": from_run_id,
                "takeoverId": (
                    takeover_id
                    if isinstance(takeover_id, str)
                    else None
                ),
                "stage": stage,
                "reason": reason,
                "error": reason,
            },
            now_text,
        )
        submit_export_receipt(
            runtime,
            command,
            claim,
            status="REJECTED",
            reason=reason,
            now_text=now_text,
        )
        return {"claimed": command["commandId"], "executed": None}

    if not isinstance(takeover_id, str) or not takeover_id.strip():
        return fail("validate", "takeoverId is missing or invalid")
    takeover_id = takeover_id.strip()
    if from_run_id is None:
        return fail("validate", "runId is missing or invalid")
    if (
        isinstance(payload_run_id, str)
        and isinstance(claim_run_id, str)
        and payload_run_id
        and claim_run_id
        and payload_run_id != claim_run_id
    ):
        return fail(
            "validate",
            "payload runId does not match the claim runId",
        )
    if runtime.workspace_manager is None:
        return fail("workspace", "workspace manager is not configured")
    try:
        prior = runtime.store.get_workspace(from_run_id)
    except Exception as error:
        return fail(
            "workspace",
            f"prior workspace lookup failed: {error}",
        )
    if prior is None:
        return fail(
            "workspace",
            "prior workspace is missing on this node",
        )
    exporter = getattr(runtime.workspace_manager, "export_bundle", None)
    if not callable(exporter):
        return fail(
            "export",
            "workspace manager does not support bundle export",
        )
    try:
        bundle = exporter(
            prior,
            from_run_id=from_run_id,
            max_bytes=runtime.takeover_bundle_max_bytes,
            max_files=runtime.takeover_bundle_max_files,
            max_uncompressed_bytes=(
                runtime.takeover_bundle_max_uncompressed_bytes
            ),
        )
    except Exception as error:
        return fail("export", f"bundle export failed: {error}")
    if not isinstance(bundle, Mapping):
        return fail("export", "bundle export returned an invalid result")
    bundle_format = bundle.get("format")
    bundle_digest = bundle.get("digest")
    bundle_size = bundle.get("size")
    archive_base64 = bundle.get("archiveBase64")
    if (
        bundle_format != TAKEOVER_BUNDLE_FORMAT
        or not isinstance(bundle_digest, str)
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", bundle_digest)
        or isinstance(bundle_size, bool)
        or not isinstance(bundle_size, int)
        or bundle_size < 0
        or not isinstance(archive_base64, str)
    ):
        return fail(
            "export",
            "bundle export result is missing format/digest/size/archive",
        )
    if bundle_size > runtime.takeover_bundle_max_bytes:
        return fail(
            "export",
            "bundle exceeds maximum allowed size",
        )
    uploader = getattr(
        runtime.coordinator,
        "upload_takeover_bundle",
        None,
    )
    if not callable(uploader):
        return fail(
            "upload",
            "coordinator does not support takeover bundle upload",
        )
    try:
        upload = uploader(
            takeover_id,
            format=bundle_format,
            digest=bundle_digest,
            size=bundle_size,
            archive_base64=archive_base64,
            idempotency_key=(
                f"node:{runtime.node_id}:takeover:{takeover_id}:bundle"
            ),
        )
    except Exception as error:
        return fail(
            "upload",
            f"upload to coordinator failed: {error}",
        )
    if (
        not isinstance(upload, Mapping)
        or upload.get("takeoverId") != takeover_id
        or upload.get("state") != "READY"
        or upload.get("bundleDigest") != bundle_digest
        or upload.get("bundleSize") != bundle_size
    ):
        return fail(
            "upload",
            "coordinator upload response is invalid or does not match "
            "the exported bundle",
        )
    runtime._record(
        "WorkspaceExportPrepared",
        {
            "commandId": command.get("commandId"),
            "taskId": task_id,
            "runId": from_run_id,
            "epoch": claim_epoch,
            "fromRunId": from_run_id,
            "takeoverId": takeover_id,
            "targetNodeId": upload.get("targetNodeId"),
            "startCommandId": upload.get("startCommandId"),
            "workspaceId": getattr(prior, "workspace_id", None),
            "workspaceRev": bundle.get("workspaceRev"),
            "baselineDigest": bundle.get("baselineDigest"),
            "bundleDigest": bundle_digest,
            "bundleSize": bundle_size,
            "fileCount": bundle.get("fileCount"),
            "baselineFileCount": bundle.get("baselineFileCount"),
        },
        now_text,
    )
    submit_export_receipt(
        runtime,
        command,
        claim,
        status="APPLIED",
        reason="workspace bundle exported and uploaded",
        native_ref=takeover_id,
        now_text=now_text,
    )
    return {"claimed": command["commandId"], "executed": None}


def submit_export_receipt(
    runtime: NodeRuntime,
    command: dict[str, Any],
    claim: dict[str, Any],
    *,
    status: str,
    reason: str | None,
    now_text: str,
    native_ref: str | None = None,
) -> dict[str, Any]:
    """Submit a record-only D4 receipt for EXPORT_WORKSPACE."""

    if status not in {"APPLIED", "REJECTED", "UNKNOWN", "UNSUPPORTED"}:
        raise ValueError(
            "export receipt status must be APPLIED, REJECTED, UNKNOWN "
            "or UNSUPPORTED"
        )
    receipt = runtime.coordinator.submit_receipt(
        command["commandId"],
        run_id=claim["runId"],
        epoch=int(claim["epoch"]),
        receipt_seq=f"{command['commandId']}:1",
        status=status,
        native_ref=native_ref,
        observed_at=now_text,
        reason=reason,
    )
    runtime.store.mark_receipt(
        command["commandId"],
        receipt,
        now=now_text,
    )
    outcome_event = {
        "APPLIED": "WorkspaceExportApplied",
        "REJECTED": "WorkspaceExportRejected",
        "UNKNOWN": "WorkspaceExportUnknown",
        "UNSUPPORTED": "WorkspaceExportUnsupported",
    }[status]
    payload = command.get("payload")
    takeover_id = (
        payload.get("takeoverId")
        if isinstance(payload, Mapping)
        else None
    )
    runtime._record(
        outcome_event,
        {
            "commandId": command["commandId"],
            "kind": command.get("kind"),
            "status": status,
            "reason": reason,
            "takeoverId": (
                takeover_id if isinstance(takeover_id, str) else None
            ),
            "receipt": receipt,
        },
        now_text,
    )
    runtime._record(
        "ReceiptSubmitted",
        {
            "commandId": command["commandId"],
            "status": status,
            "receipt": receipt,
        },
        now_text,
    )
    return receipt


def prepare_imported_takeover_workspace(
    runtime: NodeRuntime,
    *,
    command: dict[str, Any],
    claim: dict[str, Any],
    takeover_from: Any,
    takeover_id: Any,
    now_text: str,
) -> tuple[Any | None, str | None]:
    """Download and safely import a cross-node workspace bundle.

    Failure is fail-closed: the caller submits a REJECTED START_RUN
    receipt (task BLOCKED, takeover FAILED), no fresh source copy is ever
    attempted and the harness is not invoked.
    """

    from_run: Any = takeover_from
    bundle_digest: str | None = None
    bundle_size: int | None = None

    def fail(stage: str, detail: str) -> tuple[None, str]:
        reason = (
            "takeover workspace import failed for takeover "
            f"{takeover_id if isinstance(takeover_id, str) else '?'} "
            f"(from run {from_run if isinstance(from_run, str) else '?'}): "
            f"{detail}; refusing fresh source fallback"
        )
        runtime._record(
            "WorkspaceTakeoverFailed",
            {
                "commandId": command.get("commandId"),
                "taskId": claim.get("taskId"),
                "runId": claim.get("runId"),
                "epoch": claim.get("epoch"),
                "fromRunId": (
                    from_run if isinstance(from_run, str) else None
                ),
                "takeoverId": (
                    takeover_id
                    if isinstance(takeover_id, str)
                    else None
                ),
                "bundleDigest": bundle_digest,
                "bundleSize": bundle_size,
                "stage": stage,
                "reason": reason,
                "error": reason,
            },
            now_text,
        )
        return None, reason

    if not isinstance(takeover_from, str) or not takeover_from.strip():
        return fail(
            "validate",
            "takeoverFromRunId is missing or invalid",
        )
    from_run = takeover_from.strip()
    if not isinstance(takeover_id, str) or not takeover_id.strip():
        return fail("validate", "takeoverId is missing or invalid")
    takeover_id = takeover_id.strip()
    if runtime.workspace_manager is None:
        return fail("import", "workspace manager is not configured")
    downloader = getattr(
        runtime.coordinator,
        "download_takeover_bundle",
        None,
    )
    if not callable(downloader):
        return fail(
            "download",
            "coordinator does not support takeover bundle download",
        )
    try:
        bundle = downloader(takeover_id)
    except Exception as error:
        return fail(
            "download",
            f"bundle download failed: {error}",
        )
    if not isinstance(bundle, Mapping):
        return fail("download", "bundle download response is invalid")
    bundle_format = bundle.get("format")
    digest = bundle.get("digest")
    size = bundle.get("size")
    archive_base64 = bundle.get("archiveBase64")
    if bundle_format != TAKEOVER_BUNDLE_FORMAT:
        return fail(
            "verify",
            f"unsupported bundle format: {bundle_format!r}",
        )
    if not isinstance(digest, str) or not re.fullmatch(
        r"sha256:[0-9a-f]{64}",
        digest,
    ):
        return fail(
            "verify",
            "bundle digest is missing or invalid",
        )
    if (
        isinstance(size, bool)
        or not isinstance(size, int)
        or size < 0
    ):
        return fail(
            "verify",
            "bundle size is missing or invalid",
        )
    if not isinstance(archive_base64, str):
        return fail(
            "verify",
            "bundle archiveBase64 is missing",
        )
    bundle_digest = digest
    bundle_size = size
    if size > runtime.takeover_bundle_max_bytes:
        return fail(
            "verify",
            "bundle exceeds maximum allowed size "
            f"({runtime.takeover_bundle_max_bytes} bytes)",
        )
    max_base64_chars = (
        (runtime.takeover_bundle_max_bytes + 2) // 3
    ) * 4
    if len(archive_base64) > max_base64_chars + 4:
        return fail(
            "verify",
            "bundle archiveBase64 exceeds maximum allowed size",
        )
    try:
        archive_bytes = base64.b64decode(
            archive_base64,
            validate=True,
        )
    except (binascii.Error, ValueError):
        return fail(
            "verify",
            "bundle archiveBase64 is not valid base64",
        )
    if len(archive_bytes) != size:
        return fail(
            "verify",
            "bundle size does not match the downloaded archive",
        )
    actual_digest = "sha256:" + hashlib.sha256(
        archive_bytes
    ).hexdigest()
    if actual_digest != digest:
        return fail(
            "verify",
            "bundle digest does not match the downloaded archive",
        )
    importer = getattr(runtime.workspace_manager, "import_bundle", None)
    if not callable(importer):
        return fail(
            "import",
            "workspace manager does not support bundle import",
        )
    try:
        workspace = importer(
            archive_bytes,
            from_run_id=from_run,
            takeover_id=takeover_id,
            expected_digest=digest,
            expected_size=size,
            max_bytes=runtime.takeover_bundle_max_bytes,
            max_files=runtime.takeover_bundle_max_files,
            max_uncompressed_bytes=(
                runtime.takeover_bundle_max_uncompressed_bytes
            ),
        )
    except Exception as error:
        return fail("import", f"bundle import failed: {error}")
    try:
        runtime.store.save_workspace(
            claim["taskId"],
            claim["runId"],
            workspace,
            now=now_text,
        )
    except Exception as error:
        return fail(
            "import",
            f"could not persist imported workspace: {error}",
        )
    manifest_digest = None
    try:
        snapshot = runtime.workspace_manager.snapshot(workspace)
        if isinstance(snapshot, Mapping):
            manifest_digest = snapshot.get("manifestDigest")
    except Exception:
        manifest_digest = None
    runtime._record(
        "WorkspaceTakeoverImported",
        {
            "commandId": command.get("commandId"),
            "taskId": claim.get("taskId"),
            "runId": claim.get("runId"),
            "epoch": claim.get("epoch"),
            "fromRunId": from_run,
            "takeoverId": takeover_id,
            "workspaceId": workspace.workspace_id,
            "workspaceRev": workspace.workspace_rev,
            "baselineDigest": workspace.baseline_digest,
            "manifestDigest": manifest_digest,
            "bundleDigest": bundle_digest,
            "bundleSize": bundle_size,
        },
        now_text,
    )
    return workspace, None
