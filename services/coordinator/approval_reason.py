"""Normalization rules for A3 reviewer reason text (Stage 7B).

The A3 ``reason`` is untrusted human free text. It is normalized before it is
stored, digested, returned in approval views/audit export, or delivered to a
node as bounded guidance:

* must be a string when present (``None``/omitted means no reason);
* CRLF/CR are normalized to LF;
* NUL and other control characters are stripped except ``\\n``/``\\t``;
* outer whitespace is trimmed and an empty result becomes ``None``;
* new reasons are bounded to 2000 normalized characters.

Legacy rows read from storage are normalized leniently (never raising); a
legacy empty/blank reason becomes ``None`` and a legacy over-long value is
preserved for audit rather than silently truncated.
"""

from __future__ import annotations

from typing import Any

MAX_APPROVAL_REASON_CHARS = 2000


class InvalidApprovalReason(ValueError):
    """Invalid A3 reviewer reason supplied by a caller."""


def _strip_controls_and_trim(value: str) -> str:
    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = "".join(
        ch
        if ch in {"\n", "\t"}
        else ("" if (ord(ch) < 32 or 127 <= ord(ch) <= 159) else ch)
        for ch in normalized
    )
    return cleaned.strip()


def normalize_approval_reason(
    value: Any,
    *,
    strict: bool = False,
) -> str | None:
    """Normalize a reviewer reason.

    ``strict=True`` validates caller input and raises ``InvalidApprovalReason``
    for non-string/over-limit values. ``strict=False`` is for legacy stored
    rows: non-string/blank values become ``None`` and no error is raised.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        if strict:
            raise InvalidApprovalReason("reason must be a string")
        return None
    cleaned = _strip_controls_and_trim(value)
    if not cleaned:
        return None
    if len(cleaned) > MAX_APPROVAL_REASON_CHARS and strict:
        raise InvalidApprovalReason(
            f"reason must be at most {MAX_APPROVAL_REASON_CHARS} characters"
        )
    return cleaned
