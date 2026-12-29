"""Bundle encoding, atomic text output and export parsing/loading.

Handles the JSON/JSONL wire forms and the verified load path used by
retention/replay tooling. Output writes are atomic (temp file + replace).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping

from .bundle import verify_bundle_digest
from .common import SCHEMA, AuditToolError, canonical_json


def encode_bundle(bundle: Mapping[str, Any], *, fmt: str) -> str:
    if fmt == "json":
        return json.dumps(bundle, indent=2, ensure_ascii=False) + "\n"
    if fmt == "jsonl":
        lines = [
            canonical_json(
                {
                    "recordType": "manifest",
                    "manifest": bundle["manifest"],
                    "bundleDigest": bundle["bundleDigest"],
                }
            )
        ]
        for task_bundle in bundle["tasks"]:
            lines.append(
                canonical_json(
                    {
                        "recordType": "task",
                        "task": task_bundle,
                    }
                )
            )
        return "\n".join(lines) + "\n"
    raise AuditToolError(f"unsupported output format: {fmt!r}")


def _write_text(text: str, out_path: str | os.PathLike[str] | None) -> None:
    if out_path is None or os.fspath(out_path) == "-":
        sys.stdout.write(text)
        sys.stdout.flush()
        return
    path = Path(os.fspath(out_path)).expanduser()
    if path.exists() and path.is_dir():
        raise AuditToolError(f"output path is a directory: {path}")
    parent = path.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise AuditToolError(f"cannot create output directory: {error}") from error
    temp_name: str | None = None
    try:
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{path.name}.",
            dir=str(parent),
            text=True,
        )
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
        temp_name = None
    except OSError as error:
        raise AuditToolError(f"cannot write output file: {error}") from error
    finally:
        if temp_name is not None:
            try:
                os.unlink(temp_name)
            except OSError:
                pass


def _same_path(left: str | os.PathLike[str], right: str | os.PathLike[str]) -> bool:
    try:
        return Path(os.fspath(left)).expanduser().resolve() == Path(
            os.fspath(right)
        ).expanduser().resolve()
    except (OSError, ValueError):
        return False


def _parse_export_text(text: str, *, source: str) -> dict[str, Any]:
    stripped = text.strip()
    if not stripped:
        raise AuditToolError(f"export file is empty: {source}")
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        parsed = None
    if (
        isinstance(parsed, dict)
        and isinstance(parsed.get("manifest"), dict)
        and isinstance(parsed.get("tasks"), list)
    ):
        return parsed
    if isinstance(parsed, dict) and parsed.get("recordType") != "manifest":
        raise AuditToolError(f"export file is not an audit bundle: {source}")
    try:
        lines = (
            [parsed]
            if isinstance(parsed, dict)
            else [
                json.loads(line)
                for line in stripped.splitlines()
                if line.strip()
            ]
        )
    except json.JSONDecodeError as error:
        raise AuditToolError(f"export file is not valid JSON/JSONL: {source}") from error
    if not lines or not isinstance(lines[0], dict) or lines[0].get("recordType") != "manifest":
        raise AuditToolError(
            f"JSONL export must start with a manifest record: {source}"
        )
    manifest = lines[0].get("manifest")
    digest = lines[0].get("bundleDigest")
    tasks: list[Any] = []
    for line in lines[1:]:
        if not isinstance(line, dict) or line.get("recordType") != "task":
            raise AuditToolError(
                f"unexpected JSONL record in export: {source}"
            )
        tasks.append(line.get("task"))
    return {
        "manifest": manifest,
        "tasks": tasks,
        "bundleDigest": digest,
    }


def load_export_file(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Load and cryptographically verify a JSON or JSONL export file."""
    if not isinstance(path, (str, os.PathLike)):
        raise AuditToolError("export path must be a filesystem path")
    raw = os.fspath(path)
    export_path = Path(raw).expanduser()
    if not export_path.exists():
        raise AuditToolError(f"export file not found: {raw}")
    if not export_path.is_file():
        raise AuditToolError(f"export path is not a regular file: {raw}")
    try:
        text = export_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise AuditToolError(f"cannot read export file: {raw}") from error
    bundle = _parse_export_text(text, source=raw)
    manifest = bundle.get("manifest")
    if not isinstance(manifest, dict):
        raise AuditToolError(f"export manifest is missing or invalid: {raw}")
    if manifest.get("schema") != SCHEMA:
        raise AuditToolError(
            f"unsupported export schema {manifest.get('schema')!r}: {raw}"
        )
    if not isinstance(bundle.get("tasks"), list):
        raise AuditToolError(f"export tasks list is missing or invalid: {raw}")
    if not verify_bundle_digest(bundle):
        raise AuditToolError(f"export bundle digest verification failed: {raw}")
    return bundle
