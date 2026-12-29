"""Structured reviewer annotations for A3 decisions (5B v0, Stage 15A).

Annotations are immutable reviewer data attached to a decision; they never
change approval/choice/guard/state-machine authority and are not delivered to
nodes in v0.

Pinned input shape (``ApprovalDecisionRequest.annotations``)::

    [{path, side, line, endLine?, hunk?, body, previewDigest?}]

Validation/normalization rules:

* omitted/null/[] => no annotations (empty list); the A3 idempotency digest is
  **unchanged from pre-5B** in that case;
* at most 20 entries, strict objects with exactly the seven keys above;
* ``path``: trimmed, 1..512 chars, no C0/DEL/C1 controls, repo-relative (no
  leading ``/``, no ``\\``, no empty/``.``/``..`` segments);
* ``side``: exactly ``old`` or ``new``;
* ``line``: int (not bool) 1..1_000_000; ``endLine`` optional int in the same
  range and >= line (defaults to line; null is invalid);
* ``hunk``: optional string|null; CRLF/CR->LF, controls except newline/tab
  stripped, trimmed, <=512; blank -> null;
* ``body``: required string, same normalization, 1..500 chars (length is
  measured after normalization);
* ``previewDigest``: optional string|null matching ``sha256:<64 lowercase>``;
  when supplied it must equal the approval's
  ``boundFacts.preview.previewDigest`` (missing/unverifiable => 422);
* canonical UTF-8 JSON of the normalized array (all seven fields present;
  ``sort_keys=True, separators=(",", ":"), ensure_ascii=False``) <= 16384
  bytes.

Any violation is an ``InvalidApprovalAnnotation`` (``ValueError``), mapped by
the service to ``422 VALIDATION_ERROR`` before any write.
"""

from __future__ import annotations

import json
import re
from typing import Any, Mapping, Sequence

MAX_APPROVALS_ANNOTATIONS = 20
MAX_ANNOTATION_BODY_CHARS = 500
MAX_ANNOTATION_PATH_CHARS = 512
MAX_ANNOTATION_HUNK_CHARS = 512
MAX_ANNOTATION_LINE = 1_000_000
MAX_ANNOTATIONS_CANONICAL_BYTES = 16 * 1024
ANNOTATION_SIDES = ("old", "new")
ANNOTATION_FIELDS = (
    "path",
    "side",
    "line",
    "endLine",
    "hunk",
    "body",
    "previewDigest",
)
_ANNOTATION_FIELD_SET = frozenset(ANNOTATION_FIELDS)
PREVIEW_DIGEST_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")
_PREVIEW_HUNK_HEADER_PATTERN = re.compile(
    r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@"
)
_PREVIEW_DIFF_META_PREFIXES = (
    "diff --git ",
    "index ",
    "--- ",
    "+++ ",
    "new file mode ",
    "deleted file mode ",
    "old mode ",
    "new mode ",
    "similarity index ",
    "dissimilarity index ",
    "rename from ",
    "rename to ",
    "copy from ",
    "copy to ",
)


class InvalidApprovalAnnotation(ValueError):
    """Raised for an invalid annotations payload (mapped to 422)."""


def _safe_field_name(value: Any) -> str:
    """Render an unknown field name without lone surrogates (error safe)."""
    return str(value).encode("utf-8", errors="replace").decode("utf-8")


def _strip_controls_and_trim(value: str) -> str:
    """Same text normalization as reviewer reasons (see approval_reason.py)."""
    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = "".join(
        ch
        if ch in {"\n", "\t"}
        else (
            ""
            if (ord(ch) < 32 or 127 <= ord(ch) <= 159)
            else ch
        )
        for ch in normalized
    )
    return cleaned.strip()


def _normalize_path(value: Any, index: int) -> str:
    label = f"annotations[{index}].path"
    if not isinstance(value, str):
        raise InvalidApprovalAnnotation(f"{label} must be a string")
    text = value.strip()
    if not text:
        raise InvalidApprovalAnnotation(
            f"{label} must not be empty"
        )
    if len(text) > MAX_ANNOTATION_PATH_CHARS:
        raise InvalidApprovalAnnotation(
            f"{label} must be at most {MAX_ANNOTATION_PATH_CHARS} characters"
        )
    for ch in text:
        if ord(ch) < 32 or 127 <= ord(ch) <= 159:
            raise InvalidApprovalAnnotation(
                f"{label} must not contain control characters"
            )
    if text.startswith("/") or "\\" in text:
        raise InvalidApprovalAnnotation(
            f"{label} must be a repo-relative path"
        )
    segments = text.split("/")
    if any(segment in {"", ".", ".."} for segment in segments):
        raise InvalidApprovalAnnotation(
            f"{label} must be a normalized repo-relative path"
        )
    return text


def _normalize_hunk(value: Any, index: int) -> str | None:
    label = f"annotations[{index}].hunk"
    if value is None:
        return None
    if not isinstance(value, str):
        raise InvalidApprovalAnnotation(f"{label} must be a string or null")
    text = _strip_controls_and_trim(value)
    if not text:
        return None
    if len(text) > MAX_ANNOTATION_HUNK_CHARS:
        raise InvalidApprovalAnnotation(
            f"{label} must be at most {MAX_ANNOTATION_HUNK_CHARS} characters"
        )
    return text


def _normalize_body(value: Any, index: int) -> str:
    label = f"annotations[{index}].body"
    if not isinstance(value, str):
        raise InvalidApprovalAnnotation(f"{label} must be a string")
    text = _strip_controls_and_trim(value)
    if not text:
        raise InvalidApprovalAnnotation(
            f"{label} must not be empty"
        )
    if len(text) > MAX_ANNOTATION_BODY_CHARS:
        raise InvalidApprovalAnnotation(
            f"{label} must be at most {MAX_ANNOTATION_BODY_CHARS} characters"
        )
    return text


def _normalize_preview_digest(value: Any, index: int) -> str | None:
    label = f"annotations[{index}].previewDigest"
    if value is None:
        return None
    if not isinstance(value, str) or PREVIEW_DIGEST_PATTERN.fullmatch(value) is None:
        raise InvalidApprovalAnnotation(
            f"{label} must be sha256:<64 lowercase hex>"
        )
    return value


def normalize_approval_annotations(value: Any) -> list[dict[str, Any]]:
    """Validate and normalize the A3 ``annotations`` input.

    Returns a new list of normalized dicts (all seven fields present) or []
    for omitted/null/empty. Raises ``InvalidApprovalAnnotation`` on any
    invalid input. Does not mutate the input.
    """
    if value is None:
        return []
    if not isinstance(value, list):
        raise InvalidApprovalAnnotation(
            "annotations must be an array or null"
        )
    if len(value) > MAX_APPROVALS_ANNOTATIONS:
        raise InvalidApprovalAnnotation(
            f"annotations must contain at most {MAX_APPROVALS_ANNOTATIONS} entries"
        )
    normalized: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise InvalidApprovalAnnotation(
                f"annotations[{index}] must be an object"
            )
        unknown = sorted(
            _safe_field_name(key)
            for key in item.keys()
            if key not in _ANNOTATION_FIELD_SET
        )
        if unknown:
            raise InvalidApprovalAnnotation(
                f"annotations[{index}] has unknown field(s): "
                + ", ".join(unknown)
            )
        path = _normalize_path(item.get("path"), index)
        side = item.get("side")
        if side not in ANNOTATION_SIDES:
            raise InvalidApprovalAnnotation(
                f"annotations[{index}].side must be 'old' or 'new'"
            )
        line = item.get("line")
        if (
            isinstance(line, bool)
            or not isinstance(line, int)
            or not 1 <= line <= MAX_ANNOTATION_LINE
        ):
            raise InvalidApprovalAnnotation(
                f"annotations[{index}].line must be an integer between 1 and "
                f"{MAX_ANNOTATION_LINE}"
            )
        if "endLine" in item:
            end_line = item.get("endLine")
            if (
                isinstance(end_line, bool)
                or not isinstance(end_line, int)
                or not line <= end_line <= MAX_ANNOTATION_LINE
            ):
                raise InvalidApprovalAnnotation(
                    f"annotations[{index}].endLine must be an integer >= line "
                    f"and <= {MAX_ANNOTATION_LINE}"
                )
        else:
            end_line = line
        hunk = _normalize_hunk(item.get("hunk"), index)
        body = _normalize_body(item.get("body"), index)
        preview_digest = _normalize_preview_digest(
            item.get("previewDigest"), index
        )
        normalized.append(
            {
                "path": path,
                "side": side,
                "line": line,
                "endLine": end_line,
                "hunk": hunk,
                "body": body,
                "previewDigest": preview_digest,
            }
        )
    try:
        canonical = canonical_annotation_json(normalized)
        canonical_bytes = canonical.encode("utf-8")
    except UnicodeEncodeError as error:
        # json.loads accepts lone UTF-16 surrogate escapes (e.g. "\ud800");
        # they cannot be encoded as UTF-8 for storage/digesting. Fail closed
        # as a normal validation error instead of surfacing a 500.
        raise InvalidApprovalAnnotation(
            "annotations must contain valid UTF-8 text"
        ) from error
    if len(canonical_bytes) > MAX_ANNOTATIONS_CANONICAL_BYTES:
        raise InvalidApprovalAnnotation(
            "annotations canonical JSON must be at most "
            f"{MAX_ANNOTATIONS_CANONICAL_BYTES} bytes"
        )
    return normalized


def canonical_annotation_json(annotations: Sequence[Mapping[str, Any]]) -> str:
    """Canonical JSON used both for storage and for the 16KB size bound."""
    return json.dumps(
        list(annotations),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def stored_annotations(raw: Any) -> list[dict[str, Any]]:
    """Read stored ``annotations_json`` defensively (old DB/corrupt => [])."""
    if raw is None or raw == "":
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    try:
        return normalize_approval_annotations(parsed)
    except (InvalidApprovalAnnotation, UnicodeError):
        return []


def validate_annotation_preview_bindings(
    annotations: Sequence[Mapping[str, Any]],
    approval_preview_digest: str | None,
) -> None:
    """Fail closed when a supplied previewDigest cannot be verified/matched."""
    for index, annotation in enumerate(annotations):
        digest = annotation.get("previewDigest")
        if digest is None:
            continue
        label = f"annotations[{index}].previewDigest"
        if not isinstance(approval_preview_digest, str) or (
            PREVIEW_DIGEST_PATTERN.fullmatch(approval_preview_digest) is None
        ):
            raise InvalidApprovalAnnotation(
                f"{label} cannot be verified for this approval (no preview "
                "digest on the approval)"
            )
        if digest != approval_preview_digest:
            raise InvalidApprovalAnnotation(
                f"{label} does not match the approval preview"
            )


def annotation_view_entries(
    annotations: Any,
    actor: Any,
) -> list[dict[str, Any]]:
    """Project stored 7-field annotations for views with actor + 1..N seq.

    This is a view-only projection: stored annotations_json and the A3
    idempotency digest still contain exactly the seven stored fields.
    """
    if not isinstance(annotations, list):
        return []
    entries: list[dict[str, Any]] = []
    for index, annotation in enumerate(annotations):
        if not isinstance(annotation, Mapping):
            continue
        entry = dict(annotation)
        entry["actor"] = actor
        entry["seq"] = index + 1
        entries.append(entry)
    return entries


def _parse_preview_diff(
    diff: str,
) -> tuple[set[int], set[int], list[tuple[str, str]]]:
    """Parse a preview file's bounded unified diff.

    Returns ``(valid_old_lines, valid_new_lines, hunk_headers)``. Valid line
    sets are derived from the actual hunk rows starting at each header's
    advertised starts: context lines are valid on both sides, removed lines
    on old, added lines on new. Declared hunk counts are deliberately not
    treated as a hard invariant: Stage 7 fixtures and web-parsed previews can
    carry approximate counts while still exposing real rows. Missing rows
    never become valid anchors; file/preview truncation flags are checked
    separately and fail closed. Hunk headers are returned as
    ``(normalized_full_header, normalized_locator_prefix)`` so callers can
    accept the locator emitted by the web client as well as the full header.
    """
    lines = diff.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while lines and lines[-1] == "":
        lines.pop()
    valid_old: set[int] = set()
    valid_new: set[int] = set()
    headers: list[tuple[str, str]] = []
    in_hunk = False
    old_line = 0
    new_line = 0
    for raw in lines:
        if raw.startswith("@@"):
            match = _PREVIEW_HUNK_HEADER_PATTERN.match(raw)
            if match is None:
                raise InvalidApprovalAnnotation(
                    "annotations cannot be verified: approval preview diff "
                    "has a malformed hunk header"
                )
            old_start = int(match.group(1))
            old_count = int(match.group(2)) if match.group(2) is not None else 1
            new_start = int(match.group(3))
            new_count = int(match.group(4)) if match.group(4) is not None else 1
            if (old_count > 0 and old_start < 1) or (
                new_count > 0 and new_start < 1
            ):
                raise InvalidApprovalAnnotation(
                    "annotations cannot be verified: approval preview diff "
                    "has an invalid hunk range"
                )
            normalized = _strip_controls_and_trim(raw)
            locator_match = _PREVIEW_HUNK_HEADER_PATTERN.match(normalized)
            locator = (
                locator_match.group(0)
                if locator_match is not None
                else normalized
            )
            headers.append(
                (normalized, _strip_controls_and_trim(locator))
            )
            old_line = old_start
            new_line = new_start
            in_hunk = True
            continue
        if not in_hunk:
            if raw == "":
                continue
            if raw.startswith("Binary files ") or raw.startswith(
                "GIT binary patch"
            ):
                raise InvalidApprovalAnnotation(
                    "annotations cannot be verified: approval preview diff "
                    "is binary"
                )
            if raw.startswith(_PREVIEW_DIFF_META_PREFIXES):
                continue
            raise InvalidApprovalAnnotation(
                "annotations cannot be verified: approval preview diff is "
                "malformed"
            )
        if raw == "\\ No newline at end of file":
            continue
        if raw == "":
            raise InvalidApprovalAnnotation(
                "annotations cannot be verified: approval preview diff is "
                "malformed"
            )
        marker = raw[0]
        if marker == " ":
            if old_line < 1 or new_line < 1:
                raise InvalidApprovalAnnotation(
                    "annotations cannot be verified: approval preview diff "
                    "has an invalid line range"
                )
            valid_old.add(old_line)
            valid_new.add(new_line)
            old_line += 1
            new_line += 1
        elif marker == "-":
            if old_line < 1:
                raise InvalidApprovalAnnotation(
                    "annotations cannot be verified: approval preview diff "
                    "has an invalid line range"
                )
            valid_old.add(old_line)
            old_line += 1
        elif marker == "+":
            if new_line < 1:
                raise InvalidApprovalAnnotation(
                    "annotations cannot be verified: approval preview diff "
                    "has an invalid line range"
                )
            valid_new.add(new_line)
            new_line += 1
        else:
            raise InvalidApprovalAnnotation(
                "annotations cannot be verified: approval preview diff is "
                "malformed"
            )
    if not headers:
        raise InvalidApprovalAnnotation(
            "annotations cannot be verified: approval preview diff has no "
            "hunks"
        )
    return valid_old, valid_new, headers


def validate_annotation_preview_membership(
    annotations: Sequence[Mapping[str, Any]],
    preview: Any,
) -> None:
    """Verify annotation anchors belong to the approval's bound preview.

    Applied only when the approval actually carries ``boundFacts.preview``;
    approvals without a preview keep the Stage 15 format-only behaviour.
    Fail closed (InvalidApprovalAnnotation -> 422) for binary/truncated/no-
    diff/malformed preview files, unknown paths, invalid sides/ranges and
    hunk headers that do not occur in the file diff. Error messages never
    echo untrusted annotation text.
    """
    if not annotations:
        return
    if not isinstance(preview, dict):
        raise InvalidApprovalAnnotation(
            "annotations cannot be verified: approval preview is invalid"
        )
    if preview.get("truncated") is True:
        raise InvalidApprovalAnnotation(
            "annotations cannot be verified: approval preview is truncated"
        )
    files = preview.get("files")
    if not isinstance(files, list):
        raise InvalidApprovalAnnotation(
            "annotations cannot be verified: approval preview files are invalid"
        )
    files_by_path: dict[str, Mapping[str, Any]] = {}
    for item in files:
        if not isinstance(item, Mapping) or not isinstance(
            item.get("path"), str
        ):
            raise InvalidApprovalAnnotation(
                "annotations cannot be verified: approval preview file is invalid"
            )
        files_by_path.setdefault(item["path"], item)

    parsed_cache: dict[str, tuple[set[int], set[int], list[tuple[str, str]]]] = {}
    for index, annotation in enumerate(annotations):
        path = annotation["path"]
        file = files_by_path.get(path)
        if file is None:
            raise InvalidApprovalAnnotation(
                f"annotations[{index}].path is not in the approval preview"
            )
        if file.get("binary") is True:
            raise InvalidApprovalAnnotation(
                "annotations cannot be verified: approval preview file is binary"
            )
        if file.get("truncated") is not False and file.get("truncated") is not None:
            raise InvalidApprovalAnnotation(
                "annotations cannot be verified: approval preview file is truncated"
            )
        status = file.get("status")
        if status not in {"ADDED", "MODIFIED", "DELETED", "RENAMED"}:
            raise InvalidApprovalAnnotation(
                "annotations cannot be verified: approval preview file status "
                "is invalid"
            )
        diff = file.get("diff")
        if not isinstance(diff, str) or not diff.strip():
            raise InvalidApprovalAnnotation(
                "annotations cannot be verified: approval preview file has no diff"
            )
        if path not in parsed_cache:
            parsed_cache[path] = _parse_preview_diff(diff)
        valid_old, valid_new, headers = parsed_cache[path]
        side = annotation["side"]
        if status == "ADDED" and side == "old":
            raise InvalidApprovalAnnotation(
                f"annotations[{index}].side is not valid for an ADDED "
                "preview file"
            )
        if status == "DELETED" and side == "new":
            raise InvalidApprovalAnnotation(
                f"annotations[{index}].side is not valid for a DELETED "
                "preview file"
            )
        hunk = annotation.get("hunk")
        if hunk:
            if not any(
                hunk == normalized_header or hunk == locator
                for normalized_header, locator in headers
            ):
                raise InvalidApprovalAnnotation(
                    f"annotations[{index}].hunk does not match the approval "
                    "preview diff"
                )
        if status == "ADDED":
            valid_old = set()
        elif status == "DELETED":
            valid_new = set()
        valid = valid_old if side == "old" else valid_new
        line = annotation["line"]
        end_line = annotation["endLine"]
        if (
            line not in valid
            or end_line not in valid
            or sum(1 for number in valid if line <= number <= end_line)
            != end_line - line + 1
        ):
            raise InvalidApprovalAnnotation(
                f"annotations[{index}].line/endLine are not valid {side}-side "
                "diff lines in the approval preview"
            )
