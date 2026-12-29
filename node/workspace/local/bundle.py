"""Takeover bundle export/import mixin for :class:`LocalWorkspaceManager`.

This module owns the end-to-end bundle workflows: exporting a prior workspace
(deterministic metadata, changed baseline content and current candidate tree)
and importing a bundle into a fresh isolated workspace after verifying its
digest, size, baseline manifest and candidate manifest.
"""

from __future__ import annotations

import base64
import json
import shutil
from pathlib import Path
from typing import Any, Mapping

from node.core.ports.workspace import (
    TAKEOVER_BUNDLE_FORMAT,
    TAKEOVER_BUNDLE_MAX_BYTES,
    TAKEOVER_BUNDLE_MAX_FILES,
    TAKEOVER_BUNDLE_MAX_UNCOMPRESSED_BYTES,
    WorkspaceHandle,
)
from node.workspace.local.archive import (
    _BUNDLE_BASELINE_NAME,
    _BUNDLE_WORK_PREFIX,
    build_bundle_archive,
    coerce_bundle_archive,
    read_bundle_archive,
)
from node.workspace.local.common import (
    _bundle_limit,
    _digest,
    _facade_now,
    _new_workspace_id,
    _sha256_bytes,
)
from node.workspace.local.errors import (
    WorkspaceBundleError,
    WorkspaceError,
    WorkspaceModifiedAfterSeal,
    WorkspaceNotFound,
    WorkspaceQuarantined,
)
from node.workspace.project_profile import (
    MAX_EXCLUDE_NAME_CHARS,
    MAX_EXCLUDE_NAMES,
)


def _bundle_exclude_names(
    raw: Any, default: tuple[str, ...],
) -> tuple[str, ...]:
    if raw is None:
        return tuple(sorted(set(default) | {".git"}))
    if (
        isinstance(raw, list)
        and len(raw) <= MAX_EXCLUDE_NAMES
        and len(set(item for item in raw if isinstance(item, str))) == len(raw)
        and all(
            isinstance(name, str)
            and name
            and name not in {".", ".."}
            and len(name) <= MAX_EXCLUDE_NAME_CHARS
            and "/" not in name
            and "\\" not in name
            and "\x00" not in name
            for name in raw
        )
    ):
        return tuple(sorted(set(raw) | {".git"}))
    raise WorkspaceBundleError("workspace bundle exclude list is invalid")


class LocalWorkspaceBundleMixin:
    """Export and import bounded, deterministic takeover bundles."""

    def export_bundle(
        self,
        prior: WorkspaceHandle | str,
        *,
        from_run_id: str | None = None,
        max_bytes: int | None = None,
        max_files: int | None = None,
        max_uncompressed_bytes: int | None = None,
    ) -> dict[str, Any]:
        """Build a deterministic, bounded tar.gz of a prior workspace.

        The archive contains ``bundle.json`` (format/baseline/rev/counts, no
        source path), the original ``baseline.json`` and ``work/...`` exactly
        as it currently stands (candidate edits, additions and deletions).
        The prior workspace and source repository are only read.
        """

        if from_run_id is not None and (
            not isinstance(from_run_id, str) or not from_run_id.strip()
        ):
            raise WorkspaceBundleError(
                "fromRunId must be a non-empty string when provided"
            )
        byte_cap = _bundle_limit(
            max_bytes,
            TAKEOVER_BUNDLE_MAX_BYTES,
            "max_bytes",
        )
        file_cap = _bundle_limit(
            max_files,
            TAKEOVER_BUNDLE_MAX_FILES,
            "max_files",
        )
        uncompressed_cap = _bundle_limit(
            max_uncompressed_bytes,
            TAKEOVER_BUNDLE_MAX_UNCOMPRESSED_BYTES,
            "max_uncompressed_bytes",
        )
        prior_handle, prior_meta = self._load_prior_workspace(prior)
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
        prior_excludes = _bundle_exclude_names(
            prior_meta.get("exclude"), tuple(sorted(self.default_exclude))
        )
        if any(
            any(part in set(prior_excludes) for part in entry["path"].split("/"))
            for entry in baseline
        ):
            raise WorkspaceBundleError(
                "workspace bundle baseline contains excluded paths"
            )
        self._reject_unsafe_entries(prior_work, prior_excludes)
        manifest = self._manifest(prior_work, prior_excludes)
        candidate_digest = _digest(manifest)
        if prior_meta.get("sealed"):
            sealed_digest = prior_meta.get("sealedDigest")
            if not isinstance(sealed_digest, str) or sealed_digest != candidate_digest:
                raise WorkspaceModifiedAfterSeal(
                    "prior sealed workspace content changed after seal"
                )
        revision = "W0" if candidate_digest == baseline_digest else "W1"
        work_map = {entry["path"]: entry for entry in manifest}
        baseline_map = {entry["path"]: entry for entry in baseline}
        changed_baseline_paths = sorted(
            path
            for path, entry in baseline_map.items()
            if path not in work_map
            or work_map[path]["size"] != entry["size"]
            or work_map[path]["sha256"] != entry["sha256"]
        )
        baseline_contents: dict[str, bytes] = {}
        baseline_source_root = (
            Path(prior_handle.source_path).expanduser()
            if isinstance(prior_handle.source_path, str)
            and prior_handle.source_path
            else None
        )
        if (
            baseline_source_root is not None
            and baseline_source_root.is_dir()
            and not baseline_source_root.is_symlink()
        ):
            resolved_source_root = baseline_source_root.resolve()
            for relative in changed_baseline_paths:
                entry = baseline_map[relative]
                candidate = resolved_source_root / relative
                try:
                    if candidate.is_symlink():
                        continue
                    resolved = candidate.resolve(strict=True)
                    if (
                        not resolved.is_relative_to(resolved_source_root)
                        or not resolved.is_file()
                    ):
                        continue
                    data = resolved.read_bytes()
                except Exception:
                    continue
                if (
                    len(data) != entry["size"]
                    or _sha256_bytes(data) != entry["sha256"]
                ):
                    continue
                baseline_contents[relative] = data
        if len(manifest) + len(baseline_contents) + 2 > file_cap:
            raise WorkspaceBundleError(
                "workspace bundle exceeds maximum file count "
                f"({file_cap})"
            )
        baseline_bytes = baseline_path.read_bytes()
        base_ref = prior_meta.get("baseRef", prior_handle.base_ref)
        if base_ref is not None and not isinstance(base_ref, str):
            base_ref = prior_handle.base_ref
        metadata = {
            "format": TAKEOVER_BUNDLE_FORMAT,
            "version": 1,
            "baselineDigest": baseline_digest,
            "workspaceRev": revision,
            "candidateDigest": candidate_digest,
            "fileCount": len(manifest),
            "baselineFileCount": len(baseline),
            "exclude": list(prior_excludes),
            "baseRef": base_ref if isinstance(base_ref, str) else None,
        }
        metadata_bytes = json.dumps(
            metadata,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        total_uncompressed = (
            sum(int(entry["size"]) for entry in manifest)
            + sum(len(data) for data in baseline_contents.values())
            + len(baseline_bytes)
            + len(metadata_bytes)
        )
        if total_uncompressed > uncompressed_cap:
            raise WorkspaceBundleError(
                "workspace bundle exceeds maximum uncompressed size "
                f"({uncompressed_cap} bytes)"
            )
        directories = sorted(
            {
                relative
                for path in prior_work.rglob("*")
                if path.is_dir() and not path.is_symlink()
                for relative in [path.relative_to(prior_work).as_posix()]
                if not any(
                    part in set(prior_excludes) for part in relative.split("/")
                )
            }
        )

        archive_bytes = build_bundle_archive(
            metadata_bytes=metadata_bytes,
            baseline_bytes=baseline_bytes,
            manifest=manifest,
            work_root=prior_work,
            baseline_contents=baseline_contents,
            directories=directories,
        )
        if len(archive_bytes) > byte_cap:
            raise WorkspaceBundleError(
                "workspace bundle exceeds maximum allowed size "
                f"({byte_cap} bytes)"
            )
        archive_digest = _sha256_bytes(archive_bytes)
        return {
            "format": TAKEOVER_BUNDLE_FORMAT,
            "digest": archive_digest,
            "size": len(archive_bytes),
            "archive": archive_bytes,
            "archiveBase64": base64.b64encode(archive_bytes).decode("ascii"),
            "baselineDigest": baseline_digest,
            "workspaceRev": revision,
            "fileCount": len(manifest),
            "baselineFileCount": len(baseline),
            "metadata": metadata,
        }

    def import_bundle(
        self,
        archive: bytes | str | Mapping[str, Any] | None = None,
        *,
        archive_base64: str | None = None,
        archive_bytes: bytes | None = None,
        from_run_id: str | None = None,
        takeover_id: str | None = None,
        expected_digest: str | None = None,
        expected_size: int | None = None,
        max_bytes: int | None = None,
        max_files: int | None = None,
        max_uncompressed_bytes: int | None = None,
    ) -> WorkspaceHandle:
        """Safely import a workspace bundle into a new isolated workspace.

        Only regular files and directories are allowed. Absolute/traversal
        paths, symlinks, hard links, devices/FIFOs, NUL/control characters,
        duplicate or conflicting paths, oversized archives, too many files
        and excessive uncompressed data are rejected. ``baseline.json`` and
        ``work/`` are required; the original baseline digest and candidate
        workspace revision are verified before the workspace is created.
        """

        if from_run_id is not None and (
            not isinstance(from_run_id, str) or not from_run_id.strip()
        ):
            raise WorkspaceBundleError(
                "fromRunId must be a non-empty string when provided"
            )
        if takeover_id is not None and (
            not isinstance(takeover_id, str) or not takeover_id.strip()
        ):
            raise WorkspaceBundleError(
                "takeoverId must be a non-empty string when provided"
            )
        if archive is None and archive_bytes is not None:
            archive = archive_bytes
        elif archive is not None and archive_bytes is not None:
            raise WorkspaceBundleError(
                "pass either archive or archive_bytes, not both"
            )
        byte_cap = _bundle_limit(
            max_bytes,
            TAKEOVER_BUNDLE_MAX_BYTES,
            "max_bytes",
        )
        file_cap = _bundle_limit(
            max_files,
            TAKEOVER_BUNDLE_MAX_FILES,
            "max_files",
        )
        uncompressed_cap = _bundle_limit(
            max_uncompressed_bytes,
            TAKEOVER_BUNDLE_MAX_UNCOMPRESSED_BYTES,
            "max_uncompressed_bytes",
        )
        (
            archive_bytes,
            declared_digest,
            declared_size,
        ) = self._coerce_bundle_archive(
            archive,
            archive_base64=archive_base64,
        )
        if len(archive_bytes) > byte_cap:
            raise WorkspaceBundleError(
                "workspace bundle exceeds maximum allowed size "
                f"({byte_cap} bytes)"
            )
        actual_digest = _sha256_bytes(archive_bytes)
        expected_digest_value = expected_digest or declared_digest
        if (
            expected_digest_value is not None
            and actual_digest != expected_digest_value
        ):
            raise WorkspaceBundleError("workspace bundle digest mismatch")
        expected_size_value = (
            expected_size if expected_size is not None else declared_size
        )
        if (
            expected_size_value is not None
            and len(archive_bytes) != expected_size_value
        ):
            raise WorkspaceBundleError("workspace bundle size mismatch")
        (
            metadata,
            baseline_raw,
            baseline,
            work_files,
            work_dirs,
            baseline_work_files,
            baseline_work_dirs,
        ) = self._read_bundle_archive(
            archive_bytes,
            file_cap=file_cap,
            uncompressed_cap=uncompressed_cap,
        )
        bundle_excludes = set(
            _bundle_exclude_names(
                metadata.get("exclude"), tuple(sorted(self.default_exclude))
            )
        )
        excluded = set(bundle_excludes)

        def _excluded_relative(relative: str) -> bool:
            return any(part in excluded for part in relative.split("/"))

        if (
            any(_excluded_relative(path) for path in work_files)
            or any(_excluded_relative(path) for path in baseline_work_files)
            or any(
                _excluded_relative(entry["path"]) for entry in baseline
            )
        ):
            raise WorkspaceBundleError(
                "workspace bundle contains excluded paths"
            )
        baseline_digest = _digest(baseline)
        baseline_entries = {entry["path"]: entry for entry in baseline}
        for relative, data in baseline_work_files.items():
            entry = baseline_entries.get(relative)
            if (
                entry is None
                or len(data) != entry["size"]
                or _sha256_bytes(data) != entry["sha256"]
            ):
                raise WorkspaceBundleError(
                    "workspace bundle baseline content does not match "
                    "baseline.json"
                )
        metadata_digest = metadata.get("baselineDigest")
        if metadata_digest is not None and metadata_digest != baseline_digest:
            raise WorkspaceBundleError(
                "workspace bundle baseline digest does not match baseline.json"
            )
        work_manifest = [
            {
                "path": path,
                "size": len(data),
                "sha256": _sha256_bytes(data),
            }
            for path, data in sorted(work_files.items())
        ]
        candidate_digest = _digest(work_manifest)
        revision = "W0" if candidate_digest == baseline_digest else "W1"
        metadata_file_count = metadata.get("fileCount")
        if (
            metadata_file_count is not None
            and metadata_file_count != len(work_manifest)
        ):
            raise WorkspaceBundleError(
                "workspace bundle file count does not match work tree"
            )
        metadata_baseline_count = metadata.get("baselineFileCount")
        if (
            metadata_baseline_count is not None
            and metadata_baseline_count != len(baseline)
        ):
            raise WorkspaceBundleError(
                "workspace bundle baseline file count does not match baseline.json"
            )
        metadata_candidate = metadata.get("candidateDigest")
        if metadata_candidate is not None and metadata_candidate != candidate_digest:
            raise WorkspaceBundleError(
                "workspace bundle candidate digest does not match work tree"
            )
        metadata_revision = metadata.get("workspaceRev")
        if metadata_revision is not None and metadata_revision != revision:
            raise WorkspaceBundleError(
                "workspace bundle workspaceRev does not match content"
            )
        metadata_format = metadata.get("format")
        if metadata_format is not None and metadata_format != TAKEOVER_BUNDLE_FORMAT:
            raise WorkspaceBundleError("workspace bundle format is not tar.gz")
        metadata_version = metadata.get("version")
        if metadata_version is not None and metadata_version != 1:
            raise WorkspaceBundleError("unsupported workspace bundle version")
        base_ref = metadata.get("baseRef")
        if base_ref is not None and not isinstance(base_ref, str):
            raise WorkspaceBundleError("workspace bundle baseRef is invalid")

        root = self.root.expanduser().resolve()
        if root.exists() and not root.is_dir():
            raise WorkspaceError("workspace root must be a directory")
        root.mkdir(parents=True, exist_ok=True)
        workspace_id = _new_workspace_id()
        workspace_dir = root / workspace_id
        work = workspace_dir / "work"
        baseline_source_dir = workspace_dir / "baseline-source"
        workspace_dir.mkdir(parents=True, exist_ok=False)
        try:
            (workspace_dir / _BUNDLE_BASELINE_NAME).write_bytes(baseline_raw)
            baseline_source_dir.mkdir(parents=True, exist_ok=True)
            for directory in sorted(baseline_work_dirs):
                if directory == "baseline-work":
                    continue
                rel = directory[len("baseline-work/") :]
                (baseline_source_dir / rel).mkdir(
                    parents=True,
                    exist_ok=True,
                )
            for relative, data in sorted(baseline_work_files.items()):
                target = baseline_source_dir / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            self._make_files_writable(baseline_source_dir)
            work.mkdir(parents=True, exist_ok=True)
            for directory in sorted(work_dirs):
                if directory == "work":
                    continue
                rel = directory[len(_BUNDLE_WORK_PREFIX) :]
                target = work / rel
                target.mkdir(parents=True, exist_ok=True)
            for path, data in sorted(work_files.items()):
                target = work / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            self._make_files_writable(work)
            if self._manifest(work, bundle_excludes) != work_manifest:
                raise WorkspaceBundleError(
                    "imported workspace content does not match bundle"
                )
            if _digest(self._read_baseline_manifest(
                workspace_dir / _BUNDLE_BASELINE_NAME
            )) != baseline_digest:
                raise WorkspaceBundleError(
                    "imported baseline manifest changed during write"
                )
            provenance_source = str(baseline_source_dir)
            now = _facade_now()
            meta = {
                "workspaceId": workspace_id,
                "sourcePath": provenance_source,
                "baseRef": base_ref,
                "exclude": sorted(bundle_excludes),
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
                "bundleFormat": TAKEOVER_BUNDLE_FORMAT,
                "bundleDigest": actual_digest,
                "bundleSize": len(archive_bytes),
                "candidateDigest": candidate_digest,
                "fileCount": len(work_manifest),
                "baselineContentCount": len(baseline_work_files),
                "takeoverId": takeover_id,
                "importedFromRunId": from_run_id,
            }
            self._write_json(workspace_dir / "meta.json", meta)
        except Exception:
            shutil.rmtree(workspace_dir, ignore_errors=True)
            raise
        return WorkspaceHandle(
            workspace_id=workspace_id,
            source_path=provenance_source,
            working_copy=str(work),
            base_ref=base_ref,
            workspace_rev=revision,
            baseline_digest=baseline_digest,
        )

    def _coerce_bundle_archive(
        self,
        archive: bytes | str | Mapping[str, Any] | None,
        *,
        archive_base64: str | None,
    ) -> tuple[bytes, str | None, int | None]:
        return coerce_bundle_archive(
            archive,
            archive_base64=archive_base64,
        )

    def _read_bundle_archive(
        self,
        archive_bytes: bytes,
        *,
        file_cap: int,
        uncompressed_cap: int,
    ) -> tuple[
        dict[str, Any],
        bytes,
        list[dict[str, Any]],
        dict[str, bytes],
        set[str],
        dict[str, bytes],
        set[str],
    ]:
        return read_bundle_archive(
            archive_bytes,
            file_cap=file_cap,
            uncompressed_cap=uncompressed_cap,
        )
