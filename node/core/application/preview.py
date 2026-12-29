"""Bounded, deterministic workspace preview for A1/A2 approval cards.

The preview is advisory UI/audit data only: it never grants permission and
never proves execution. A4 consumption still validates the approval binding
and observed workspace state. The preview is built from the managed working
copy against the immutable baseline manifest, is bounded in file count,
diff-line count and serialized size, redacts credential patterns, and omits
content for credential-bearing filenames.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from node.core.application.guard import derive_write_policy
from node.core.ports.workspace import WorkspaceHandle, WorkspacePort


SCHEMA_VERSION = "1"
MAX_PREVIEW_FILES = 24
MAX_DIFF_LINES_PER_FILE = 60
MAX_DIFF_LINE_CHARS = 240
MAX_PREVIEW_BYTES = 32 * 1024
MAX_FILE_BYTES = 256 * 1024

REDACTED = "[REDACTED]"
REDACTED_PRIVATE_KEY = "[REDACTED PRIVATE KEY]"
LINE_TRUNCATION_SUFFIX = "... [line truncated]"

_SENSITIVE_NAMES = frozenset(
    {
        ".env",
        ".htpasswd",
        ".netrc",
        ".npmrc",
        ".pypirc",
        "credentials",
        "credentials.json",
        "id_ed25519",
        "id_rsa",
        "secrets",
        "secrets.json",
        "secrets.yaml",
        "secrets.yml",
    }
)
_SENSITIVE_SUFFIXES = (
    ".env",
    ".jks",
    ".key",
    ".keystore",
    ".p12",
    ".pem",
    ".pfx",
    ".secret",
    ".secrets",
)

_PEM_BEGIN = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_PEM_END = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY-----")

_ASSIGNMENT_RE = re.compile(
    r"""(?ix)
    (?P<prefix>
      (?<![A-Za-z0-9_-])
      (?P<kquote>["']?)
      (?P<key>
        [A-Za-z0-9_-]*
        (?:TOKEN|SECRET|PASSWORD|PASSWD|API[_-]?KEY|APIKEY|ACCESS[_-]?KEY|
           PRIVATE[_-]?KEY|CREDENTIALS?)
        [A-Za-z0-9_-]*
      )
      (?P=kquote)
      (?![A-Za-z0-9_-])
      \s*[:=]\s*
    )
    (?P<value>"[^"\n]*"|'[^'\n]*'|[^\s,;]+)
    """
)

_TOKEN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{10,}\b"
        ),
        REDACTED,
    ),
    (
        re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
        REDACTED,
    ),
    (
        re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
        REDACTED,
    ),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), REDACTED),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), REDACTED),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), REDACTED),
    (re.compile(r"\bglpat-[A-Za-z0-9_-]{10,}\b"), REDACTED),
    (re.compile(r"\bnpm_[A-Za-z0-9]{20,}\b"), REDACTED),
    (re.compile(r"\bpypi-[A-Za-z0-9_-]{20,}\b"), REDACTED),
    (
        re.compile(
            r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\."
            r"[A-Za-z0-9_-]{5,}\b"
        ),
        REDACTED,
    ),
    (re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1" + REDACTED),
    (re.compile(r"(?i)\b(Basic\s+)[A-Za-z0-9+/=]{8,}"), r"\1" + REDACTED),
    (
        re.compile(
            r"(?i)([a-z][a-z0-9+.-]*://[^/\s:@]+:)([^@\s/]+)(@)"
        ),
        r"\1" + REDACTED + r"\3",
    ),
)


class PreviewBuildError(Exception):
    """Raised when a bounded preview cannot be produced safely."""


class _WorkspaceChangedDuringPreview(PreviewBuildError):
    pass


@dataclass(frozen=True)
class WorkspacePreviewResult:
    preview: dict[str, Any]
    workspace_rev: str
    baseline_digest: str | None
    content_digest: str


@dataclass
class _PreparedFile:
    base_entry: dict[str, Any]
    lines: list[tuple[str, int]] = field(default_factory=list)
    initial_truncated: bool = False
    withheld_redactions: int = 0

    def render(self, line_limit: int) -> tuple[dict[str, Any], int]:
        selected = self.lines[:line_limit] if line_limit > 0 else []
        redactions = sum(count for _line, count in selected)
        redactions += self.withheld_redactions
        truncated = self.initial_truncated or len(selected) < len(self.lines)
        entry = dict(self.base_entry)
        if truncated:
            entry["truncated"] = True
        if selected:
            entry["diff"] = "\n".join(line for line, _count in selected)
        return entry, redactions


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def compute_preview_digest(preview: Mapping[str, Any]) -> str:
    payload = {
        key: value
        for key, value in preview.items()
        if key not in {"generatedAt", "previewDigest"}
    }
    return "sha256:" + hashlib.sha256(
        canonical_json(payload).encode("utf-8")
    ).hexdigest()


def preview_serialized_size(preview: Mapping[str, Any]) -> int:
    return len(canonical_json(preview).encode("utf-8"))


def build_workspace_preview(
    *,
    workspace: WorkspaceHandle,
    workspace_manager: WorkspacePort,
    goal: Mapping[str, Any] | None,
    generated_at: str,
    max_files: int = MAX_PREVIEW_FILES,
    max_diff_lines: int = MAX_DIFF_LINES_PER_FILE,
    max_preview_bytes: int = MAX_PREVIEW_BYTES,
) -> WorkspacePreviewResult:
    """Build a bounded deterministic preview of workspace vs baseline."""

    if not isinstance(generated_at, str) or not generated_at:
        raise PreviewBuildError("generatedAt is required")
    if max_files < 0 or max_diff_lines < 0 or max_preview_bytes <= 0:
        raise PreviewBuildError("preview bounds must be non-negative")

    snapshot = workspace_manager.snapshot(workspace)
    baseline = workspace_manager.baseline_snapshot(workspace)
    workspace_rev = str(snapshot.get("workspaceRev") or "").strip()
    if not workspace_rev:
        workspace_rev = str(workspace.workspace_rev or "").strip()
    if not workspace_rev:
        raise PreviewBuildError("workspace revision is unavailable")
    baseline_digest_raw = snapshot.get("baselineDigest") or getattr(
        workspace, "baseline_digest", None
    )
    baseline_digest = (
        str(baseline_digest_raw)
        if isinstance(baseline_digest_raw, str) and baseline_digest_raw
        else None
    )
    content_digest = str(snapshot.get("manifestDigest") or "")
    if not content_digest:
        raise PreviewBuildError("workspace content digest is unavailable")

    baseline_map = _manifest_map(baseline)
    current_map = _manifest_map(snapshot.get("files") or [])
    added = sorted(set(current_map) - set(baseline_map))
    deleted = sorted(set(baseline_map) - set(current_map))
    modified = sorted(
        path
        for path in set(current_map) & set(baseline_map)
        if current_map[path].get("sha256") != baseline_map[path].get("sha256")
        or current_map[path].get("size") != baseline_map[path].get("size")
    )
    changed = sorted((set(added) | set(deleted) | set(modified)))
    valid_changed = [path for path in changed if _valid_preview_path(path)]
    invalid_skipped = len(valid_changed) != len(changed)
    selected_paths = valid_changed[:max_files]
    omitted_by_limit = len(valid_changed) > len(selected_paths)

    policy = None
    try:
        if isinstance(goal, Mapping):
            policy = derive_write_policy(goal)
    except (TypeError, ValueError):
        policy = None

    candidates: list[_PreparedFile] = []
    for path in selected_paths:
        old_entry = baseline_map.get(path)
        new_entry = current_map.get(path)
        if old_entry is None and new_entry is not None:
            status = "ADDED"
        elif new_entry is None and old_entry is not None:
            status = "DELETED"
        else:
            status = "MODIFIED"
        protected = bool(policy.is_denied_path(path)) if policy else False
        outside_allow = (
            not policy.is_allowed_path(path) if policy else True
        )
        base_entry = {
            "path": path,
            "status": status,
            "additions": 0,
            "deletions": 0,
            "binary": False,
            "protected": protected,
            "outsideAllow": outside_allow,
        }
        candidates.append(
            _prepare_file(
                workspace=workspace,
                path=path,
                status=status,
                old_entry=old_entry,
                new_entry=new_entry,
                base_entry=base_entry,
                max_diff_lines=max_diff_lines,
                max_file_bytes=MAX_FILE_BYTES,
            )
        )

    base = {
        "schemaVersion": SCHEMA_VERSION,
        "workspaceRev": workspace_rev,
        "baselineDigest": baseline_digest,
        "generatedAt": generated_at,
    }
    total_changed = len(valid_changed)
    always_truncated = invalid_skipped or omitted_by_limit
    line_limits = _line_limits(max_diff_lines)
    preview: dict[str, Any] | None = None
    for active_count in range(len(candidates), -1, -1):
        for line_limit in line_limits:
            preview = _render_preview(
                base=base,
                candidates=candidates[:active_count],
                line_limit=line_limit,
                file_count=total_changed,
                always_truncated=always_truncated,
            )
            if preview_serialized_size(preview) <= max_preview_bytes:
                return WorkspacePreviewResult(
                    preview=preview,
                    workspace_rev=workspace_rev,
                    baseline_digest=baseline_digest,
                    content_digest=content_digest,
                )
    raise PreviewBuildError(
        "workspace preview cannot fit within the configured byte bound"
    )


def _line_limits(max_diff_lines: int) -> list[int]:
    limits = [max_diff_lines]
    for candidate in (40, 24, 12, 6, 3, 1, 0):
        if candidate < max_diff_lines and candidate not in limits:
            limits.append(candidate)
    if 0 not in limits:
        limits.append(0)
    return limits


def _render_preview(
    *,
    base: Mapping[str, Any],
    candidates: list[_PreparedFile],
    line_limit: int,
    file_count: int,
    always_truncated: bool,
) -> dict[str, Any]:
    files: list[dict[str, Any]] = []
    redactions = 0
    file_truncated = False
    for candidate in candidates:
        entry, count = candidate.render(line_limit)
        files.append(entry)
        redactions += count
        if entry.get("truncated"):
            file_truncated = True
    truncated = bool(
        always_truncated or file_truncated or len(files) < file_count
    )
    preview: dict[str, Any] = {
        "schemaVersion": base["schemaVersion"],
        "workspaceRev": base["workspaceRev"],
        "generatedAt": base["generatedAt"],
        "files": files,
        "fileCount": file_count,
        "truncated": truncated,
        "redactions": redactions,
    }
    if base.get("baselineDigest"):
        preview["baselineDigest"] = base["baselineDigest"]
    preview["previewDigest"] = compute_preview_digest(preview)
    return preview


def _manifest_map(entries: Any) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    if not isinstance(entries, list):
        return result
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        path = entry.get("path")
        if isinstance(path, str) and path:
            result[path] = dict(entry)
    return result


def _valid_preview_path(path: str) -> bool:
    if not isinstance(path, str) or not (1 <= len(path) <= 512):
        return False
    if path.startswith("/") or "\\" in path:
        return False
    if any(char in path for char in ("\x00", "\r", "\n")):
        return False
    parts = path.split("/")
    return all(part not in {"", ".", ".."} for part in parts)


def _is_sensitive_path(path: str) -> bool:
    name = path.rsplit("/", 1)[-1].lower()
    if name in _SENSITIVE_NAMES or name.startswith(".env."):
        return True
    return name.endswith(_SENSITIVE_SUFFIXES)


def _sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _prepare_file(
    *,
    workspace: WorkspaceHandle,
    path: str,
    status: str,
    old_entry: Mapping[str, Any] | None,
    new_entry: Mapping[str, Any] | None,
    base_entry: dict[str, Any],
    max_diff_lines: int,
    max_file_bytes: int,
) -> _PreparedFile:
    if _is_sensitive_path(path):
        return _PreparedFile(
            base_entry=base_entry,
            initial_truncated=True,
            withheld_redactions=1,
        )

    old_size = _entry_size(old_entry)
    new_size = _entry_size(new_entry)
    if (old_size is not None and old_size > max_file_bytes) or (
        new_size is not None and new_size > max_file_bytes
    ):
        binary = _sample_binary(workspace, path, new_entry is not None)
        base_entry["binary"] = binary
        return _PreparedFile(base_entry=base_entry, initial_truncated=True)

    old_bytes: bytes | None = None
    new_bytes: bytes | None = None
    old_unavailable = False
    if status in {"MODIFIED", "DELETED"}:
        try:
            old_bytes = _read_baseline_file(
                workspace,
                path,
                None if old_entry is None else old_entry.get("sha256"),
            )
        except Exception:
            old_unavailable = True
    if status in {"MODIFIED", "ADDED"}:
        new_bytes = _read_current_file(
            workspace,
            path,
            None if new_entry is None else new_entry.get("sha256"),
        )

    if old_unavailable:
        base_entry["binary"] = _is_binary(new_bytes or b"")
        return _PreparedFile(base_entry=base_entry, initial_truncated=True)

    if (old_bytes is not None and _is_binary(old_bytes)) or (
        new_bytes is not None and _is_binary(new_bytes)
    ):
        base_entry["binary"] = True
        return _PreparedFile(base_entry=base_entry)

    old_text = old_bytes.decode("utf-8") if old_bytes is not None else ""
    new_text = new_bytes.decode("utf-8") if new_bytes is not None else ""
    old_lines = old_text.splitlines() if old_text else []
    new_lines = new_text.splitlines() if new_text else []
    diff_iter = difflib.unified_diff(
        old_lines,
        new_lines,
        fromfile=f"a/{path}",
        tofile=f"b/{path}",
        lineterm="",
    )
    additions = 0
    deletions = 0
    total_lines = 0
    collected: list[tuple[str, int]] = []
    line_truncated = False
    pem_open = False
    for raw_line in diff_iter:
        total_lines += 1
        if raw_line.startswith("+") and not raw_line.startswith("+++"):
            additions += 1
        elif raw_line.startswith("-") and not raw_line.startswith("---"):
            deletions += 1
        if len(collected) >= max_diff_lines:
            continue
        redacted, count = _redact_line(raw_line, pem_open)
        pem_open = _pem_state(raw_line, pem_open)
        if len(redacted) > MAX_DIFF_LINE_CHARS:
            keep = MAX_DIFF_LINE_CHARS - len(LINE_TRUNCATION_SUFFIX)
            redacted = redacted[:keep] + LINE_TRUNCATION_SUFFIX
            line_truncated = True
        collected.append((redacted, count))
    base_entry["additions"] = additions
    base_entry["deletions"] = deletions
    return _PreparedFile(
        base_entry=base_entry,
        lines=collected,
        initial_truncated=(
            total_lines > len(collected) or line_truncated
        ),
    )


def _entry_size(entry: Mapping[str, Any] | None) -> int | None:
    if not isinstance(entry, Mapping):
        return None
    size = entry.get("size")
    return size if isinstance(size, int) and size >= 0 else None


def _is_binary(data: bytes) -> bool:
    if not data:
        return False
    if b"\x00" in data:
        return True
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def _sample_binary(
    workspace: WorkspaceHandle,
    path: str,
    use_current: bool,
) -> bool:
    root = Path(
        workspace.working_copy if use_current else workspace.source_path
    ).expanduser().resolve()
    candidate = root / path
    try:
        if candidate.is_symlink() or not candidate.resolve().is_relative_to(root):
            return False
        with candidate.open("rb") as stream:
            sample = stream.read(8192)
    except OSError:
        return False
    return b"\x00" in sample


def _read_baseline_file(
    workspace: WorkspaceHandle,
    path: str,
    expected_sha: str | None,
) -> bytes:
    data = _read_relative(
        Path(workspace.source_path),
        path,
        expected_sha,
    )
    return data


def _read_current_file(
    workspace: WorkspaceHandle,
    path: str,
    expected_sha: str | None,
) -> bytes:
    try:
        return _read_relative(
            Path(workspace.working_copy),
            path,
            expected_sha,
        )
    except Exception as error:
        raise _WorkspaceChangedDuringPreview(
            f"workspace changed while building preview for {path}: {error}"
        ) from error


def _read_relative(
    root: Path,
    path: str,
    expected_sha: str | None,
) -> bytes:
    root_resolved = root.expanduser().resolve()
    candidate = root_resolved / path
    if candidate.is_symlink():
        raise PreviewBuildError(f"refusing symlink in preview: {path}")
    resolved = candidate.resolve(strict=True)
    if not resolved.is_relative_to(root_resolved):
        raise PreviewBuildError(f"path escapes preview root: {path}")
    data = resolved.read_bytes()
    if expected_sha and _sha256_bytes(data) != expected_sha:
        raise PreviewBuildError(f"content hash mismatch for {path}")
    return data


def _pem_state(line: str, pem_open: bool) -> bool:
    body = line[1:] if line[:1] in {"+", "-", " "} else line
    if pem_open:
        return not bool(_PEM_END.search(body))
    if _PEM_BEGIN.search(body):
        return not bool(_PEM_END.search(body))
    return False


def _redact_line(line: str, pem_open: bool) -> tuple[str, int]:
    marker = line[:1] if line[:1] in {"+", "-", " "} else ""
    body = line[1:] if marker else line
    if pem_open or _PEM_BEGIN.search(body):
        return marker + REDACTED_PRIVATE_KEY, 1

    body, count = _redact_assignments(body)
    for pattern, replacement in _TOKEN_PATTERNS:
        body, replacements = pattern.subn(replacement, body)
        count += replacements
    return marker + body, count


def _redact_assignments(text: str) -> tuple[str, int]:
    count = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal count
        value = match.group("value").strip("\"'")
        if value in {REDACTED, REDACTED_PRIVATE_KEY}:
            return match.group(0)
        count += 1
        return match.group("prefix") + REDACTED

    return _ASSIGNMENT_RE.sub(replace, text), count
