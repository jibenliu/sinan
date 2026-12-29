"""Workspace lifecycle mixin for :class:`LocalWorkspaceManager`.

This module owns the isolated-copy lifecycle: preparing a workspace from a
source directory, observing revisions, forking prior candidates, snapshots,
evidence files, diffs, sealing and quarantine, plus the shared path, metadata
and manifest helpers and provider registration.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
from pathlib import Path
from typing import Any, Iterable, Mapping

from node.core.ports.workspace import WorkspaceHandle
from node.workspace.local.common import (
    _digest,
    _facade_now,
    _new_workspace_id,
    _validate_baseline_value,
)
from node.workspace.local.errors import (
    WorkspaceError,
    WorkspaceModifiedAfterSeal,
    WorkspaceNotFound,
    WorkspaceQuarantined,
)
from node.workspace.manifest import (
    ManifestError,
    manifest_tree,
    write_baseline_and_meta,
    write_json_atomic,
)


class LocalWorkspaceLifecycleMixin:
    """Isolated-copy workspace lifecycle and state helpers."""

    def __init__(
        self,
        root: str | Path,
        *,
        default_exclude: tuple[str, ...] = (".git",),
        symlink_policy: str = "reject",
    ) -> None:
        self.root = Path(root).expanduser()
        self.default_exclude = set(default_exclude)
        if symlink_policy not in ("reject", "skip"):
            raise WorkspaceError("symlink policy must be reject or skip")
        self.symlink_policy = symlink_policy

    def prepare(
        self,
        repo_ref: str,
        *,
        base_ref: str | None = None,
        policy: dict[str, Any] | None = None,
    ) -> WorkspaceHandle:
        if not isinstance(repo_ref, str) or not repo_ref:
            raise WorkspaceError("repoRef is required")
        source = Path(repo_ref).expanduser().resolve()
        if not source.is_dir():
            raise WorkspaceError("source repository must be an existing directory")

        root = self.root.expanduser().resolve()
        if (
            source == root
            or source.is_relative_to(root)
            or root.is_relative_to(source)
        ):
            raise WorkspaceError("source and workspace root must not overlap")
        if root.exists() and not root.is_dir():
            raise WorkspaceError("workspace root must be a directory")
        root.mkdir(parents=True, exist_ok=True)

        exclude_names = set(self.default_exclude)
        if policy is not None:
            if not isinstance(policy, dict):
                raise WorkspaceError("policy must be an object")
            exclude = policy.get("exclude", [])
            if not isinstance(exclude, list) or not all(
                isinstance(name, str) and name for name in exclude
            ):
                raise WorkspaceError("policy.exclude must be a string array")
            exclude_names.update(exclude)

        self._scan_source(
            source,
            exclude_names,
            symlink_policy=self.symlink_policy,
        )
        workspace_id = _new_workspace_id()
        workspace_dir = root / workspace_id
        work = workspace_dir / "work"
        workspace_dir.mkdir(parents=True, exist_ok=False)
        try:
            def ignore(directory: str, names: list[str]) -> set[str]:
                ignored = {name for name in names if name in exclude_names}
                if self.symlink_policy == "skip":
                    ignored.update(
                        name
                        for name in names
                        if name not in ignored
                        and os.path.islink(os.path.join(directory, name))
                    )
                return ignored

            shutil.copytree(
                source,
                work,
                ignore=ignore,
                symlinks=False,
                dirs_exist_ok=False,
            )
            work_manifest = self._manifest(work, exclude_names)
            baseline_digest = _digest(work_manifest)
            now = _facade_now()
            meta = {
                "workspaceId": workspace_id,
                "sourcePath": str(source),
                "baseRef": base_ref,
                "exclude": sorted(exclude_names),
                "workspaceRev": "W0",
                "baselineDigest": baseline_digest,
                "sealed": False,
                "sealedRev": None,
                "sealedDigest": None,
                "sealedAt": None,
                "quarantined": False,
                "quarantineReason": None,
                "quarantinedAt": None,
                "createdAt": now,
                "updatedAt": now,
            }
            self._write_json(workspace_dir / "baseline.json", work_manifest)
            self._write_json(workspace_dir / "meta.json", meta)
        except Exception:
            shutil.rmtree(workspace_dir, ignore_errors=True)
            raise

        return WorkspaceHandle(
            workspace_id=workspace_id,
            source_path=str(source),
            working_copy=str(work),
            base_ref=base_ref,
            workspace_rev="W0",
            baseline_digest=baseline_digest,
        )

    def observe_revision(self, handle: WorkspaceHandle) -> str:
        meta = self._load_meta(handle)
        _manifest, _digest_value, revision = self._current_state(handle, meta)
        return revision

    def fork(
        self,
        prior: WorkspaceHandle | str,
        *,
        from_run_id: str | None = None,
    ) -> WorkspaceHandle:
        """Fork a prior run's workspace (candidate edits + original baseline).

        The new isolated workspace keeps the prior working tree exactly as it
        is (including candidate edits and deletions relative to the original
        baseline), copies the original ``baseline.json``/``baselineDigest``,
        and recomputes ``workspaceRev`` as W0 when the candidate still equals
        the baseline or W1 otherwise. The new workspace is always writable
        (a sealed prior candidate is re-opened for the new run), while the
        prior workspace, prior evidence and source repository are only read.
        Missing/quarantined/symlinked/tampered prior workspaces are refused.
        """

        if from_run_id is not None and (
            not isinstance(from_run_id, str) or not from_run_id.strip()
        ):
            raise WorkspaceError(
                "fromRunId must be a non-empty string when provided"
            )
        prior_handle, prior_meta = self._load_prior_workspace(prior)
        prior_id = prior_handle.workspace_id
        prior_dir = self._workspace_dir(prior_handle)
        prior_work = prior_dir / "work"
        baseline_path = prior_dir / "baseline.json"
        if prior_dir.is_symlink() or not prior_dir.is_dir():
            raise WorkspaceNotFound("prior workspace is missing")
        if prior_work.is_symlink() or not prior_work.is_dir():
            raise WorkspaceNotFound("prior workspace working copy is missing")
        if baseline_path.is_symlink() or not baseline_path.is_file():
            raise WorkspaceNotFound("prior workspace baseline manifest is missing")
        quarantine_marker = prior_dir / "QUARANTINE.json"
        if prior_meta.get("quarantined") or quarantine_marker.exists():
            reason = prior_meta.get("quarantineReason")
            raise WorkspaceQuarantined(
                "prior workspace is quarantined"
                + (f": {reason}" if isinstance(reason, str) and reason else "")
            )
        baseline = self._read_baseline_manifest(baseline_path)
        baseline_digest = _digest(baseline)
        if (
            prior_meta.get("baselineDigest") != baseline_digest
            or prior_handle.baseline_digest != baseline_digest
        ):
            raise WorkspaceError("prior workspace baseline digest mismatch")

        exclude_raw = prior_meta.get("exclude")
        prior_excludes = (
            tuple(sorted(set(exclude_raw)))
            if isinstance(exclude_raw, list)
            and all(isinstance(name, str) and name for name in exclude_raw)
            else tuple(sorted(self.default_exclude))
        )
        self._reject_unsafe_entries(prior_work, prior_excludes)
        prior_manifest = self._manifest(prior_work, prior_excludes)
        prior_digest = _digest(prior_manifest)
        if prior_meta.get("sealed"):
            sealed_digest = prior_meta.get("sealedDigest")
            if not isinstance(sealed_digest, str) or sealed_digest != prior_digest:
                raise WorkspaceModifiedAfterSeal(
                    "prior sealed workspace content changed after seal"
                )

        source_value = prior_meta.get("sourcePath")
        if not isinstance(source_value, str) or not source_value:
            source_value = prior_handle.source_path
        if not isinstance(source_value, str) or not source_value:
            raise WorkspaceError("prior workspace source path is missing")
        base_ref = prior_meta.get("baseRef", prior_handle.base_ref)
        if base_ref is not None and not isinstance(base_ref, str):
            base_ref = prior_handle.base_ref
        exclude_raw = prior_meta.get("exclude")
        if isinstance(exclude_raw, list) and all(
            isinstance(name, str) and name for name in exclude_raw
        ):
            exclude_names = sorted(set(exclude_raw))
        else:
            exclude_names = sorted(self.default_exclude)

        root = self.root.expanduser().resolve()
        if root.exists() and not root.is_dir():
            raise WorkspaceError("workspace root must be a directory")
        root.mkdir(parents=True, exist_ok=True)
        if prior_dir.resolve().parent != root:
            raise WorkspaceError("prior workspace is outside the workspace root")

        workspace_id = _new_workspace_id()
        workspace_dir = root / workspace_id
        work = workspace_dir / "work"
        workspace_dir.mkdir(parents=True, exist_ok=False)
        try:
            def ignore_excluded(_directory: str, names: list[str]) -> set[str]:
                return {
                    name for name in names
                    if name in (set(prior_excludes) | {".git"})
                }

            shutil.copytree(
                prior_work,
                work,
                ignore=ignore_excluded,
                symlinks=True,
                dirs_exist_ok=False,
            )
            self._make_files_writable(work)
            manifest = self._manifest(work, exclude_names)
            if manifest != prior_manifest:
                raise WorkspaceError(
                    "forked workspace content does not match prior workspace"
                )
            current_digest = _digest(manifest)
            revision = "W0" if current_digest == baseline_digest else "W1"
            shutil.copyfile(baseline_path, workspace_dir / "baseline.json")
            copied_baseline = self._read_baseline_manifest(
                workspace_dir / "baseline.json"
            )
            if _digest(copied_baseline) != baseline_digest:
                raise WorkspaceError("forked baseline manifest changed during copy")
            now = _facade_now()
            meta = {
                "workspaceId": workspace_id,
                "sourcePath": source_value,
                "baseRef": base_ref,
                "exclude": exclude_names,
                "workspaceRev": revision,
                "baselineDigest": baseline_digest,
                "sealed": False,
                "sealedRev": None,
                "sealedDigest": None,
                "sealedAt": None,
                "quarantined": False,
                "quarantineReason": None,
                "quarantinedAt": None,
                "createdAt": now,
                "updatedAt": now,
                "forkedFromWorkspaceId": prior_id,
                "forkedFromRunId": from_run_id,
            }
            self._write_json(workspace_dir / "meta.json", meta)
        except Exception:
            shutil.rmtree(workspace_dir, ignore_errors=True)
            raise

        return WorkspaceHandle(
            workspace_id=workspace_id,
            source_path=source_value,
            working_copy=str(work),
            base_ref=base_ref,
            workspace_rev=revision,
            baseline_digest=baseline_digest,
        )

    def fork_candidate(
        self,
        prior: WorkspaceHandle | str,
        *,
        from_run_id: str | None = None,
    ) -> WorkspaceHandle:
        """Alias for :meth:`fork` used by the takeover runtime."""

        return self.fork(prior, from_run_id=from_run_id)

    def snapshot(self, handle: WorkspaceHandle) -> dict[str, Any]:
        meta = self._load_meta(handle)
        manifest, digest, revision = self._current_state(handle, meta)
        return {
            "workspaceId": handle.workspace_id,
            "workspaceRev": revision,
            "baselineDigest": meta["baselineDigest"],
            "manifestDigest": digest,
            "files": manifest,
            "sealed": bool(meta.get("sealed")),
            "quarantined": bool(meta.get("quarantined")),
        }

    def baseline_snapshot(
        self,
        handle: WorkspaceHandle,
    ) -> list[dict[str, Any]]:
        path = self._workspace_dir(handle) / "baseline.json"
        if not path.is_file():
            raise WorkspaceNotFound("workspace baseline manifest is missing")
        return json.loads(path.read_text(encoding="utf-8"))

    def manifest_excludes(self, handle: WorkspaceHandle) -> tuple[str, ...]:
        """Return the recorded basename exclusions for this workspace."""
        meta = self._load_meta(handle)
        raw = meta.get("exclude")
        if isinstance(raw, list) and all(
            isinstance(name, str) and name for name in raw
        ):
            return tuple(sorted(set(raw)))
        return tuple(sorted(self.default_exclude))

    def record_evidence(
        self,
        handle: WorkspaceHandle,
        name: str,
        payload: dict[str, Any],
    ) -> Path:
        """Write an audit artifact outside the working copy.

        Evidence lives under ``<workspace>/evidence/`` so it never pollutes
        the working copy, baseline manifest or sealed diff. Names are
        sanitized and may not escape the evidence directory.
        """

        if not isinstance(name, str) or not name.strip():
            raise WorkspaceError("evidence name is required")
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip()).strip("._")
        if not safe or len(safe) > 120:
            safe = hashlib.sha256(name.encode("utf-8")).hexdigest()[:32]
        evidence_dir = self._workspace_dir(handle) / "evidence"
        evidence_dir.mkdir(parents=True, exist_ok=True)
        path = evidence_dir / f"{safe}.json"
        self._write_json(path, payload)
        return path

    def evidence_path(self, handle: WorkspaceHandle, name: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip()).strip("._")
        if not safe or len(safe) > 120:
            safe = hashlib.sha256(name.encode("utf-8")).hexdigest()[:32]
        return self._workspace_dir(handle) / "evidence" / f"{safe}.json"

    def diff(self, handle: WorkspaceHandle) -> dict[str, Any]:
        meta = self._load_meta(handle)
        baseline_path = self._workspace_dir(handle) / "baseline.json"
        if not baseline_path.is_file():
            raise WorkspaceNotFound("workspace baseline manifest is missing")
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        current, current_digest, revision = self._current_state(handle, meta)
        baseline_map = {entry["path"]: entry for entry in baseline}
        current_map = {entry["path"]: entry for entry in current}
        added = sorted(set(current_map) - set(baseline_map))
        deleted = sorted(set(baseline_map) - set(current_map))
        modified = sorted(
            path
            for path in set(current_map) & set(baseline_map)
            if current_map[path] != baseline_map[path]
        )
        changes = [
            {"kind": "added", "path": path, "after": current_map[path]}
            for path in added
        ]
        changes.extend(
            {
                "kind": "modified",
                "path": path,
                "before": baseline_map[path],
                "after": current_map[path],
            }
            for path in modified
        )
        changes.extend(
            {"kind": "deleted", "path": path, "before": baseline_map[path]}
            for path in deleted
        )
        changes.sort(key=lambda change: change["path"])
        return {
            "workspaceId": handle.workspace_id,
            "workspaceRev": revision,
            "baselineDigest": meta["baselineDigest"],
            "currentDigest": current_digest,
            "added": added,
            "modified": modified,
            "deleted": deleted,
            "changes": changes,
            "changeDigest": _digest(changes),
        }

    def seal(self, handle: WorkspaceHandle) -> dict[str, Any]:
        meta = self._load_meta(handle)
        if meta.get("quarantined"):
            raise WorkspaceQuarantined("workspace is quarantined")
        manifest, digest, _revision = self._current_state(handle, meta)
        if meta.get("sealed"):
            return {
                "workspaceId": handle.workspace_id,
                "workspaceRev": meta["sealedRev"],
                "manifestDigest": digest,
                "sealed": True,
                "sealedAt": meta["sealedAt"],
            }
        now = _facade_now()
        meta.update(
            {
                "sealed": True,
                "sealedRev": "W1",
                "sealedDigest": digest,
                "sealedAt": now,
                "workspaceRev": "W1",
                "updatedAt": now,
            }
        )
        self._write_json(self._workspace_dir(handle) / "sealed.json", manifest)
        self._save_meta(meta)
        self._make_files_read_only(self._work_dir(handle))
        return {
            "workspaceId": handle.workspace_id,
            "workspaceRev": "W1",
            "manifestDigest": digest,
            "sealed": True,
            "sealedAt": now,
        }

    def quarantine(
        self,
        handle: WorkspaceHandle,
        reason: str,
    ) -> dict[str, Any]:
        if not isinstance(reason, str) or not reason:
            raise WorkspaceError("quarantine reason is required")
        meta = self._load_meta(handle)
        now = _facade_now()
        meta.update(
            {
                "quarantined": True,
                "quarantineReason": reason,
                "quarantinedAt": now,
                "updatedAt": now,
            }
        )
        self._write_json(
            self._workspace_dir(handle) / "QUARANTINE.json",
            {"workspaceId": handle.workspace_id, "reason": reason, "at": now},
        )
        self._save_meta(meta)
        return {
            "workspaceId": handle.workspace_id,
            "quarantined": True,
            "reason": reason,
            "quarantinedAt": now,
        }

    def _load_prior_workspace(
        self,
        prior: WorkspaceHandle | str,
    ) -> tuple[WorkspaceHandle, dict[str, Any]]:
        if isinstance(prior, WorkspaceHandle):
            handle: WorkspaceHandle | None = prior
            workspace_id = prior.workspace_id
        elif isinstance(prior, str):
            handle = None
            workspace_id = prior
        else:
            raise WorkspaceError("prior workspace handle is required")
        workspace_dir = self._workspace_path(workspace_id)
        if workspace_dir.is_symlink() or not workspace_dir.is_dir():
            raise WorkspaceNotFound("prior workspace is missing")
        meta_path = workspace_dir / "meta.json"
        if meta_path.is_symlink() or not meta_path.is_file():
            raise WorkspaceNotFound("prior workspace metadata is missing")
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise WorkspaceError("prior workspace metadata is invalid") from error
        if not isinstance(meta, dict):
            raise WorkspaceError("prior workspace metadata is invalid")
        if meta.get("workspaceId") != workspace_id:
            raise WorkspaceError("prior workspace metadata is inconsistent")
        baseline_digest = meta.get("baselineDigest")
        if not isinstance(baseline_digest, str) or not baseline_digest:
            raise WorkspaceError("prior workspace baseline digest is missing")
        if handle is None:
            base_ref = meta.get("baseRef")
            source_path = meta.get("sourcePath")
            handle = WorkspaceHandle(
                workspace_id=workspace_id,
                source_path=source_path if isinstance(source_path, str) else "",
                working_copy=str(workspace_dir / "work"),
                base_ref=base_ref if isinstance(base_ref, str) else None,
                workspace_rev=(
                    meta.get("workspaceRev")
                    if isinstance(meta.get("workspaceRev"), str)
                    else "W0"
                ),
                baseline_digest=baseline_digest,
            )
        elif handle.baseline_digest != baseline_digest:
            raise WorkspaceError("prior workspace baseline digest mismatch")
        return handle, meta

    @staticmethod
    def _read_baseline_manifest(path: Path) -> list[dict[str, Any]]:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise WorkspaceError(
                "prior workspace baseline manifest is invalid"
            ) from error
        return _validate_baseline_value(value)

    @staticmethod
    def _reject_unsafe_entries(
        work: Path,
        exclude_names: Iterable[str] = (),
    ) -> None:
        excluded = set(exclude_names) | {".git"}
        for directory, dirnames, filenames in os.walk(
            work,
            followlinks=False,
        ):
            dirnames[:] = [name for name in dirnames if name not in excluded]
            filenames = [name for name in filenames if name not in excluded]
            for name in dirnames + filenames:
                candidate = Path(directory) / name
                if candidate.is_symlink():
                    raise WorkspaceError(
                        f"prior workspace contains a symlink: {candidate}"
                    )
                if candidate.is_dir() or candidate.is_file():
                    continue
                raise WorkspaceError(
                    "prior workspace contains an unsupported entry: "
                    f"{candidate}"
                )

    @staticmethod
    def _make_files_writable(work: Path) -> None:
        """Re-open a forked copy for the new run (never touches the prior)."""

        entries = sorted(work.rglob("*"))
        for path in entries:
            if path.is_dir() and not path.is_symlink():
                mode = stat.S_IMODE(path.stat().st_mode)
                os.chmod(
                    path,
                    mode | stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR,
                )
        for path in entries:
            if path.is_file() and not path.is_symlink():
                mode = stat.S_IMODE(path.stat().st_mode)
                os.chmod(path, mode | stat.S_IRUSR | stat.S_IWUSR)

    def _workspace_path(self, workspace_id: str) -> Path:
        if (
            not isinstance(workspace_id, str)
            or not workspace_id
            or Path(workspace_id).name != workspace_id
            or workspace_id in {".", ".."}
        ):
            raise WorkspaceNotFound("invalid workspace id")
        return self.root / workspace_id

    def _workspace_dir(self, handle: WorkspaceHandle) -> Path:
        return self._workspace_path(handle.workspace_id)

    def _work_dir(self, handle: WorkspaceHandle) -> Path:
        return self._workspace_dir(handle) / "work"

    def _load_meta(self, handle: WorkspaceHandle) -> dict[str, Any]:
        path = self._workspace_dir(handle) / "meta.json"
        if not path.is_file():
            raise WorkspaceNotFound("workspace metadata is missing")
        return json.loads(path.read_text(encoding="utf-8"))

    def _save_meta(self, meta: dict[str, Any]) -> None:
        workspace_dir = self.root / meta["workspaceId"]
        self._write_json(workspace_dir / "meta.json", meta)

    @staticmethod
    def _write_json(path: Path, value: Any) -> None:
        write_json_atomic(path, value)

    @classmethod
    def register_prepared_workspace(
        cls,
        workspace_dir: Path,
        *,
        work: Path,
        baseline_source: Path,
        base_ref: str | None,
        now_text: str,
        extra_meta: Mapping[str, Any] | None = None,
    ) -> WorkspaceHandle:
        """Register a provider-created worktree with the standard W0 metadata.

        Git worktree tasks materialize their baseline and metadata through this
        public method instead of calling private manager helpers, so the
        workspace format stays owned by the copy manager.
        """
        extra = dict(extra_meta or {})
        exclude_names = set(extra.get("exclude") or ()) | {".git"}
        manifest = cls._manifest(work, exclude_names)
        baseline_digest = _digest(manifest)
        workspace_id = workspace_dir.name
        meta: dict[str, Any] = {
            "workspaceId": workspace_id,
            "sourcePath": str(baseline_source),
            "baseRef": base_ref,
            "exclude": sorted(exclude_names),
            "workspaceRev": "W0",
            "baselineDigest": baseline_digest,
            "sealed": False,
            "sealedRev": None,
            "sealedDigest": None,
            "sealedAt": None,
            "quarantined": False,
            "quarantineReason": None,
            "quarantinedAt": None,
            "createdAt": now_text,
            "updatedAt": now_text,
        }
        if extra:
            meta.update(extra)
        write_baseline_and_meta(
            workspace_dir,
            manifest=manifest,
            meta=meta,
        )
        return WorkspaceHandle(
            workspace_id=workspace_id,
            source_path=str(baseline_source),
            working_copy=str(work),
            base_ref=base_ref,
            workspace_rev="W0",
            baseline_digest=baseline_digest,
        )

    def _current_state(
        self,
        handle: WorkspaceHandle,
        meta: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], str, str]:
        work = self._work_dir(handle)
        if not work.is_dir():
            raise WorkspaceNotFound("workspace working copy is missing")
        manifest = self._manifest(work, meta.get("exclude") or ())
        digest = _digest(manifest)
        if meta.get("sealed") and digest != meta.get("sealedDigest"):
            raise WorkspaceModifiedAfterSeal(
                "sealed workspace content changed after seal"
            )
        if meta.get("sealed"):
            revision = meta.get("sealedRev") or "W1"
        elif digest == meta.get("baselineDigest"):
            revision = "W0"
        else:
            revision = "W1"
        return manifest, digest, revision

    @staticmethod
    def _scan_source(
        source: Path,
        exclude_names: set[str],
        *,
        symlink_policy: str = "reject",
    ) -> None:
        if symlink_policy not in ("reject", "skip"):
            raise WorkspaceError("symlink policy must be reject or skip")
        for directory, dirnames, filenames in os.walk(source, followlinks=False):
            dirnames[:] = [
                name for name in dirnames if name not in exclude_names
            ]
            filenames = [name for name in filenames if name not in exclude_names]
            for name in list(dirnames):
                candidate = Path(directory) / name
                if candidate.is_symlink():
                    if symlink_policy == "reject":
                        raise WorkspaceError(
                            f"source contains a symlink: {candidate}"
                        )
                    dirnames.remove(name)
            if symlink_policy == "reject":
                for name in filenames:
                    candidate = Path(directory) / name
                    if candidate.is_symlink():
                        raise WorkspaceError(
                            f"source contains a symlink: {candidate}"
                        )

    @staticmethod
    def _manifest(
        work: Path,
        exclude_names: Iterable[str] = (),
    ) -> list[dict[str, Any]]:
        try:
            return manifest_tree(work, tuple(exclude_names))
        except ManifestError as error:
            raise WorkspaceError(str(error)) from error

    @staticmethod
    def _make_files_read_only(work: Path) -> None:
        for path in sorted(work.rglob("*")):
            if path.is_file() and not path.is_symlink():
                mode = path.stat().st_mode
                os.chmod(path, mode & ~0o222)
