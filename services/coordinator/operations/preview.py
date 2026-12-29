"""Validate the workspace preview bound into evidence and approvals."""

from __future__ import annotations

from typing import Any

from ..service.rules import (
    MAX_WORKSPACE_PREVIEW_BASELINE_CHARS,
    MAX_WORKSPACE_PREVIEW_BYTES,
    MAX_WORKSPACE_PREVIEW_FILES,
    MAX_WORKSPACE_PREVIEW_PATH_CHARS,
    MAX_WORKSPACE_PREVIEW_REDACTION_CHARS,
    MAX_WORKSPACE_PREVIEW_REDACTION_ITEMS,
    PREVIEW_DIGEST_PATTERN,
    WORKSPACE_PREVIEW_ALLOWED_FIELDS,
    WORKSPACE_PREVIEW_FILE_ALLOWED_FIELDS,
    WORKSPACE_PREVIEW_FILE_REQUIRED_FIELDS,
    WORKSPACE_PREVIEW_FILE_STATUSES,
    WORKSPACE_PREVIEW_REQUIRED_FIELDS,
    WORKSPACE_PREVIEW_SCHEMA_VERSION,
)
from ..service.types import ValidationError
from ..service.values import _canonical_json, _digest, _parse_time


def _workspace_preview_digest(preview: dict[str, Any]) -> str:
    """Canonical preview digest excluding ``generatedAt`` and itself."""
    return _digest(
        {
            key: value
            for key, value in preview.items()
            if key not in {"generatedAt", "previewDigest"}
        }
    )


def _validate_preview_file(item: Any, *, label: str) -> None:
    if not isinstance(item, dict):
        raise ValidationError(f"{label} must be an object")
    unknown = sorted(
        (set(item) - WORKSPACE_PREVIEW_FILE_ALLOWED_FIELDS),
        key=str,
    )
    if unknown:
        raise ValidationError(
            f"{label} has unknown field(s): "
            + ", ".join(str(field) for field in unknown)
        )
    missing = sorted(WORKSPACE_PREVIEW_FILE_REQUIRED_FIELDS - set(item))
    if missing:
        raise ValidationError(f"{label} missing: " + ", ".join(missing))
    path = item["path"]
    if not isinstance(path, str) or not path:
        raise ValidationError(f"{label}.path must be a non-empty string")
    if len(path) > MAX_WORKSPACE_PREVIEW_PATH_CHARS:
        raise ValidationError(
            f"{label}.path exceeds {MAX_WORKSPACE_PREVIEW_PATH_CHARS} characters"
        )
    if any(char in path for char in ("\x00", "\r", "\n")):
        raise ValidationError(f"{label}.path contains control characters")
    if path.startswith("/") or "\\" in path:
        raise ValidationError(
            f"{label}.path must be a relative POSIX workspace path"
        )
    if any(segment == ".." for segment in path.split("/")):
        raise ValidationError(f"{label}.path must not contain '..' segments")
    status = item["status"]
    if (
        not isinstance(status, str)
        or status not in WORKSPACE_PREVIEW_FILE_STATUSES
    ):
        raise ValidationError(
            f"{label}.status must be ADDED, MODIFIED, DELETED or RENAMED"
        )
    for field in ("additions", "deletions"):
        value = item[field]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValidationError(
                f"{label}.{field} must be a non-negative integer"
            )
    for field in ("binary", "protected", "outsideAllow"):
        if not isinstance(item[field], bool):
            raise ValidationError(f"{label}.{field} must be a boolean")
    if (
        "truncated" in item
        and item["truncated"] is not None
        and not isinstance(item["truncated"], bool)
    ):
        raise ValidationError(f"{label}.truncated must be a boolean")
    if (
        "diff" in item
        and item["diff"] is not None
        and not isinstance(item["diff"], str)
    ):
        raise ValidationError(f"{label}.diff must be a string")


def _validate_workspace_preview(
    preview: Any,
    *,
    expected_workspace_rev: Any,
    require_digest: bool,
    label: str,
) -> None:
    """Validate the bounded advisory WorkspacePreview contract."""
    if not isinstance(preview, dict):
        raise ValidationError(f"{label} must be an object")
    try:
        canonical = _canonical_json(preview)
    except (TypeError, ValueError) as error:
        raise ValidationError(f"{label} must be JSON-serializable") from error
    if len(canonical.encode("utf-8")) > MAX_WORKSPACE_PREVIEW_BYTES:
        raise ValidationError(f"{label} exceeds the 64KB size limit")
    unknown = sorted(
        (set(preview) - WORKSPACE_PREVIEW_ALLOWED_FIELDS),
        key=str,
    )
    if unknown:
        raise ValidationError(
            f"{label} has unknown field(s): "
            + ", ".join(str(field) for field in unknown)
        )
    missing = sorted(WORKSPACE_PREVIEW_REQUIRED_FIELDS - set(preview))
    if require_digest and preview.get("previewDigest") is None:
        if "previewDigest" not in missing:
            missing.append("previewDigest")
            missing.sort()
    if missing:
        raise ValidationError(f"{label} missing: " + ", ".join(missing))
    if preview["schemaVersion"] != WORKSPACE_PREVIEW_SCHEMA_VERSION:
        raise ValidationError(f"{label}.schemaVersion must be \"1\"")
    if not isinstance(preview["workspaceRev"], str) or not preview["workspaceRev"]:
        raise ValidationError(f"{label}.workspaceRev must be a non-empty string")
    if not isinstance(expected_workspace_rev, str) or not expected_workspace_rev:
        raise ValidationError(
            f"{label}.workspaceRev cannot be validated without workspaceRev"
        )
    if preview["workspaceRev"] != expected_workspace_rev:
        raise ValidationError(
            f"{label}.workspaceRev does not match workspaceRev"
        )
    generated_at = preview["generatedAt"]
    if not isinstance(generated_at, str) or not generated_at.strip():
        raise ValidationError(f"{label}.generatedAt must be an ISO date-time")
    try:
        _parse_time(generated_at.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError as error:
        raise ValidationError(f"{label}.generatedAt must be an ISO date-time") from error
    if "baselineDigest" in preview and preview["baselineDigest"] is not None:
        baseline = preview["baselineDigest"]
        if (
            not isinstance(baseline, str)
            or not baseline
            or len(baseline) > MAX_WORKSPACE_PREVIEW_BASELINE_CHARS
            or "\r" in baseline
            or "\n" in baseline
        ):
            raise ValidationError(
                f"{label}.baselineDigest must be a non-empty string"
            )
    if "redactions" in preview and preview["redactions"] is not None:
        redactions = preview["redactions"]
        if isinstance(redactions, bool):
            raise ValidationError(
                f"{label}.redactions must be a non-negative integer or string list"
            )
        if isinstance(redactions, int):
            if redactions < 0:
                raise ValidationError(
                    f"{label}.redactions must be a non-negative integer or string list"
                )
        elif isinstance(redactions, list):
            if len(redactions) > MAX_WORKSPACE_PREVIEW_REDACTION_ITEMS:
                raise ValidationError(
                    f"{label}.redactions has too many entries"
                )
            for item in redactions:
                if (
                    not isinstance(item, str)
                    or not item
                    or len(item) > MAX_WORKSPACE_PREVIEW_REDACTION_CHARS
                    or "\r" in item
                    or "\n" in item
                ):
                    raise ValidationError(
                        f"{label}.redactions entries must be short strings"
                    )
        else:
            raise ValidationError(
                f"{label}.redactions must be a non-negative integer or string list"
            )
    files = preview["files"]
    if not isinstance(files, list):
        raise ValidationError(f"{label}.files must be an array")
    if len(files) > MAX_WORKSPACE_PREVIEW_FILES:
        raise ValidationError(
            f"{label}.files exceeds {MAX_WORKSPACE_PREVIEW_FILES} entries"
        )
    for index, item in enumerate(files):
        _validate_preview_file(item, label=f"{label}.files[{index}]")
    truncated = preview["truncated"]
    if not isinstance(truncated, bool):
        raise ValidationError(f"{label}.truncated must be a boolean")
    file_count = preview["fileCount"]
    if isinstance(file_count, bool) or not isinstance(file_count, int) or file_count < 0:
        raise ValidationError(f"{label}.fileCount must be a non-negative integer")
    if file_count < len(files):
        raise ValidationError(
            f"{label}.fileCount must be >= the number of files entries"
        )
    if not truncated and file_count != len(files):
        raise ValidationError(
            f"{label}.fileCount must equal len(files) unless truncated is true"
        )
    if preview.get("previewDigest") is not None:
        digest = preview["previewDigest"]
        if not isinstance(digest, str) or PREVIEW_DIGEST_PATTERN.fullmatch(digest) is None:
            raise ValidationError(
                f"{label}.previewDigest must be sha256:<64 lowercase hex>"
            )
        if digest != _workspace_preview_digest(preview):
            raise ValidationError(
                f"{label}.previewDigest does not match preview content"
            )
    elif require_digest:
        raise ValidationError(f"{label}.previewDigest is required")
