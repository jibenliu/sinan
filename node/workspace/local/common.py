"""Dependency-light helpers shared by the local workspace modules.

This module owns the primitives used by both the manager lifecycle mixin and
the takeover-bundle mixin: timestamps, canonical JSON and digest helpers,
deterministic tar member writers, path/baseline validation and bundle limit
parsing. It intentionally has no dependency on the manager or bundle modules.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import tarfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from node.workspace.local.errors import WorkspaceBundleError, WorkspaceError
from node.workspace.manifest import digest_value, sha256_file


def _bundle_limit(value: Any, default: int, label: str) -> int:
    if value is None:
        return default
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 1
    ):
        raise WorkspaceBundleError(f"{label} must be a positive integer")
    return value


def _now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _facade_module() -> Any:
    """Return the public facade module.

    ``_now`` and ``uuid`` are resolved through the facade at call time so
    existing monkeypatches such as ``patch("node.workspace.local._now")`` and
    ``patch("node.workspace.local.uuid")`` keep working after the split.
    """

    from node.workspace import local

    return local


def _facade_now() -> str:
    """Return the current timestamp through the facade's ``_now``."""

    return _facade_module()._now()


def _new_workspace_id() -> str:
    """Generate a workspace id through the facade's ``uuid``."""

    return f"ws-{_facade_module().uuid.uuid4().hex}"


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _digest(value: Any) -> str:
    return digest_value(value)


def _sha256_file(path: Path) -> str:
    return sha256_file(path)


def _sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _add_tar_file(archive: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name=name)
    info.mode = 0o644
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.size = len(data)
    archive.addfile(info, io.BytesIO(data))


def _add_tar_dir(archive: tarfile.TarFile, name: str) -> None:
    info = tarfile.TarInfo(name=name)
    info.type = tarfile.DIRTYPE
    info.mode = 0o755
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.size = 0
    archive.addfile(info)


def _safe_bundle_member_path(raw_name: Any) -> str:
    """Validate a tar member name and return a normalized POSIX path."""

    if not isinstance(raw_name, str) or not raw_name:
        raise WorkspaceBundleError("workspace bundle contains an empty path")
    name = raw_name
    while name.startswith("./"):
        name = name[2:]
    if not name or name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        raise WorkspaceBundleError(
            f"workspace bundle contains an absolute or empty path: {raw_name!r}"
        )
    if "\\" in name or "\x00" in name or any(
        ord(char) < 32 or ord(char) == 127 for char in name
    ):
        raise WorkspaceBundleError(
            f"workspace bundle contains an unsafe path: {raw_name!r}"
        )
    stripped = name[:-1] if name.endswith("/") else name
    if not stripped or "//" in stripped:
        raise WorkspaceBundleError(
            f"workspace bundle contains an unsafe path: {raw_name!r}"
        )
    segments = stripped.split("/")
    if any(segment in {"", ".", ".."} for segment in segments):
        raise WorkspaceBundleError(
            f"workspace bundle contains a traversal path: {raw_name!r}"
        )
    return "/".join(segments)


def _validate_baseline_value(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise WorkspaceError("prior workspace baseline manifest is invalid")
    for entry in value:
        if not isinstance(entry, dict):
            raise WorkspaceError(
                "prior workspace baseline manifest is invalid"
            )
        entry_path = entry.get("path")
        if (
            not isinstance(entry_path, str)
            or not entry_path
            or entry_path.startswith("/")
            or ".." in entry_path.split("/")
        ):
            raise WorkspaceError(
                "prior workspace baseline manifest is invalid"
            )
        size = entry.get("size")
        sha256 = entry.get("sha256")
        if (
            isinstance(size, bool)
            or not isinstance(size, int)
            or size < 0
            or not isinstance(sha256, str)
            or not sha256
        ):
            raise WorkspaceError(
                "prior workspace baseline manifest is invalid"
            )
    return value
