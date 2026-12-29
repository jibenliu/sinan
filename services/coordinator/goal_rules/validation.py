"""Validate request references, base goals and bounded input."""

from __future__ import annotations

from typing import Any

from .common import (
    CompileValidationError,
    MAX_BASE_GOAL_BYTES,
    MAX_GOAL_CLAUSES_PER_SIDE,
    MAX_REF_CHARS,
    MAX_REF_ITEMS,
    MAX_REQUIREMENT_CHARS,
    _canonical,
)


def _non_empty_str(value: Any, label: str, *, max_chars: int = 2000) -> str:
    if not isinstance(value, str):
        raise CompileValidationError(f"{label} must be a string")
    if "\x00" in value:
        raise CompileValidationError(f"{label} must not contain NUL")
    if not value.strip():
        raise CompileValidationError(f"{label} must not be empty")
    if len(value) > max_chars:
        raise CompileValidationError(
            f"{label} must be at most {max_chars} characters"
        )
    return value


def _validate_ref_list(
    value: Any,
    label: str,
    *,
    min_items: int = 1,
) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, list):
        raise CompileValidationError(f"{label} must be an array of strings")
    if len(value) < min_items or len(value) > MAX_REF_ITEMS:
        raise CompileValidationError(
            f"{label} must contain between {min_items} and {MAX_REF_ITEMS} items"
        )
    result: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise CompileValidationError(f"{label} items must be strings")
        if "\x00" in item:
            raise CompileValidationError(f"{label} items must not contain NUL")
        cleaned = item.strip()
        if not cleaned:
            raise CompileValidationError(f"{label} items must not be empty")
        if len(cleaned) > MAX_REF_CHARS:
            raise CompileValidationError(
                f"{label} items must be at most {MAX_REF_CHARS} characters"
            )
        result.append(cleaned)
    return result


_GOAL_KEYS = {
    "instructionRef",
    "allow",
    "deny",
    "acceptanceRefs",
    "sourceRefs",
    "sopRef",
    "digest",
}
_GOAL_CLAUSE_KEYS = {
    "clauseId",
    "sourceRef",
    "subject",
    "polarity",
    "objectRef",
    "action",
    "phase",
    "conditions",
    "exceptions",
    "confirmedBy",
    "verification",
}
_GOAL_SUBJECTS = {"DEVELOPMENT", "RUNTIME", "AGENT", "USER"}
_GOAL_POLARITIES = {"ALLOW", "DENY"}


def _validate_goal_clause(
    value: Any,
    *,
    label: str,
    expected_polarity: str,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise CompileValidationError(f"{label} must be an object")
    unknown = sorted(set(value) - _GOAL_CLAUSE_KEYS)
    if unknown:
        raise CompileValidationError(
            f"{label} has unknown field(s): " + ", ".join(unknown)
        )
    for field in (
        "clauseId",
        "sourceRef",
        "subject",
        "polarity",
        "objectRef",
        "action",
    ):
        if field not in value:
            raise CompileValidationError(f"{label}.{field} is required")
    for field in ("clauseId", "sourceRef", "objectRef", "action"):
        _non_empty_str(value[field], f"{label}.{field}", max_chars=300)
    if value["subject"] not in _GOAL_SUBJECTS:
        raise CompileValidationError(f"{label}.subject is invalid")
    if value["polarity"] not in _GOAL_POLARITIES:
        raise CompileValidationError(f"{label}.polarity is invalid")
    if value["polarity"] != expected_polarity:
        raise CompileValidationError(
            f"{label}.polarity must be {expected_polarity}"
        )
    for field in ("phase", "confirmedBy", "verification"):
        if field in value:
            _non_empty_str(value[field], f"{label}.{field}", max_chars=200)
    for field in ("conditions", "exceptions"):
        if field in value:
            items = value[field]
            if not isinstance(items, list) or len(items) > 16:
                raise CompileValidationError(
                    f"{label}.{field} must be an array of at most 16 strings"
                )
            for item in items:
                _non_empty_str(item, f"{label}.{field} item", max_chars=200)
    return value


def _validate_goal_value(
    goal: Any,
    *,
    label: str = "baseGoal",
    allow_digest: bool = True,
) -> dict[str, Any]:
    if not isinstance(goal, dict):
        raise CompileValidationError(f"{label} must be an object")
    allowed = set(_GOAL_KEYS)
    if not allow_digest:
        allowed.discard("digest")
    unknown = sorted(set(goal) - allowed)
    if unknown:
        raise CompileValidationError(
            f"{label} has unknown field(s): " + ", ".join(unknown)
        )
    for field in ("instructionRef", "allow", "deny", "acceptanceRefs", "sourceRefs"):
        if field not in goal:
            raise CompileValidationError(f"{label}.{field} is required")
    _non_empty_str(goal["instructionRef"], f"{label}.instructionRef", max_chars=8000)
    for side, polarity in (("allow", "ALLOW"), ("deny", "DENY")):
        items = goal[side]
        if not isinstance(items, list) or len(items) > MAX_GOAL_CLAUSES_PER_SIDE:
            raise CompileValidationError(
                f"{label}.{side} must be an array of at most "
                f"{MAX_GOAL_CLAUSES_PER_SIDE} clauses"
            )
        for index, item in enumerate(items):
            _validate_goal_clause(
                item,
                label=f"{label}.{side}[{index}]",
                expected_polarity=polarity,
            )
    acceptance = goal["acceptanceRefs"]
    if (
        not isinstance(acceptance, list)
        or not 1 <= len(acceptance) <= MAX_REF_ITEMS
    ):
        raise CompileValidationError(
            f"{label}.acceptanceRefs must contain 1..{MAX_REF_ITEMS} items"
        )
    seen_acceptance: set[str] = set()
    for index, item in enumerate(acceptance):
        _non_empty_str(
            item,
            f"{label}.acceptanceRefs[{index}]",
            max_chars=MAX_REF_CHARS,
        )
        if item in seen_acceptance:
            raise CompileValidationError(
                f"{label}.acceptanceRefs must be unique"
            )
        seen_acceptance.add(item)
    source_refs = goal["sourceRefs"]
    if (
        not isinstance(source_refs, list)
        or not 1 <= len(source_refs) <= MAX_REF_ITEMS
    ):
        raise CompileValidationError(
            f"{label}.sourceRefs must contain 1..{MAX_REF_ITEMS} items"
        )
    for index, item in enumerate(source_refs):
        if isinstance(item, str):
            _non_empty_str(
                item,
                f"{label}.sourceRefs[{index}]",
                max_chars=MAX_REF_CHARS,
            )
            continue
        if not isinstance(item, dict):
            raise CompileValidationError(
                f"{label}.sourceRefs[{index}] must be an object or string"
            )
        unknown_ref = sorted(set(item) - {"ref", "locator"})
        if unknown_ref:
            raise CompileValidationError(
                f"{label}.sourceRefs[{index}] has unknown field(s): "
                + ", ".join(unknown_ref)
            )
        if "ref" not in item:
            raise CompileValidationError(
                f"{label}.sourceRefs[{index}].ref is required"
            )
        _non_empty_str(
            item["ref"],
            f"{label}.sourceRefs[{index}].ref",
            max_chars=MAX_REF_CHARS,
        )
        if "locator" in item:
            _non_empty_str(
                item["locator"],
                f"{label}.sourceRefs[{index}].locator",
                max_chars=MAX_REF_CHARS,
            )
    for field in ("sopRef", "digest"):
        if field in goal:
            _non_empty_str(goal[field], f"{label}.{field}", max_chars=300)
    if len(_canonical(goal).encode("utf-8")) > MAX_BASE_GOAL_BYTES:
        raise CompileValidationError(
            f"{label} exceeds the maximum size of {MAX_BASE_GOAL_BYTES} bytes"
        )
    return goal


def _normalize_input(
    requirement: Any,
    base_goal: Any,
    acceptance_refs: Any,
    source_refs: Any,
) -> tuple[str, dict[str, Any] | None, list[str] | None, list[str] | None]:
    if not isinstance(requirement, str):
        raise CompileValidationError("requirement must be a string")
    if "\x00" in requirement:
        raise CompileValidationError("requirement must not contain NUL")
    normalized = requirement.strip()
    if not normalized:
        raise CompileValidationError("requirement must not be empty or whitespace-only")
    if len(normalized) > MAX_REQUIREMENT_CHARS:
        raise CompileValidationError(
            f"requirement must be at most {MAX_REQUIREMENT_CHARS} characters"
        )
    validated_base = None
    if base_goal is not None:
        validated_base = _validate_goal_value(base_goal, label="baseGoal")
    validated_acceptance = _validate_ref_list(
        acceptance_refs,
        "acceptanceRefs",
    )
    validated_sources = _validate_ref_list(source_refs, "sourceRefs")
    return (
        normalized,
        validated_base,
        validated_acceptance,
        validated_sources,
    )
