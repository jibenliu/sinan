"""Constants, exceptions and path helpers shared by the execution guard.

The execution guard is a defence-in-depth boundary around the isolated working
copy.  This module holds the vocabulary shared by the policy, profile and
execution modules; see ``node.core.application.guard`` for the full behaviour
contract and honest limits.
"""

from __future__ import annotations

import re
from typing import Any


WRITE_ACTIONS = frozenset(
    {
        "write",
        "edit",
        "modify",
        "create",
        "delete",
        "remove",
        "patch",
        "apply_patch",
        "update",
        "implement",
        "replace",
        "mutate",
    }
)
READ_ACTIONS = frozenset(
    {
        "read",
        "read_only",
        "readonly",
        "inspect",
        "query",
        "view",
        "list",
        "observe",
    }
)
ALLOWED_SUBJECTS = frozenset({"DEVELOPMENT", "AGENT"})
ALLOWED_ALLOW_PHASES = frozenset(
    {"", "IMPLEMENT", "IMPLEMENTATION", "CORRECT", "CORRECTION", "WRITE"}
)
UNSAFE_WRITE_MODES = frozenset(
    {"danger-full-access", "bypasspermissions", "bypass", "unrestricted"}
)


class ExecutionGuardError(Exception):
    """Pre-turn guard rejection (unsupported mode or invalid policy)."""

    def __init__(
        self,
        reason: str,
        *,
        kind: str = "UNSUPPORTED",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.kind = kind
        self.details = details or {}


class GuardUnsupportedError(ExecutionGuardError):
    def __init__(
        self,
        reason: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(reason, kind="UNSUPPORTED", details=details)


class GuardPolicyError(ExecutionGuardError):
    def __init__(
        self,
        reason: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(reason, kind="POLICY", details=details)


def _normalize_rel_path(raw: str) -> str:
    value = str(raw).strip().replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    if not value:
        raise ValueError("empty path")
    if value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        raise ValueError("absolute path is not allowed")
    parts: list[str] = []
    for part in value.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ValueError("path traversal is not allowed")
        parts.append(part)
    if not parts:
        raise ValueError("empty path")
    return "/".join(parts)


normalize_rel_path = _normalize_rel_path


def _extract_object_path(
    object_ref: str,
) -> tuple[str, bool, str | None] | None:
    if not isinstance(object_ref, str) or not object_ref.startswith("path:"):
        return None
    raw = object_ref[len("path:") :]
    fragment: str | None = None
    if "#" in raw:
        raw, fragment = raw.split("#", 1)
    is_directory = raw.endswith("/")
    try:
        path = _normalize_rel_path(raw)
    except ValueError:
        raise
    return path, is_directory, fragment
