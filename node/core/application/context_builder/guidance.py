"""Sanitize, render and redact bounded A3 reviewer guidance.

Part of the :mod:`node.core.application.context_builder` package. Reviewer
reasons and annotations are untrusted advisory text bounded and sanitized
defensively on the node; they never expand permissions or override P0
authorization. Every name is re-exported by the package facade for backwards
compatibility.
"""

from __future__ import annotations

from typing import Any, Mapping

from node.core.application.context_builder.common import (
    APPROVAL_ANNOTATIONS_HEADER,
    APPROVAL_ANNOTATIONS_REDACTION,
    APPROVAL_ANNOTATION_BODY_MAX_CHARS,
    APPROVAL_ANNOTATION_HUNK_MAX_CHARS,
    APPROVAL_ANNOTATION_LINE_MAX,
    APPROVAL_ANNOTATION_MAX_COUNT,
    APPROVAL_ANNOTATION_PATH_MAX_CHARS,
    APPROVAL_GUIDANCE_HEADER,
    APPROVAL_GUIDANCE_MAX_CHARS,
    APPROVAL_GUIDANCE_REDACTION,
    _GUIDANCE_CHOICES,
)


def sanitize_approval_reason(
    value: Any,
    *,
    max_chars: int = APPROVAL_GUIDANCE_MAX_CHARS,
) -> str | None:
    """Normalize and bound untrusted A3 reviewer reason text for a prompt.

    CRLF/CR become LF, NUL/control characters are stripped except newline/tab,
    outer whitespace is trimmed, and over-long text is truncated with ``...``
    so the returned text is at most ``max_chars`` characters. Empty/blank or
    non-string values return ``None``. This is presentation only: it never
    affects write policy, guards, approvals or task state.
    """
    if not isinstance(value, str):
        return None
    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = "".join(
        ch
        if ch in {"\n", "\t"}
        else ("" if (ord(ch) < 32 or 127 <= ord(ch) <= 159) else ch)
        for ch in normalized
    ).strip()
    if not cleaned:
        return None
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars <= 3:
        return "." * max_chars
    return cleaned[: max_chars - 3].rstrip() + "..."


def _latest_guidance_decision(
    approval: Mapping[str, Any] | None,
) -> Mapping[str, Any] | None:
    """Return the latest decision matching the approval's guidance choice.

    Annotations were added in Stage 15; legacy/old payloads may have no
    ``decisions`` (or a synthesized decision with ``annotations: []``), so no
    annotations block is produced for them. Only a latest decision whose
    choice matches the approval choice is eligible; ACCEPT/CANCEL/other
    choices never deliver annotations.
    """

    if not isinstance(approval, Mapping):
        return None
    choice = approval.get("choice")
    if not isinstance(choice, str) or choice not in _GUIDANCE_CHOICES:
        return None
    decisions = approval.get("decisions")
    if not isinstance(decisions, list) or not decisions:
        return None
    latest = decisions[-1]
    if not isinstance(latest, Mapping):
        return None
    if latest.get("choice") != choice:
        return None
    return latest


def _sanitize_annotation_path(value: Any) -> str | None:
    """Defensive repo-relative path validation for untrusted annotations."""

    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > APPROVAL_ANNOTATION_PATH_MAX_CHARS:
        return None
    if any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in text):
        return None
    if text.startswith("/") or "\\" in text:
        return None
    if any(part in {"", ".", ".."} for part in text.split("/")):
        return None
    return text


def _annotation_line(value: Any) -> int | None:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value <= APPROVAL_ANNOTATION_LINE_MAX
    ):
        return None
    return value


def _sanitize_annotation_hunk(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = sanitize_approval_reason(
        value,
        max_chars=APPROVAL_ANNOTATION_HUNK_MAX_CHARS,
    )
    if text is None:
        return None
    # Keep the anchor metadata single-line so an untrusted hunk cannot start a
    # new top-level header line in the prompt.
    single = " ".join(text.replace("\t", " ").split())
    return single or None


def _normalized_guidance_annotations(
    approval: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """Return the bounded, sanitized latest-decision annotations for a prompt."""

    latest = _latest_guidance_decision(approval)
    if latest is None:
        return []
    raw = latest.get("annotations")
    if not isinstance(raw, list) or not raw:
        return []
    cleaned: list[dict[str, Any]] = []
    for item in raw:
        if len(cleaned) >= APPROVAL_ANNOTATION_MAX_COUNT:
            break
        if not isinstance(item, Mapping):
            continue
        path = _sanitize_annotation_path(item.get("path"))
        line = _annotation_line(item.get("line"))
        if path is None or line is None:
            continue
        end_line = _annotation_line(item.get("endLine"))
        if end_line is None or end_line < line:
            end_line = line
        body = sanitize_approval_reason(
            item.get("body"),
            max_chars=APPROVAL_ANNOTATION_BODY_MAX_CHARS,
        )
        if body is None:
            continue
        side = item.get("side")
        if side not in {"old", "new"}:
            side = None
        hunk = _sanitize_annotation_hunk(item.get("hunk"))
        cleaned.append(
            {
                "path": path,
                "line": line,
                "endLine": end_line,
                "side": side,
                "hunk": hunk,
                "body": body,
            }
        )
    return cleaned


def approval_annotations_block(
    approval: Mapping[str, Any] | None,
) -> str | None:
    """Return the bounded untrusted annotations block for CORRECT/RETURN only.

    Each entry contains only the anchor (``path:Lx[-Ly]`` plus optional side/
    hunk) and the body; bodies are control-sanitized/truncated to 500 chars and
    every body line is indented so it cannot masquerade as a top-level header.
    At most 20 valid annotations are included, in stable decision-array order.
    """

    if not isinstance(approval, Mapping):
        return None
    choice = approval.get("choice")
    if not isinstance(choice, str) or choice not in _GUIDANCE_CHOICES:
        return None
    cleaned = _normalized_guidance_annotations(approval)
    if not cleaned:
        return None
    lines = [APPROVAL_ANNOTATIONS_HEADER]
    for index, item in enumerate(cleaned, start=1):
        anchor = f"{item['path']}:L{item['line']}"
        if item["endLine"] != item["line"]:
            anchor += f"-L{item['endLine']}"
        parts = [f"[{index}] {anchor}"]
        if item["side"] is not None:
            parts.append(f"side: {item['side']}")
        if item["hunk"] is not None:
            parts.append(f"hunk: {item['hunk']}")
        lines.append(" | ".join(parts))
        for body_line in item["body"].split("\n"):
            lines.append("    " + body_line)
    return "\n".join(lines)


def approval_guidance_metadata(
    approval: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Safe metadata for evidence/events (never annotation body or reason)."""

    reason = (
        sanitize_approval_reason(approval.get("decisionReason"))
        if isinstance(approval, Mapping)
        else None
    )
    annotations = _normalized_guidance_annotations(approval)
    return {
        "reasonPresent": reason is not None,
        "reasonLength": len(reason) if reason is not None else 0,
        "annotationsPresent": bool(annotations),
        "annotationsCount": len(annotations),
        "annotationsBodyChars": sum(len(item["body"]) for item in annotations),
    }


def approval_guidance_block(approval: Mapping[str, Any] | None) -> str | None:
    """Return the bounded guidance block for CORRECT/RETURN decisions only.

    Reason-only output is byte-identical to the pre-5B Stage 7B block. If the
    latest decision carries valid annotations, a separate untrusted annotations
    section is appended; without annotations (or for legacy/old payloads)
    nothing changes. ACCEPT/CANCEL/other choices never include annotations.
    """

    if not isinstance(approval, Mapping):
        return None
    choice = approval.get("choice")
    if not isinstance(choice, str) or choice not in _GUIDANCE_CHOICES:
        return None
    reason = sanitize_approval_reason(approval.get("decisionReason"))
    annotations_block = approval_annotations_block(approval)
    if reason is None and annotations_block is None:
        return None
    parts: list[str] = []
    if reason is not None:
        parts.append(f"{APPROVAL_GUIDANCE_HEADER}\n{reason}")
    if annotations_block is not None:
        parts.append(annotations_block)
    return "\n\n".join(parts)


def redact_approval_guidance(
    prompt: str,
    approval: Mapping[str, Any] | None,
) -> tuple[str, bool, int]:
    """Redact reviewer guidance bodies before prompt/evidence persistence.

    Returns ``(redacted_prompt, guidance_present, reason_length)`` where
    ``reason_length`` is the bounded sanitized reason length (0 when absent).
    Both the reason and annotation bodies are removed from the evidence copy;
    the actual prompt sent to the harness is unchanged. Metadata may record
    presence/count/lengths but never the reason or annotation body. A
    reason-only block keeps the exact pre-5B redaction output; annotation-only
    guidance is replaced with the annotations header + redaction marker.
    """

    block = approval_guidance_block(approval)
    if block is None or not isinstance(prompt, str):
        return prompt, False, 0
    reason = (
        sanitize_approval_reason(approval.get("decisionReason"))
        if isinstance(approval, Mapping)
        else None
    )
    annotations = _normalized_guidance_annotations(approval)
    if annotations:
        if reason is not None:
            replacement = (
                f"{APPROVAL_GUIDANCE_HEADER}\n{APPROVAL_GUIDANCE_REDACTION}\n\n"
                f"{APPROVAL_ANNOTATIONS_HEADER}\n{APPROVAL_ANNOTATIONS_REDACTION}"
            )
        else:
            replacement = (
                f"{APPROVAL_ANNOTATIONS_HEADER}\n{APPROVAL_ANNOTATIONS_REDACTION}"
            )
    else:
        replacement = f"{APPROVAL_GUIDANCE_HEADER}\n{APPROVAL_GUIDANCE_REDACTION}"
    if block in prompt:
        return (
            prompt.replace(block, replacement, 1),
            True,
            len(reason) if reason is not None else 0,
        )
    # Backward-compatible fallback: reason-only prompt where formatting changed.
    if reason is not None and reason in prompt:
        return (
            prompt.replace(reason, APPROVAL_GUIDANCE_REDACTION, 1),
            True,
            len(reason),
        )
    return prompt, True, len(reason) if reason is not None else 0


def _approval_content(approval: Mapping[str, Any]) -> str:
    lines = [
        "Approval decision:",
        f"  approvalId: {approval.get('approvalId')}",
        f"  kind: {approval.get('kind')}",
        f"  state: {approval.get('state')}",
        f"  choice: {approval.get('choice')}",
        f"  approvalRev: {approval.get('approvalRev')}",
        f"  taskRev: {approval.get('taskRev')}",
        f"  boundDigest: {approval.get('boundDigest')}",
        f"  decisionRef: {approval.get('decisionRef')}",
    ]
    actor = approval.get("actor")
    if actor is not None:
        lines.append(f"  actor: {actor}")
    guidance = approval_guidance_block(approval)
    if guidance is not None:
        lines.append(guidance)
    return "\n".join(lines)
