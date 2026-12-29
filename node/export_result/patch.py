"""Unified-diff patch and changes-document builders for accepted-result export.

Extracted from ``node.export_result``; every historical name is re-exported
there for compatibility.
"""

from __future__ import annotations

import difflib
from pathlib import Path
from typing import Any, Mapping, Sequence

from node.core.ports.workspace import WorkspaceHandle
from node.export_result.common import (
    CHANGES_KIND,
    EXPORT_SCHEMA_VERSION,
    PATCH_PATH_RE,
    ExportError,
    _hex_sha,
    _read_file_checked,
    _safe_relpath,
    _sha256_bytes,
)


def _safe_patch_path(path: str) -> str:
    _safe_relpath(path)
    if not PATCH_PATH_RE.match(path):
        raise ExportError(
            f"path {path!r} is not representable in v0 unified-diff patches "
            "(allowed: letters/digits/._@+/-)"
        )
    return path


def _text_lines(data: bytes, path: str) -> list[str]:
    if b"\x00" in data:
        raise ExportError(f"binary change not supported in v0: {path}")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ExportError(f"non-UTF-8 change not supported in v0: {path}") from error
    return text.splitlines(keepends=True)


def _patch_for_file(path: str, change: str, old: bytes, new: bytes) -> bytes:
    path = _safe_patch_path(path)
    old_lines = _text_lines(old, path)
    new_lines = _text_lines(new, path)
    if change == "added" and not old_lines and not new_lines:
        # Git apply creates an empty file from the empty-blob index line; a
        # zero-length @@ hunk is considered corrupt by git apply.
        body = (
            f"diff --git a/{path} b/{path}\n"
            "new file mode 100644\n"
            "index 0000000..e69de29\n"
        ).encode("utf-8")
        return body
    if change == "deleted" and not old_lines and not new_lines:
        body = (
            f"diff --git a/{path} b/{path}\n"
            "deleted file mode 100644\n"
            "index e69de29..0000000\n"
        ).encode("utf-8")
        return body
    from_file = "/dev/null" if change == "added" else f"a/{path}"
    to_file = "/dev/null" if change == "deleted" else f"b/{path}"
    diff_lines = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=from_file,
            tofile=to_file,
            n=3,
            lineterm="\n",
        )
    )
    parts = [f"diff --git a/{path} b/{path}\n"]
    if change == "added":
        parts.append("new file mode 100644\n")
    elif change == "deleted":
        parts.append("deleted file mode 100644\n")
    for line in diff_lines:
        if line.endswith("\n"):
            parts.append(line)
        else:
            parts.append(line + "\n\\ No newline at end of file\n")
    return "".join(parts).encode("utf-8")


def build_result_patch(
    changes: Sequence[Mapping[str, Any]],
    baseline_contents: Mapping[str, bytes],
    work_root: Path,
    work_manifest: Sequence[Mapping[str, Any]],
) -> tuple[bytes, list[dict[str, Any]]]:
    work_map = {entry["path"]: entry for entry in work_manifest}
    parts: list[bytes] = []
    touched: list[dict[str, Any]] = []
    for change in changes:
        path = _safe_relpath(change.get("path"))
        kind = change.get("kind")
        if kind not in {"added", "modified", "deleted"}:
            raise ExportError(f"unsupported change kind for {path}: {kind!r}")
        old = b""
        new = b""
        if kind in {"modified", "deleted"}:
            if path not in baseline_contents:
                raise ExportError(f"baseline content missing for {path}")
            old = baseline_contents[path]
        if kind in {"added", "modified"}:
            entry = work_map.get(path)
            if entry is None:
                raise ExportError(f"work manifest missing changed path {path}")
            new = _read_file_checked(
                work_root,
                path,
                entry.get("size"),
                entry.get("sha256"),
                label="workspace work",
            )
        parts.append(_patch_for_file(path, kind, old, new))
        touched.append(
            {
                "path": path,
                "change": kind,
                "beforeSha256": _sha256_bytes(old) if kind != "added" else None,
                "afterSha256": _sha256_bytes(new) if kind != "deleted" else None,
            }
        )
    return b"".join(parts), touched


def _changes_document(
    task: Mapping[str, Any],
    run_id: str,
    handle: WorkspaceHandle,
    diff: Mapping[str, Any],
) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    for change in diff.get("changes", []):
        before = change.get("before")
        after = change.get("after")
        entries.append(
            {
                "path": change["path"],
                "change": change["kind"],
                "before": (
                    {
                        "size": before.get("size"),
                        "sha256": _hex_sha(before.get("sha256")),
                    }
                    if isinstance(before, dict)
                    else None
                ),
                "after": (
                    {
                        "size": after.get("size"),
                        "sha256": _hex_sha(after.get("sha256")),
                    }
                    if isinstance(after, dict)
                    else None
                ),
            }
        )
    return {
        "schemaVersion": EXPORT_SCHEMA_VERSION,
        "kind": CHANGES_KIND,
        "taskId": task.get("taskId"),
        "runId": run_id,
        "workspaceId": handle.workspace_id,
        "workspaceRev": diff.get("workspaceRev"),
        "baselineDigest": diff.get("baselineDigest"),
        "candidateDigest": diff.get("currentDigest"),
        "changeDigest": diff.get("changeDigest"),
        "counts": {
            "added": len(diff.get("added", [])),
            "modified": len(diff.get("modified", [])),
            "deleted": len(diff.get("deleted", [])),
            "total": len(diff.get("changes", [])),
        },
        "files": entries,
    }
