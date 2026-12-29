"""Shared constants, error, and digest/JSON/path/read helpers for export v0.

Extracted from ``node.export_result``; every historical name is re-exported
there for compatibility.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping, Sequence


EXPORT_SCHEMA_VERSION = "1"
EXPORT_KIND = "sinan-accepted-result-export"
CHANGES_KIND = "sinan-accepted-result-changes"
PATCH_LIMIT_NOTE = "v0 emits UTF-8/text unified diffs only; binary and non-UTF-8 changes fail closed"
PATCH_PATH_RE = re.compile(r"^[A-Za-z0-9._@+/-]+$")
EXPORT_FILES = ("workspace.tar.gz", "changes.json", "result.patch", "README.md", "manifest.json")


class ExportError(Exception):
    """Fail-closed export error (invalid state, workspace, source or path)."""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _hex_sha(value: Any) -> str:
    """Normalize workspace's ``sha256:<hex>`` or plain hex to plain hex."""

    if not isinstance(value, str) or not value:
        return ""
    return value[7:] if value.startswith("sha256:") else value


def _json_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    ).encode("utf-8")


def _safe_relpath(path: Any) -> str:
    if not isinstance(path, str) or not path or "\x00" in path or "\\" in path:
        raise ExportError(f"unsafe workspace path: {path!r}")
    candidate = Path(path)
    if candidate.is_absolute() or path.startswith("/") or path.startswith("~"):
        raise ExportError(f"unsafe absolute workspace path: {path!r}")
    parts = path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ExportError(f"unsafe traversal workspace path: {path!r}")
    return path


def _within(child: Path, parent: Path) -> bool:
    try:
        return child == parent or child.is_relative_to(parent)
    except (OSError, ValueError):
        return False


def _read_file_checked(
    root: Path,
    relative: str,
    expected_size: int | None,
    expected_sha256: str | None,
    *,
    label: str,
) -> bytes:
    relative = _safe_relpath(relative)
    path = root / relative
    if path.is_symlink():
        raise ExportError(f"{label} contains a symlink: {relative}")
    try:
        resolved = path.resolve(strict=True)
    except OSError as error:
        raise ExportError(f"{label} file missing: {relative}: {error}") from error
    if not _within(resolved, root.resolve()) or not resolved.is_file():
        raise ExportError(f"{label} path escapes its root or is not a file: {relative}")
    data = resolved.read_bytes()
    if expected_size is not None and len(data) != expected_size:
        raise ExportError(
            f"{label} size mismatch for {relative}: {len(data)} != {expected_size}"
        )
    if expected_sha256 is not None and _sha256_bytes(data) != _hex_sha(expected_sha256):
        raise ExportError(f"{label} sha256 mismatch for {relative}")
    return data


def _read_source_as_baseline(
    source_root: Path,
    baseline: Sequence[Mapping[str, Any]],
    *,
    capture_paths: set[str],
) -> dict[str, bytes]:
    """Verify every baseline file in --source; return bytes for captured paths."""

    captured: dict[str, bytes] = {}
    root = source_root.resolve()
    for entry in baseline:
        relative = _safe_relpath(entry.get("path"))
        expected_size = entry.get("size")
        expected_sha = entry.get("sha256")
        if (
            not isinstance(expected_size, int)
            or isinstance(expected_size, bool)
            or expected_size < 0
            or not isinstance(expected_sha, str)
            or not expected_sha
        ):
            raise ExportError(f"invalid baseline manifest entry for {relative}")
        path = root / relative
        if path.is_symlink():
            raise ExportError(f"source contains a symlink on baseline path: {relative}")
        try:
            resolved = path.resolve(strict=True)
        except OSError as error:
            raise ExportError(
                f"--source does not match baseline: missing {relative}"
            ) from error
        if not _within(resolved, root) or not resolved.is_file():
            raise ExportError(f"--source path is unsafe or not a file: {relative}")
        if resolved.stat().st_size != expected_size:
            raise ExportError(
                f"--source does not match baseline size for {relative}"
            )
        if _sha256_file(resolved) != _hex_sha(expected_sha):
            raise ExportError(
                f"--source does not match baseline sha256 for {relative}"
            )
        if relative in capture_paths:
            captured[relative] = resolved.read_bytes()
    return captured
