"""Apply changed files from an accepted isolated task back to the project.

The task still runs in a copy. This step only runs after final acceptance and
only for an explicit project-profile opt-in. It never overwrites local edits
made after the task baseline: every target must still match the recorded
baseline (or already match the accepted result for a retried delivery).
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Iterable, Mapping

from node.output_export import (
    MAX_FILES,
    MAX_FILE_BYTES,
    MAX_TOTAL_BYTES,
    OutputExportError,
    OutputSnapshotMismatch,
    _accepted_changes,
    _digest_file,
    _safe_relative,
)

_VCS_NAMES = frozenset({".git", ".hg", ".svn"})
MAX_CONFLICT_PATHS = 20
MAX_CONFLICT_PATH_CHARS = 200


class SourceApplyError(OutputExportError):
    """The accepted result cannot be applied safely."""


class SourceApplyConflict(SourceApplyError):
    """The project no longer matches the task baseline or accepted result."""

    def __init__(
        self,
        message: str,
        *,
        paths: Iterable[str] = (),
        total: int | None = None,
    ) -> None:
        super().__init__(message)
        safe = sorted({
            str(path)[:MAX_CONFLICT_PATH_CHARS]
            for path in paths
            if isinstance(path, str) and path
        })
        self.paths = tuple(safe[:MAX_CONFLICT_PATHS])
        self.total = max(len(safe), total or 0)


def _matches(path: Path, entry: Mapping[str, Any]) -> bool:
    try:
        if path.is_symlink() or not path.is_file():
            return False
        info = path.stat()
        return (
            info.st_size == entry.get("size")
            and _digest_file(path) == entry.get("sha256")
        )
    except OSError:
        return False


def _target(source: Path, relative: str) -> Path:
    """Return a project path only when every existing ancestor is a directory."""
    parts = relative.split("/")
    current = source
    for part in parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise SourceApplyConflict(
                "project path contains a symlink", paths=(relative,)
            )
        if current.exists() and not current.is_dir():
            raise SourceApplyConflict(
                "project path parent is not a directory", paths=(relative,)
            )
    target = current / parts[-1]
    if target.is_symlink():
        raise SourceApplyConflict("project target is a symlink", paths=(relative,))
    return target


def _excluded(relative: str, exclude_names: Iterable[str]) -> bool:
    parts = relative.split("/")
    excluded = set(exclude_names) | _VCS_NAMES
    return any(part in excluded for part in parts)


def _copy_atomic(source: Path, target: Path, expected: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".sinan-apply-", dir=str(target.parent)
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as destination, source.open("rb") as input_stream:
            shutil.copyfileobj(input_stream, destination)
        shutil.copymode(source, temporary)
        if _digest_file(temporary) != expected:
            raise SourceApplyError("accepted file changed while being applied")
        os.replace(temporary, target)
    except Exception:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise


def _restore(operations: list[dict[str, Any]], backups: Path) -> None:
    for operation in reversed(operations):
        if not operation["started"]:
            continue
        target = operation["target"]
        backup = backups / operation["backup"]
        try:
            if backup.is_file():
                _copy_atomic(backup, target, _digest_file(backup))
            elif target.is_file() and not target.is_symlink():
                target.unlink()
        except Exception:
            # One failed restore must not prevent restoring the other files.
            continue


def apply_accepted_outputs(
    *,
    workspace_manager: Any,
    workspace: Any,
    task: Mapping[str, Any],
    run_id: str,
    verified_digest: str | None = None,
    exclude_names: Iterable[str] = (),
) -> dict[str, Any]:
    """Apply the changed files to the workspace's source directory.

    This is deliberately separate from the immutable output mirror. Callers
    must only use it for a final-accepted isolated task and an explicit
    ``outputPolicy.applyToSource`` profile.
    """
    if task.get("developmentSession") or task.get("development_session"):
        raise SourceApplyError("source apply is unavailable for development sessions")
    task_id, current_map, baseline_map, changed, _fingerprints = _accepted_changes(
        workspace_manager=workspace_manager,
        workspace=workspace,
        task=task,
        run_id=run_id,
        verified_digest=verified_digest,
    )
    source_root = Path(workspace.source_path).resolve()
    if not source_root.is_dir():
        raise SourceApplyError("project source directory is missing")
    work = Path(workspace.working_copy).resolve()
    added = changed["added"]
    modified = changed["modified"]
    deleted = changed["deleted"]
    if not (added or modified or deleted):
        return {
            "applied": False,
            "reasonCode": "NO_CHANGES",
            "taskId": task_id,
            "files": [],
            "deleted": [],
        }

    pending: list[dict[str, Any]] = []
    skipped: list[str] = []
    eligible = 0
    ignored = 0
    total = 0
    conflicts: list[str] = []
    conflict_total = 0

    def conflict(relative: str) -> None:
        nonlocal conflict_total
        conflict_total += 1
        if len(conflicts) < MAX_CONFLICT_PATHS:
            conflicts.append(relative)

    for relative in [*added, *modified]:
        relative = _safe_relative(relative)
        if _excluded(relative, exclude_names):
            ignored += 1
            continue
        eligible += 1
        entry = current_map[relative]
        candidate = work / relative
        try:
            info = candidate.stat()
        except OSError as error:
            raise SourceApplyError("accepted workspace file is missing") from error
        if (
            candidate.is_symlink()
            or not candidate.is_file()
            or info.st_size != entry.get("size")
            or len(pending) >= MAX_FILES
            or info.st_size > MAX_FILE_BYTES
            or total + info.st_size > MAX_TOTAL_BYTES
        ):
            raise SourceApplyError("accepted result cannot be applied within limits")
        digest = _digest_file(candidate)
        if digest != entry.get("sha256"):
            raise OutputSnapshotMismatch("accepted workspace changed while applying")
        total += info.st_size
        try:
            target = _target(source_root, relative)
        except SourceApplyConflict:
            conflict(relative)
            continue
        baseline = baseline_map.get(relative)
        if relative in added:
            if target.exists() and not target.is_symlink():
                if _matches(target, entry):
                    skipped.append(relative)
                    continue
                conflict(relative)
                continue
            if target.exists():
                conflict(relative)
                continue
            pending.append({
                "action": "write",
                "path": relative,
                "target": target,
                "candidate": candidate,
                "sha256": digest,
                "original": None,
                "started": False,
            })
            continue
        if not target.exists():
            conflict(relative)
            continue
        if not target.is_file() or baseline is None:
            conflict(relative)
            continue
        if _matches(target, entry):
            skipped.append(relative)
            continue
        if not _matches(target, baseline):
            conflict(relative)
            continue
        pending.append({
            "action": "write",
            "path": relative,
            "target": target,
            "candidate": candidate,
            "sha256": digest,
            "original": baseline.get("sha256") if baseline else None,
            "started": False,
        })

    for relative in deleted:
        relative = _safe_relative(relative)
        if _excluded(relative, exclude_names):
            ignored += 1
            continue
        eligible += 1
        try:
            target = _target(source_root, relative)
        except SourceApplyConflict:
            conflict(relative)
            continue
        baseline = baseline_map.get(relative)
        if baseline is None:
            conflict(relative)
            continue
        if not target.exists():
            skipped.append(relative)
            continue
        if not target.is_file() or not _matches(target, baseline):
            conflict(relative)
            continue
        pending.append({
            "action": "delete",
            "path": relative,
            "target": target,
            "candidate": None,
            "sha256": None,
            "original": baseline.get("sha256"),
            "started": False,
        })

    if conflict_total:
        raise SourceApplyConflict(
            "project no longer matches the task baseline or accepted result",
            paths=conflicts,
            total=conflict_total,
        )

    if not pending:
        return {
            "applied": False,
            "reasonCode": "ALREADY_APPLIED" if eligible else "NO_CHANGES",
            "taskId": task_id,
            "files": sorted(skipped),
            "deleted": [],
            "ignored": ignored,
        }

    with tempfile.TemporaryDirectory(prefix="sinan-apply-backup-") as temporary:
        backups = Path(temporary)
        for index, operation in enumerate(pending):
            operation["backup"] = str(index)
            if operation["action"] == "write" and operation["target"].exists():
                shutil.copy2(operation["target"], backups / str(index))
            elif operation["action"] == "delete":
                shutil.copy2(operation["target"], backups / str(index))
        try:
            for operation in pending:
                target = operation["target"]
                if operation["action"] == "delete":
                    if not target.is_file() or not _matches(target, baseline_map[operation["path"]]):
                        raise SourceApplyConflict(
                            "project file changed during apply",
                            paths=(operation["path"],),
                        )
                    operation["started"] = True
                    target.unlink()
                else:
                    if operation["original"] is None:
                        if target.exists() and not _matches(target, current_map[operation["path"]]):
                            raise SourceApplyConflict(
                                "project target appeared during apply",
                                paths=(operation["path"],),
                            )
                    elif not _matches(target, baseline_map[operation["path"]]):
                        if not _matches(target, current_map[operation["path"]]):
                            raise SourceApplyConflict(
                                "project file changed during apply",
                                paths=(operation["path"],),
                            )
                        continue
                    operation["started"] = True
                    _copy_atomic(
                        operation["candidate"],
                        target,
                        operation["sha256"],
                    )
        except Exception as error:
            _restore(pending, backups)
            if isinstance(error, SourceApplyError):
                raise
            if isinstance(error, OSError):
                raise SourceApplyError("cannot apply accepted files to the project") from error
            raise
    return {
        "applied": True,
        "reasonCode": "APPLIED",
        "taskId": task_id,
        "files": sorted(
            path for path in [*added, *modified]
            if not _excluded(path, exclude_names)
        ),
        "deleted": sorted(
            path for path in deleted if not _excluded(path, exclude_names)
        ),
        "ignored": ignored,
    }
