"""``--out`` guard and ``export_accepted_result`` orchestration for export v0.

Extracted from ``node.export_result``; every historical name is re-exported
there for compatibility.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any, Mapping, Sequence

from node.core.ports.workspace import (
    TAKEOVER_BUNDLE_MAX_BYTES,
    TAKEOVER_BUNDLE_MAX_FILES,
    TAKEOVER_BUNDLE_MAX_UNCOMPRESSED_BYTES,
)
from node.export_result.common import (
    EXPORT_FILES,
    EXPORT_KIND,
    ExportError,
    _json_bytes,
    _read_source_as_baseline,
    _sha256_bytes,
    _sha256_file,
    _within,
)
from node.export_result.docs import (
    _approval_summary,
    _manifest_document,
    _readme_text,
)
from node.export_result.patch import _changes_document, build_result_patch
from node.export_result.workspace import (
    _accepted_workspace,
    _validate_task_gate,
    fetch_task_state,
)
from node.workspace.local import (
    LocalWorkspaceManager,
    WorkspaceError,
)


def _out_guard(
    out_path: Path,
    *,
    protected: Sequence[Path],
) -> Path:
    if out_path.is_symlink():
        raise ExportError("--out must not be a symlink")
    resolved = out_path.resolve(strict=False)
    for item in protected:
        if _within(resolved, item) or _within(item, resolved):
            raise ExportError(
                f"--out must not overlap source/workspace/store path: {item}"
            )
    return resolved


def export_accepted_result(
    *,
    task_id: str,
    run_id: str | None,
    store_path: Path,
    workspace_root: Path,
    out_path: Path,
    source_path: Path,
    coordinator: str,
    node_id: str,
    node_token: str | None,
    overwrite: bool = False,
    max_bundle_bytes: int = TAKEOVER_BUNDLE_MAX_BYTES,
    max_bundle_files: int = TAKEOVER_BUNDLE_MAX_FILES,
    max_bundle_uncompressed_bytes: int = TAKEOVER_BUNDLE_MAX_UNCOMPRESSED_BYTES,
    task_state: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Export one accepted DONE task snapshot; returns the JSON summary."""

    task = dict(task_state) if task_state is not None else fetch_task_state(
        coordinator,
        task_id,
        node_id=node_id,
        node_token=node_token,
    )
    _validate_task_gate(task, task_id)
    workspace_root_resolved = workspace_root.expanduser().resolve()
    if workspace_root.expanduser().is_symlink() or not workspace_root_resolved.is_dir():
        raise ExportError(f"workspace root not found: {workspace_root}")
    selected_run, handle, accepted = _accepted_workspace(
        task, store_path, workspace_root_resolved, run_id,
    )
    workspace_dir = workspace_root_resolved / handle.workspace_id
    if workspace_dir.is_symlink() or not workspace_dir.is_dir():
        raise ExportError(f"workspace directory not found for {handle.workspace_id}")
    work_dir = workspace_dir / "work"
    if work_dir.is_symlink() or not work_dir.is_dir():
        raise ExportError("workspace working copy not found")
    meta_path = workspace_dir / "meta.json"
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ExportError(f"workspace metadata unreadable: {error}") from error
    if meta.get("quarantined") or (workspace_dir / "QUARANTINE.json").exists():
        raise ExportError(
            "workspace is quarantined; refusing to export it as an accepted result"
        )

    source = source_path.expanduser()
    if source.is_symlink() or not source.is_dir():
        raise ExportError(f"--source must be an existing non-symlink directory: {source_path}")
    source_resolved = source.resolve()
    for forbidden in (workspace_root_resolved, workspace_dir, work_dir, store_path.expanduser().resolve()):
        if _within(source_resolved, forbidden) or _within(forbidden, source_resolved):
            raise ExportError("--source must not overlap workspace/store paths")

    out_resolved = _out_guard(
        out_path,
        protected=[
            source_resolved,
            workspace_root_resolved,
            workspace_dir,
            work_dir,
            store_path.expanduser().resolve(),
        ],
    )
    out_abs = out_path.expanduser()
    if out_abs.exists():
        if not out_abs.is_dir() or out_abs.is_symlink():
            raise ExportError("--out exists and is not a directory")
        existing_entries = list(out_abs.iterdir())
        if existing_entries and not overwrite:
            raise ExportError(
                "--out directory exists and is not empty; pass --overwrite to replace a prior export"
            )
        if existing_entries:
            marker_path = out_abs / "manifest.json"
            try:
                marker = json.loads(marker_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                raise ExportError(
                    "--out exists and is not a prior accepted-result export "
                    "(no valid manifest.json); refusing --overwrite of an arbitrary directory"
                ) from error
            if marker.get("kind") != EXPORT_KIND:
                raise ExportError(
                    "--out exists and is not a prior accepted-result export; refusing to overwrite"
                )

    manager = LocalWorkspaceManager(workspace_root_resolved)
    try:
        snapshot = manager.snapshot(handle)
        if snapshot.get("quarantined"):
            raise ExportError("workspace is quarantined; refusing to export")
        baseline = manager.baseline_snapshot(handle)
        diff = manager.diff(handle)
        if accepted and (
            diff["currentDigest"] != accepted["candidateDigest"]
            or diff["baselineDigest"] != accepted["baselineDigest"]
            or diff["workspaceRev"] != accepted["workspaceRev"]
            or snapshot["manifestDigest"] != accepted["candidateDigest"]
        ):
            raise ExportError("accepted candidate changed during export")
    except WorkspaceError as error:
        raise ExportError(f"workspace export refused: {error}") from error

    # Validate baseline paths/source before bundle creation so traversal/source
    # errors are reported as such (fail closed before any output staging).
    baseline_contents = _read_source_as_baseline(
        source_resolved,
        baseline,
        capture_paths={item["path"] for item in diff.get("changes", []) if item["kind"] in {"modified", "deleted"}},
    )
    try:
        bundle = manager.export_bundle(
            handle,
            from_run_id=selected_run,
            max_bytes=max_bundle_bytes,
            max_files=max_bundle_files,
            max_uncompressed_bytes=max_bundle_uncompressed_bytes,
        )
    except WorkspaceError as error:
        raise ExportError(f"workspace export refused: {error}") from error

    bundle_meta = bundle.get("metadata", {}) if isinstance(bundle, dict) else {}
    if bundle_meta.get("baselineDigest") != diff.get("baselineDigest"):
        raise ExportError("workspace bundle baseline digest mismatch")
    if bundle_meta.get("candidateDigest") != diff.get("currentDigest"):
        raise ExportError("workspace bundle candidate digest mismatch")
    bundle_bytes = bundle.get("archive")
    if not isinstance(bundle_bytes, (bytes, bytearray)):
        raise ExportError("workspace bundle did not return archive bytes")
    bundle_digest = _sha256_bytes(bytes(bundle_bytes))
    reported_bundle_digest = bundle.get("digest")
    if reported_bundle_digest not in {bundle_digest, "sha256:" + bundle_digest}:
        raise ExportError("workspace bundle digest mismatch")
    if int(bundle.get("size", -1)) != len(bundle_bytes):
        raise ExportError("workspace bundle size mismatch")

    changes_doc = _changes_document(task, selected_run, handle, diff)
    changes_bytes = _json_bytes(changes_doc)
    try:
        patch_bytes, patch_entries = build_result_patch(
            diff.get("changes", []),
            baseline_contents,
            work_dir,
            snapshot.get("files", []),
        )
    except ExportError:
        raise
    except Exception as error:  # noqa: BLE001
        raise ExportError(f"failed to build result.patch: {error}") from error

    approvals = _approval_summary(task)
    counts = changes_doc["counts"]
    # README needs file hashes; manifest.json is self-referential and not hashed.
    provisional_hashes = {
        "workspace.tar.gz": bundle_digest,
        "changes.json": _sha256_bytes(changes_bytes),
        "result.patch": _sha256_bytes(patch_bytes),
    }
    candidate_digest = str(diff.get("currentDigest"))
    readme_text = _readme_text(
        task_id=task_id,
        run_id=selected_run,
        project_id=task.get("projectId"),
        node_id=node_id,
        handle=handle,
        task={**task, "_candidateDigest": candidate_digest},
        approvals=approvals,
        counts=counts,
        bundle_digest=bundle_digest,
        bundle_size=len(bundle_bytes),
        changes_sha=provisional_hashes["changes.json"],
        patch_sha=provisional_hashes["result.patch"],
        file_hashes=provisional_hashes,
    )
    readme_bytes = readme_text.encode("utf-8")
    file_hashes = {
        **provisional_hashes,
        "README.md": _sha256_bytes(readme_bytes),
    }
    manifest = _manifest_document(
        task=task,
        task_id=task_id,
        run_id=selected_run,
        handle=handle,
        diff=diff,
        approvals=approvals,
        counts=counts,
        bundle=bundle,
        bundle_digest=bundle_digest,
        reported_bundle_digest=reported_bundle_digest,
        bundle_size=len(bundle_bytes),
        file_hashes=file_hashes,
        changes_size=len(changes_bytes),
        patch_size=len(patch_bytes),
        readme_size=len(readme_bytes),
        patch_entries=patch_entries,
        accepted=accepted,
    )
    manifest_bytes = _json_bytes(manifest)

    # Write only after every validation/read above has succeeded.
    output_files = {
        "workspace.tar.gz": bytes(bundle_bytes),
        "changes.json": changes_bytes,
        "result.patch": patch_bytes,
        "README.md": readme_bytes,
        "manifest.json": manifest_bytes,
    }
    assert tuple(output_files) == EXPORT_FILES
    out_abs.parent.mkdir(parents=True, exist_ok=True)
    created_out = not out_abs.exists()
    if created_out:
        out_abs.mkdir(mode=0o700)
    os.chmod(out_abs, 0o700)
    try:
        # Stage only inside --out (hidden temp names), then atomically replace
        # the final names; no source/workspace/system temp directory is used.
        for name, data in output_files.items():
            target = out_abs / f".{name}.tmp-{os.getpid()}"
            target.write_bytes(data)
            os.chmod(target, 0o600)
            os.replace(target, out_abs / name)
    except Exception as error:
        for name in output_files:
            try:
                (out_abs / f".{name}.tmp-{os.getpid()}").unlink()
            except OSError:
                pass
        if created_out:
            shutil.rmtree(out_abs, ignore_errors=True)
        raise ExportError(f"could not write export: {error}") from error
    # Verify written artifacts against manifest (detect torn writes only).
    for name, info in {**manifest["files"], "manifest.json": {"sha256": _sha256_bytes(manifest_bytes)}}.items():
        written = out_abs / name
        if not written.is_file() or _sha256_file(written) != info["sha256"]:
            raise ExportError(f"export verification failed for {name}")

    summary = dict(manifest)
    summary["ok"] = True
    summary["outDir"] = str(out_abs.resolve())
    return summary
