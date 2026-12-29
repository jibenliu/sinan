"""Deterministic tar.gz encoding and validation for workspace takeover bundles.

The archive layout is owned here: ``bundle.json`` (or legacy
``metadata.json``), ``baseline.json``, optional ``baseline-work/...`` and
``work/...``. Parsing rejects links, devices, traversal, duplicates, path
conflicts, oversized metadata and limit violations before anything is written
to disk.
"""

from __future__ import annotations

import base64
import binascii
import gzip
import io
import json
import re
import tarfile
from pathlib import Path
from typing import Any, Mapping, Sequence

from node.core.ports.workspace import TAKEOVER_BUNDLE_FORMAT
from node.workspace.local.common import (
    _add_tar_dir,
    _add_tar_file,
    _safe_bundle_member_path,
    _sha256_bytes,
    _validate_baseline_value,
)
from node.workspace.local.errors import WorkspaceBundleError, WorkspaceError

_BUNDLE_METADATA_NAME = "bundle.json"
_BUNDLE_METADATA_NAMES = frozenset({_BUNDLE_METADATA_NAME, "metadata.json"})
_BUNDLE_BASELINE_NAME = "baseline.json"
_BUNDLE_WORK_PREFIX = "work/"
_MAX_BUNDLE_METADATA_BYTES = 1024 * 1024
_BUNDLE_DIRECTORY_MULTIPLIER = 4


def build_bundle_archive(
    *,
    metadata_bytes: bytes,
    baseline_bytes: bytes,
    manifest: list[dict[str, Any]],
    work_root: Path,
    baseline_contents: Mapping[str, bytes],
    directories: Sequence[str],
) -> bytes:
    """Build the deterministic gzip/tar archive bytes.

    The caller has already validated the workspace state, file caps and
    uncompressed size. Each manifest entry is re-read and re-hashed while it
    is added, so content changing during export fails closed.
    """

    baseline_directories = sorted(
        {
            "/".join(relative.split("/")[:index])
            for relative in baseline_contents
            for index in range(1, len(relative.split("/")))
        }
    )
    buffer = io.BytesIO()
    try:
        with gzip.GzipFile(
            filename="",
            mode="wb",
            fileobj=buffer,
            mtime=0,
        ) as gzip_stream:
            with tarfile.open(
                fileobj=gzip_stream,
                mode="w",
                format=tarfile.PAX_FORMAT,
            ) as archive:
                _add_tar_file(
                    archive,
                    _BUNDLE_METADATA_NAME,
                    metadata_bytes,
                )
                _add_tar_file(
                    archive,
                    _BUNDLE_BASELINE_NAME,
                    baseline_bytes,
                )
                if baseline_contents:
                    _add_tar_dir(archive, "baseline-work/")
                    for directory in baseline_directories:
                        _add_tar_dir(
                            archive,
                            "baseline-work/" + directory + "/",
                        )
                    for relative in sorted(baseline_contents):
                        _add_tar_file(
                            archive,
                            "baseline-work/" + relative,
                            baseline_contents[relative],
                        )
                _add_tar_dir(archive, _BUNDLE_WORK_PREFIX)
                for directory in directories:
                    _add_tar_dir(
                        archive,
                        _BUNDLE_WORK_PREFIX + directory + "/",
                    )
                for entry in manifest:
                    relative = entry["path"]
                    source_path = work_root / relative
                    if source_path.is_symlink() or not source_path.is_file():
                        raise WorkspaceError(
                            "prior workspace content changed during export"
                        )
                    data = source_path.read_bytes()
                    if (
                        len(data) != entry["size"]
                        or _sha256_bytes(data) != entry["sha256"]
                    ):
                        raise WorkspaceError(
                            "prior workspace content changed during export"
                        )
                    _add_tar_file(
                        archive,
                        _BUNDLE_WORK_PREFIX + relative,
                        data,
                    )
    except WorkspaceError:
        raise
    except Exception as error:
        raise WorkspaceBundleError(
            f"failed to build workspace bundle: {error}"
        ) from error
    return buffer.getvalue()


def coerce_bundle_archive(
    archive: bytes | str | Mapping[str, Any] | None,
    *,
    archive_base64: str | None,
) -> tuple[bytes, str | None, int | None]:
    """Normalize bytes/base64/mapping bundle input into archive bytes."""

    if archive is None and archive_base64 is None:
        raise WorkspaceBundleError("workspace bundle archive is required")
    if archive is not None and archive_base64 is not None:
        raise WorkspaceBundleError(
            "pass either archive or archive_base64, not both"
        )
    source: Any = archive if archive is not None else archive_base64
    declared_digest: str | None = None
    declared_size: int | None = None
    if isinstance(source, Mapping):
        if "digest" in source:
            raw_digest = source.get("digest")
            if isinstance(raw_digest, str) and raw_digest:
                declared_digest = raw_digest
        if "size" in source:
            raw_size = source.get("size")
            if (
                isinstance(raw_size, int)
                and not isinstance(raw_size, bool)
                and raw_size >= 0
            ):
                declared_size = raw_size
        if "archiveBase64" in source:
            source = source.get("archiveBase64")
        elif "archive" in source:
            source = source.get("archive")
        else:
            raise WorkspaceBundleError(
                "workspace bundle mapping requires archiveBase64 or archive"
            )
    if isinstance(source, str):
        try:
            data = base64.b64decode(source, validate=True)
        except (binascii.Error, ValueError) as error:
            raise WorkspaceBundleError(
                "archiveBase64 must be valid base64"
            ) from error
    elif isinstance(source, (bytes, bytearray, memoryview)):
        data = bytes(source)
    else:
        raise WorkspaceBundleError(
            "workspace bundle archive must be bytes or base64"
        )
    return data, declared_digest, declared_size


def read_bundle_archive(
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
    """Decode a tar.gz bundle and validate its entries and metadata."""

    metadata_bytes: bytes | None = None
    baseline_bytes: bytes | None = None
    work_files: dict[str, bytes] = {}
    work_dirs: set[str] = set()
    baseline_work_files: dict[str, bytes] = {}
    baseline_work_dirs: set[str] = set()
    seen: dict[str, str] = {}
    file_count = 0
    member_count = 0
    total_bytes = 0
    max_members = file_cap * _BUNDLE_DIRECTORY_MULTIPLIER + 64
    try:
        with tarfile.open(
            fileobj=io.BytesIO(archive_bytes),
            mode="r|gz",
        ) as archive:
            for member in archive:
                member_count += 1
                if member_count > max_members:
                    raise WorkspaceBundleError(
                        "workspace bundle exceeds maximum entry count "
                        f"({max_members})"
                    )
                if member.isdir() and member.name in {".", "./"}:
                    continue
                path = _safe_bundle_member_path(member.name)
                if (
                    member.issym()
                    or member.islnk()
                    or member.ischr()
                    or member.isblk()
                    or member.isfifo()
                    or not (member.isreg() or member.isdir())
                ):
                    raise WorkspaceBundleError(
                        "workspace bundle contains an unsafe entry type: "
                        f"{member.name!r}"
                    )
                if path in seen:
                    raise WorkspaceBundleError(
                        f"workspace bundle contains a duplicate path: {path!r}"
                    )
                if path in _BUNDLE_METADATA_NAMES or path == _BUNDLE_BASELINE_NAME:
                    if not member.isreg():
                        raise WorkspaceBundleError(
                            f"workspace bundle entry {path!r} must be a file"
                        )
                elif (
                    path in {"work", "baseline-work"}
                    or path.startswith(_BUNDLE_WORK_PREFIX)
                    or path.startswith("baseline-work/")
                ):
                    if member.isreg() and path in {"work", "baseline-work"}:
                        raise WorkspaceBundleError(
                            "workspace bundle directory entry must be a "
                            "directory"
                        )
                else:
                    raise WorkspaceBundleError(
                        "workspace bundle contains an unexpected top-level "
                        f"entry: {member.name!r}"
                    )
                seen[path] = "dir" if member.isdir() else "file"
                if member.isdir():
                    if path == "work" or path.startswith(_BUNDLE_WORK_PREFIX):
                        work_dirs.add(path)
                    elif path == "baseline-work" or path.startswith(
                        "baseline-work/"
                    ):
                        baseline_work_dirs.add(path)
                    else:
                        raise WorkspaceBundleError(
                            f"workspace bundle entry {path!r} must be a file"
                        )
                    continue
                file_count += 1
                if file_count > file_cap:
                    raise WorkspaceBundleError(
                        "workspace bundle exceeds maximum file count "
                        f"({file_cap})"
                    )
                size = member.size
                if (
                    isinstance(size, bool)
                    or not isinstance(size, int)
                    or size < 0
                ):
                    raise WorkspaceBundleError(
                        "workspace bundle contains an invalid file size"
                    )
                if size > uncompressed_cap:
                    raise WorkspaceBundleError(
                        "workspace bundle exceeds maximum uncompressed "
                        f"size ({uncompressed_cap} bytes)"
                    )
                total_bytes += size
                if total_bytes > uncompressed_cap:
                    raise WorkspaceBundleError(
                        "workspace bundle exceeds maximum uncompressed "
                        f"size ({uncompressed_cap} bytes)"
                    )
                extracted = archive.extractfile(member)
                if extracted is None:
                    raise WorkspaceBundleError(
                        f"workspace bundle entry {member.name!r} is unreadable"
                    )
                data = extracted.read(size + 1)
                if len(data) != size:
                    raise WorkspaceBundleError(
                        f"workspace bundle entry {member.name!r} is truncated"
                    )
                if path in _BUNDLE_METADATA_NAMES:
                    if metadata_bytes is not None:
                        raise WorkspaceBundleError(
                            "workspace bundle contains multiple metadata "
                            "entries"
                        )
                    if len(data) > _MAX_BUNDLE_METADATA_BYTES:
                        raise WorkspaceBundleError(
                            "workspace bundle metadata is too large"
                        )
                    metadata_bytes = data
                elif path == _BUNDLE_BASELINE_NAME:
                    baseline_bytes = data
                elif path.startswith("baseline-work/"):
                    relative = path[len("baseline-work/") :]
                    if not relative:
                        raise WorkspaceBundleError(
                            "workspace bundle contains an invalid baseline path"
                        )
                    baseline_work_files[relative] = data
                else:
                    relative = path[len(_BUNDLE_WORK_PREFIX) :]
                    if not relative:
                        raise WorkspaceBundleError(
                            "workspace bundle contains an invalid work path"
                        )
                    work_files[relative] = data
    except WorkspaceBundleError:
        raise
    except Exception as error:
        raise WorkspaceBundleError(
            "workspace bundle is not a valid tar.gz archive: "
            f"{error}"
        ) from error

    for path in seen:
        segments = path.split("/")
        for index in range(1, len(segments)):
            ancestor = "/".join(segments[:index])
            if seen.get(ancestor) == "file":
                raise WorkspaceBundleError(
                    "workspace bundle has a file/directory path conflict: "
                    f"{ancestor!r}"
                )
    if baseline_bytes is None:
        raise WorkspaceBundleError(
            "workspace bundle is missing baseline.json"
        )
    if not work_dirs and not work_files:
        raise WorkspaceBundleError("workspace bundle is missing work/")
    metadata: dict[str, Any] = {}
    if metadata_bytes is not None:
        try:
            parsed_metadata = json.loads(metadata_bytes.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            raise WorkspaceBundleError(
                "workspace bundle metadata is invalid"
            ) from error
        if not isinstance(parsed_metadata, dict):
            raise WorkspaceBundleError(
                "workspace bundle metadata must be an object"
            )
        metadata = parsed_metadata
        missing_metadata = [
            key
            for key in (
                "format",
                "baselineDigest",
                "workspaceRev",
                "fileCount",
            )
            if key not in metadata
        ]
        if missing_metadata:
            raise WorkspaceBundleError(
                "workspace bundle metadata is missing: "
                + ", ".join(missing_metadata)
            )
        if (
            "format" in metadata
            and metadata.get("format") != TAKEOVER_BUNDLE_FORMAT
        ):
            raise WorkspaceBundleError(
                "workspace bundle format is not tar.gz"
            )
        if "version" in metadata and (
            isinstance(metadata.get("version"), bool)
            or metadata.get("version") != 1
        ):
            raise WorkspaceBundleError(
                "unsupported workspace bundle version"
            )
        for key in ("baselineDigest", "candidateDigest"):
            if key in metadata:
                value = metadata.get(key)
                if (
                    not isinstance(value, str)
                    or not re.fullmatch(
                        r"sha256:[0-9a-f]{64}",
                        value,
                    )
                ):
                    raise WorkspaceBundleError(
                        f"workspace bundle {key} is invalid"
                    )
        if "workspaceRev" in metadata and metadata.get(
            "workspaceRev"
        ) not in {"W0", "W1"}:
            raise WorkspaceBundleError(
                "workspace bundle workspaceRev is invalid"
            )
        for key in ("fileCount", "baselineFileCount"):
            if key in metadata:
                value = metadata.get(key)
                if (
                    isinstance(value, bool)
                    or not isinstance(value, int)
                    or value < 0
                ):
                    raise WorkspaceBundleError(
                        f"workspace bundle {key} is invalid"
                    )
        if "baseRef" in metadata and not (
            isinstance(metadata.get("baseRef"), str)
            or metadata.get("baseRef") is None
        ):
            raise WorkspaceBundleError(
                "workspace bundle baseRef is invalid"
            )
    try:
        baseline_value = json.loads(baseline_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise WorkspaceBundleError(
            "workspace bundle baseline.json is invalid"
        ) from error
    try:
        baseline = _validate_baseline_value(baseline_value)
    except WorkspaceError as error:
        raise WorkspaceBundleError(
            "workspace bundle baseline.json is invalid"
        ) from error
    return (
        metadata,
        baseline_bytes,
        baseline,
        work_files,
        work_dirs,
        baseline_work_files,
        baseline_work_dirs,
    )
