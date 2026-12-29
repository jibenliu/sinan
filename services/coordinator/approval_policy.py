"""Approval policy validation and legacy defaults shared by reads and writes."""

from __future__ import annotations

import json
from typing import Any

from .service.rules import APPROVAL_REQUIRED_MAX, APPROVAL_REQUIRED_MIN
from .service.types import Connection, ValidationError


def approval_policy_view(
    maker_checker: bool,
    required_approvals: int = 1,
) -> dict[str, Any]:
    """Canonical effective approval policy projection."""
    return {
        "correction": "required",
        "final": "required",
        "makerChecker": bool(maker_checker),
        "requiredApprovals": int(required_approvals),
    }


def parse_task_approval_policy(value: Any) -> tuple[bool, int] | None:
    """Validate the optional P2 ``approvalPolicy`` request object.

    Returns ``None`` when the field is absent, otherwise
    ``(makerChecker, requiredApprovals)``. The object is strict:
    ``{makerChecker: bool, requiredApprovals?: int}`` with
    ``requiredApprovals`` in 1..5 (default 1) and requiring
    ``makerChecker=true`` when greater than 1. The fixed
    ``correction``/``final`` metadata is server-owned and may not be supplied
    by clients.
    """
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValidationError("approvalPolicy must be an object")
    unknown = sorted(set(value) - {"makerChecker", "requiredApprovals"})
    if unknown:
        raise ValidationError(
            "approvalPolicy has unknown field(s): " + ", ".join(unknown)
        )
    if "makerChecker" not in value:
        raise ValidationError("approvalPolicy.makerChecker is required")
    maker_checker = value["makerChecker"]
    if not isinstance(maker_checker, bool):
        raise ValidationError(
            "approvalPolicy.makerChecker must be a boolean"
        )
    required_approvals = value.get("requiredApprovals", 1)
    if isinstance(required_approvals, bool) or not isinstance(
        required_approvals, int
    ):
        raise ValidationError(
            "approvalPolicy.requiredApprovals must be an integer"
        )
    if not (
        APPROVAL_REQUIRED_MIN
        <= required_approvals
        <= APPROVAL_REQUIRED_MAX
    ):
        raise ValidationError(
            "approvalPolicy.requiredApprovals must be between "
            f"{APPROVAL_REQUIRED_MIN} and {APPROVAL_REQUIRED_MAX}"
        )
    if required_approvals > 1 and not maker_checker:
        raise ValidationError(
            "approvalPolicy.requiredApprovals > 1 requires makerChecker=true"
        )
    return maker_checker, required_approvals


def _task_maker_checker(row: Any) -> bool:
    try:
        keys = row.keys()
    except AttributeError:
        keys = row
    if "maker_checker_required" not in keys:
        return False
    try:
        value = row["maker_checker_required"]
    except (KeyError, IndexError, TypeError):
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0
    return False


def _task_required_approvals(row: Any) -> int:
    try:
        keys = row.keys()
    except AttributeError:
        keys = row
    if "required_approvals" not in keys:
        return 1
    try:
        value = row["required_approvals"]
    except (KeyError, IndexError, TypeError):
        return 1
    if isinstance(value, bool) or not isinstance(value, int):
        return 1
    if not (
        APPROVAL_REQUIRED_MIN
        <= value
        <= APPROVAL_REQUIRED_MAX
    ):
        return 1
    return value


def _approval_required_approvals(row: Any) -> int:
    return _task_required_approvals(row)


def _approval_bound_preview(approval_row: Any) -> tuple[bool, Any]:
    """Return (preview_present, preview) from the approval's boundFacts.

    A missing/null ``preview`` means the Stage 15 format-only behaviour
    applies. Any non-null preview value is considered present and is then
    validated fail-closed by the anchor membership checker.
    """
    try:
        bound_facts = json.loads(approval_row["bound_facts_json"] or "{}")
    except (KeyError, TypeError, ValueError):
        return False, None
    if not isinstance(bound_facts, dict):
        return False, None
    if "preview" not in bound_facts or bound_facts.get("preview") is None:
        return False, None
    return True, bound_facts["preview"]


def _approval_bound_preview_digest(approval_row: Any) -> str | None:
    """Return boundFacts.preview.previewDigest when present and valid-ish."""
    preview_present, preview = _approval_bound_preview(approval_row)
    if not preview_present or not isinstance(preview, dict):
        return None
    digest = preview.get("previewDigest")
    return digest if isinstance(digest, str) else None


def _approval_decisions_table_exists(conn: Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' "
        "AND name = 'approval_decisions'"
    ).fetchone()
    return row is not None
