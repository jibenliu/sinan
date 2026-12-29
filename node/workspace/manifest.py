"""Shared workspace manifest and JSON metadata helpers.

These helpers are the public boundary between the local copy workspace manager
and other workspace providers (such as the Git worktree provider). Providers
must not reach into ``LocalWorkspaceManager`` private helpers to materialize a
baseline or write workspace metadata.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence


class ManifestError(ValueError):
    """A workspace tree cannot be represented as a safe manifest."""


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest_value(value: Any) -> str:
    return "sha256:" + hashlib.sha256(
        canonical_json(value).encode("utf-8")
    ).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def manifest_tree(
    work: Path,
    exclude_names: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Build the deterministic task-content manifest for one worktree.

    Symlinks are rejected (the caller decides whether to fail earlier), VCS
    metadata (``.git``) and every configured excluded basename at any depth are
    omitted before symlink validation, so ignored dependency/build trees never
    affect acceptance, output export or project apply. Only regular files are
    included.
    """
    excluded = set(exclude_names) | {".git"}
    entries: list[dict[str, Any]] = []
    for directory, dirnames, filenames in os.walk(work, followlinks=False):
        dirnames.sort()
        filenames.sort()
        kept_dirs: list[str] = []
        for name in dirnames:
            candidate = Path(directory) / name
            if name in excluded:
                continue
            if candidate.is_symlink():
                raise ManifestError(f"workspace contains a symlink: {candidate}")
            kept_dirs.append(name)
        dirnames[:] = kept_dirs
        for name in filenames:
            if name in excluded:
                continue
            path = Path(directory) / name
            if path.is_symlink():
                raise ManifestError(f"workspace contains a symlink: {path}")
            if not path.is_file():
                continue
            relative = path.relative_to(work)
            entries.append(
                {
                    "path": relative.as_posix(),
                    "size": path.stat().st_size,
                    "sha256": sha256_file(path),
                }
            )
    entries.sort(key=lambda entry: entry["path"])
    return entries


def write_json_atomic(path: Path, value: Any) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    os.replace(temporary, path)


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_baseline_manifest(path: Path) -> list[dict[str, Any]]:
    value = read_json(path)
    if not isinstance(value, list):
        raise ManifestError("baseline manifest must be a list")
    return value


def write_baseline_and_meta(
    workspace_dir: Path,
    *,
    manifest: Sequence[Mapping[str, Any]],
    meta: Mapping[str, Any],
) -> None:
    """Persist the public workspace metadata files atomically enough for recovery."""
    write_json_atomic(workspace_dir / "baseline.json", list(manifest))
    write_json_atomic(workspace_dir / "meta.json", dict(meta))
