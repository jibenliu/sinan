"""Mirror accepted task changes into a stable, human-readable output directory.

Only a DONE task's workspace is exported, and only files that differ from the
baseline manifest are copied. Each task gets ``<output-dir>/<task-id>/`` plus a
small hidden manifest; ``<output-dir>/latest.json`` and (when supported)
``<output-dir>/latest`` point at the most recently exported task.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import uuid
from pathlib import Path
from typing import Any, Mapping, Sequence

from node.artifacts import (
    ArtifactPolicyError,
    OutputPolicy,
    SESSION_ID_RE,
    SESSIONS_INDEX_NAME,
    task_artifact_target,
)
from node.core.ports.workspace import WorkspaceHandle

OUTPUT_SCHEMA_VERSION = "1"
OUTPUT_KIND = "sinan-accepted-output"
MARKER_NAME = ".sinan-output.json"
LATEST_POINTER_NAME = "latest.json"
LATEST_LINK_NAME = "latest"
MAX_FILES = 2048
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SESSION_INDEX_KIND = "sinan-session-output-index"
SESSION_LATEST_KIND = "sinan-session-output-latest"
SESSIONS_INDEX_KIND = "sinan-session-output-index-list"
_MAX_SESSION_TASKS = 256
_MAX_SESSIONS = 256


class OutputExportError(ValueError):
    """The accepted workspace cannot be mirrored safely."""


def _digest_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def _safe_relative(path: Any) -> str:
    if not isinstance(path, str) or not path or path != path.strip():
        raise OutputExportError("workspace path is invalid")
    if len(path) > 1024 or "\x00" in path or path.startswith("/") or "\\" in path:
        raise OutputExportError("workspace path is unsafe")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
        raise OutputExportError("workspace path contains control characters")
    parts = path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise OutputExportError("workspace path contains traversal segments")
    return path


def _output_root(output_dir: str | os.PathLike[str]) -> Path:
    raw = Path(output_dir).expanduser()
    if not str(raw).strip():
        raise OutputExportError("output directory must not be empty")
    return raw.resolve()


def _assert_disjoint(root: Path, workspace: WorkspaceHandle) -> None:
    source = Path(workspace.source_path).resolve()
    work = Path(workspace.working_copy).resolve()
    anchor = Path(root.anchor)
    if root == anchor:
        raise OutputExportError("refusing to export to the filesystem root")
    for label, protected in (("baseline source", source), ("candidate workspace", work)):
        if root == protected or root.is_relative_to(protected) or protected.is_relative_to(root):
            raise OutputExportError(
                f"output directory must not overlap the {label}: {root}"
            )


def validate_output_dir(
    output_dir: str | os.PathLike[str],
    *,
    source_path: str | os.PathLike[str],
    workspace_root: str | os.PathLike[str],
) -> Path:
    """Fail early when an output directory overlaps source or workspaces."""
    try:
        policy = OutputPolicy.resolve(
            output_dir,
            source_path=source_path,
            workspace_root=workspace_root,
        )
    except ArtifactPolicyError as error:
        message = str(error)
        if "filesystem root" in message:
            message = "refusing to export to the filesystem root"
        raise OutputExportError(message) from error
    return policy.root


def _changed_entries(
    workspace: WorkspaceHandle,
    workspace_manager: Any,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any]]:
    snapshot = workspace_manager.snapshot(workspace)
    baseline = workspace_manager.baseline_snapshot(workspace)
    if snapshot.get("quarantined"):
        raise OutputExportError("quarantined workspace cannot be exported")
    current_map = {entry["path"]: entry for entry in snapshot["files"]}
    baseline_map = {entry["path"]: entry for entry in baseline}
    added = sorted(set(current_map) - set(baseline_map))
    deleted = sorted(set(baseline_map) - set(current_map))
    modified = sorted(
        path
        for path in set(current_map) & set(baseline_map)
        if (
            current_map[path].get("sha256") != baseline_map[path].get("sha256")
            or current_map[path].get("size") != baseline_map[path].get("size")
        )
    )
    return current_map, baseline_map, {
        "added": added,
        "modified": modified,
        "deleted": deleted,
        "snapshot": snapshot,
    }


def _copy_file(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    try:
        shutil.copymode(source, target)
    except OSError:
        pass


def _write_pointer(root: Path, task_id: str, manifest: Mapping[str, Any]) -> tuple[str, str | None]:
    pointer = {
        "schemaVersion": OUTPUT_SCHEMA_VERSION,
        "kind": OUTPUT_KIND,
        "taskId": task_id,
        "runId": manifest.get("runId"),
        "directory": task_id,
        "manifestDigest": manifest.get("manifestDigest"),
        "files": len(manifest.get("files") or []),
        "deleted": len(manifest.get("deleted") or []),
    }
    if isinstance(manifest.get("sessionId"), str):
        pointer["sessionId"] = manifest["sessionId"]
    target = root / LATEST_POINTER_NAME
    if target.is_dir() and not target.is_symlink():
        raise OutputExportError(f"latest pointer path is a directory: {target}")
    temporary = root / f".{LATEST_POINTER_NAME}.{uuid.uuid4().hex}"
    try:
        temporary.write_text(
            json.dumps(pointer, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink(missing_ok=True)
    link_updated = None
    link = root / LATEST_LINK_NAME
    if link.exists() and not link.is_symlink():
        # Never replace a user's real directory/file named "latest".
        return str(target), None
    temp_link = root / f".{LATEST_LINK_NAME}.{uuid.uuid4().hex}"
    try:
        os.symlink(task_id, temp_link)
        os.replace(temp_link, link)
        link_updated = str(link)
    except OSError:
        pass
    finally:
        if temp_link.is_symlink() or temp_link.exists():
            try:
                temp_link.unlink()
            except OSError:
                pass
    return str(target), link_updated


def _atomic_write_json(path: Path, value: Mapping[str, Any]) -> None:
    if path.is_symlink():
        raise OutputExportError(f"refusing to write through a symlink: {path}")
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
    try:
        temporary.write_text(
            json.dumps(value, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink(missing_ok=True)


def _load_index(path: Path, *, kind: str, label: str) -> dict[str, Any] | None:
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink() or not path.is_file():
        raise OutputExportError(f"{label} is not a regular file: {path}")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise OutputExportError(f"cannot read {label}: {path}") from error
    if not isinstance(value, dict) or value.get("kind") != kind:
        raise OutputExportError(f"{label} is invalid: {path}")
    return value


def _write_session_artifacts(
    policy: OutputPolicy,
    task: Mapping[str, Any],
    manifest: Mapping[str, Any],
    *,
    update_latest: bool,
) -> dict[str, Any] | None:
    """Record per-session task index and latest pointer (additive metadata)."""
    if not policy.session_index:
        return None
    raw_session = task.get("developmentSession") or task.get("development_session")
    if not isinstance(raw_session, str) or not SESSION_ID_RE.fullmatch(raw_session):
        return None
    session_id = raw_session
    sessions_dir = policy.sessions_directory()
    session_dir = policy.session_directory(session_id)
    for directory in (sessions_dir, session_dir):
        if directory.is_symlink():
            raise OutputExportError(
                f"session output path must not be a symlink: {directory}"
            )
    session_dir.mkdir(parents=True, exist_ok=True)
    task_id = manifest["taskId"]
    index_path = policy.session_index_path(session_id)
    existing = _load_index(
        index_path,
        kind=SESSION_INDEX_KIND,
        label="session output index",
    )
    tasks_list: list[dict[str, Any]] = []
    if existing is not None:
        if existing.get("sessionId") not in (None, session_id):
            raise OutputExportError(f"session output index is invalid: {index_path}")
        raw_tasks = existing.get("tasks")
        if not isinstance(raw_tasks, list):
            raise OutputExportError(f"session output index is invalid: {index_path}")
        tasks_list = [item for item in raw_tasks if isinstance(item, dict)]
    entry = {
        "taskId": task_id,
        "runId": manifest.get("runId"),
        "directory": task_id,
        "manifestDigest": manifest.get("manifestDigest"),
        "fileCount": len(manifest.get("files") or []),
        "files": [item["path"] for item in manifest.get("files") or []],
        "deleted": list(manifest.get("deleted") or []),
    }
    replaced = False
    for position, item in enumerate(tasks_list):
        if item.get("taskId") == task_id:
            if update_latest:
                # Keep the most recently exported task at the tail so the
                # bounded list never drops the task named by latestTaskId.
                tasks_list.pop(position)
                tasks_list.append(entry)
            else:
                tasks_list[position] = entry
            replaced = True
            break
    if not replaced:
        tasks_list.append(entry)
    tasks_list = tasks_list[-_MAX_SESSION_TASKS:]
    latest_task = (
        task_id
        if update_latest or existing is None
        else str(existing.get("latestTaskId") or task_id)
    )
    index_value: dict[str, Any] = {
        "schemaVersion": OUTPUT_SCHEMA_VERSION,
        "kind": SESSION_INDEX_KIND,
        "sessionId": session_id,
        "latestTaskId": latest_task,
        "taskCount": len(tasks_list),
        "tasks": tasks_list,
    }
    updated_at = task.get("updatedAt")
    if isinstance(updated_at, str) and updated_at:
        index_value["updatedAt"] = updated_at
    _atomic_write_json(index_path, index_value)
    latest_path = policy.session_latest_path(session_id)
    if update_latest or not latest_path.exists():
        _atomic_write_json(
            latest_path,
            {
                "schemaVersion": OUTPUT_SCHEMA_VERSION,
                "kind": SESSION_LATEST_KIND,
                "sessionId": session_id,
                "taskId": task_id,
                "runId": manifest.get("runId"),
                "directory": task_id,
                "manifestDigest": manifest.get("manifestDigest"),
                "files": [item["path"] for item in manifest.get("files") or []],
                "deleted": list(manifest.get("deleted") or []),
            },
        )
    sessions_index_path = policy.sessions_index_path()
    sessions_existing = _load_index(
        sessions_index_path,
        kind=SESSIONS_INDEX_KIND,
        label="sessions output index",
    )
    sessions_list: list[dict[str, Any]] = []
    if sessions_existing is not None:
        raw_sessions = sessions_existing.get("sessions")
        if not isinstance(raw_sessions, list):
            raise OutputExportError(
                f"sessions output index is invalid: {sessions_index_path}"
            )
        sessions_list = [item for item in raw_sessions if isinstance(item, dict)]
    session_entry = {
        "sessionId": session_id,
        "relativeDirectory": f"{policy.sessions_dir}/{session_id}",
        "latestTaskId": latest_task,
        "taskCount": len(tasks_list),
    }
    replaced = False
    for position, item in enumerate(sessions_list):
        if item.get("sessionId") == session_id:
            sessions_list[position] = session_entry
            replaced = True
            break
    if not replaced:
        sessions_list.append(session_entry)
    sessions_list = sorted(
        sessions_list[-_MAX_SESSIONS:],
        key=lambda item: str(item.get("sessionId") or ""),
    )
    _atomic_write_json(
        sessions_index_path,
        {
            "schemaVersion": OUTPUT_SCHEMA_VERSION,
            "kind": SESSIONS_INDEX_KIND,
            "sessions": sessions_list,
        },
    )
    return {
        "sessionId": session_id,
        "index": str(index_path),
        "latest": str(latest_path),
        "sessionsIndex": str(sessions_index_path),
    }


def export_accepted_outputs(
    *,
    workspace_manager: Any,
    workspace: WorkspaceHandle,
    output_dir: str | os.PathLike[str],
    task: Mapping[str, Any],
    run_id: str,
    session_index: bool = True,
) -> dict[str, Any]:
    """Export changed files for one accepted (DONE) task. Idempotent."""
    if task.get("phase") != "DONE":
        raise OutputExportError("only a DONE task can be exported")
    task_id = task.get("taskId")
    if not isinstance(task_id, str) or not _TASK_ID_RE.fullmatch(task_id):
        raise OutputExportError("task id is invalid for output export")
    if not isinstance(run_id, str) or not run_id:
        raise OutputExportError("run id is required for output export")
    root = _output_root(output_dir)
    _assert_disjoint(root, workspace)
    policy = OutputPolicy(root=root, session_index=bool(session_index))
    current_map, _baseline_map, changed = _changed_entries(workspace, workspace_manager)
    added, modified, deleted = changed["added"], changed["modified"], changed["deleted"]
    snapshot = changed["snapshot"]
    if not added and not modified and not deleted:
        return {
            "exported": False,
            "reasonCode": "NO_CHANGES",
            "taskId": task_id,
            "directory": str(task_artifact_target(policy, task_id).directory),
            "files": [],
            "deleted": [],
        }
    target = task_artifact_target(policy, task_id).directory
    marker_path = target / MARKER_NAME
    existing: dict[str, Any] | None = None
    if target.exists() or target.is_symlink():
        if target.is_symlink() or not target.is_dir():
            raise OutputExportError(f"output task path is not a directory: {target}")
        if not marker_path.is_file() or marker_path.is_symlink():
            raise OutputExportError(
                "refusing to replace an existing output directory without our marker: "
                f"{target}"
            )
        try:
            existing = json.loads(marker_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as error:
            raise OutputExportError(f"cannot read existing output marker: {target}") from error
        if not isinstance(existing, dict):
            raise OutputExportError(f"existing output marker is invalid: {target}")
        if existing.get("taskId") != task_id or existing.get("kind") != OUTPUT_KIND:
            raise OutputExportError(f"output marker does not belong to task {task_id}")
    work = Path(workspace.working_copy).resolve()
    files: list[dict[str, Any]] = []
    total = 0
    for relative in [*added, *modified]:
        relative = _safe_relative(relative)
        entry = current_map[relative]
        source = work / relative
        if source.is_symlink() or not source.is_file():
            raise OutputExportError(f"workspace file is missing or not regular: {relative}")
        try:
            info = source.stat()
        except OSError as error:
            raise OutputExportError(f"cannot stat workspace file: {relative}") from error
        if len(files) >= MAX_FILES or info.st_size > MAX_FILE_BYTES or total + info.st_size > MAX_TOTAL_BYTES:
            raise OutputExportError("accepted output exceeds export limits")
        digest = _digest_file(source)
        if digest != entry.get("sha256") or info.st_size != entry.get("size"):
            raise OutputExportError(
                f"workspace changed while exporting {relative}; wait for a stable DONE workspace"
            )
        files.append({"path": relative, "size": info.st_size, "sha256": digest})
        total += info.st_size
    manifest = {
        "schemaVersion": OUTPUT_SCHEMA_VERSION,
        "kind": OUTPUT_KIND,
        "taskId": task_id,
        "runId": run_id,
        "workspaceId": workspace.workspace_id,
        "workspaceRev": snapshot.get("workspaceRev"),
        "baselineDigest": workspace.baseline_digest,
        "manifestDigest": snapshot.get("manifestDigest"),
        "files": files,
        "deleted": [_safe_relative(path) for path in deleted],
    }
    raw_session = task.get("developmentSession") or task.get("development_session")
    if isinstance(raw_session, str) and SESSION_ID_RE.fullmatch(raw_session):
        manifest["sessionId"] = raw_session
    if existing is not None:
        if (
            existing.get("files") == manifest["files"]
            and existing.get("deleted") == manifest["deleted"]
            and existing.get("manifestDigest") == manifest["manifestDigest"]
            and existing.get("runId") == manifest["runId"]
        ):
            session_artifacts = _write_session_artifacts(
                policy,
                task,
                manifest,
                update_latest=False,
            )
            result = {
                "exported": False,
                "reasonCode": "ALREADY_EXPORTED",
                "taskId": task_id,
                "directory": str(target),
                "files": [item["path"] for item in files],
                "deleted": manifest["deleted"],
            }
            if session_artifacts is not None:
                result["session"] = session_artifacts
            return result
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise OutputExportError(f"cannot create output directory: {root}") from error
    if not root.is_dir():
        raise OutputExportError(f"output path is not a directory: {root}")
    staging = Path(tempfile.mkdtemp(prefix=f".{task_id}.", dir=str(root)))
    backup: Path | None = None
    try:
        for item in files:
            source = work / item["path"]
            destination = staging / item["path"]
            _copy_file(source, destination)
        manifest_path = staging / MARKER_NAME
        manifest_path.write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        if target.exists():
            backup = root / f".{task_id}.old-{uuid.uuid4().hex}"
            os.replace(target, backup)
        try:
            os.replace(staging, target)
        except Exception:
            if backup is not None and backup.exists() and not target.exists():
                os.replace(backup, target)
                backup = None
            raise
        if backup is not None:
            shutil.rmtree(backup, ignore_errors=True)
            backup = None
    except OSError as error:
        shutil.rmtree(staging, ignore_errors=True)
        raise OutputExportError(f"cannot write accepted output: {error}") from error
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    pointer, link = _write_pointer(root, task_id, manifest)
    session_artifacts = _write_session_artifacts(
        policy,
        task,
        manifest,
        update_latest=True,
    )
    result = {
        "exported": True,
        "reasonCode": "EXPORTED",
        "taskId": task_id,
        "directory": str(target),
        "files": [item["path"] for item in files],
        "deleted": manifest["deleted"],
        "latestPointer": pointer,
        "latestLink": link,
    }
    if session_artifacts is not None:
        result["session"] = session_artifacts
    return result
