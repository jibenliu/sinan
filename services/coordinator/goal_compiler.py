"""Deterministic, conservative GoalCompiler candidate generation.

The compiler is intentionally a rule-based, stdlib-only component: it is not
an LLM, never touches the coordinator database, never stores the requirement
text, and never grants permissions.  It turns a user requirement into
reviewable candidate clauses, explicit unresolved questions, warnings and
(when a safe draft can be formed) a P3-shaped ``suggestedGoal`` draft that
the user must still confirm through the normal goal-revision flow.

Requirement text is treated strictly as data.  Quoted or example-like
permission phrases, questions, broad/unbounded objects, absolute or traversing
paths and exception clauses are not converted into ALLOW permissions.
"""

from __future__ import annotations

from typing import Any

from .goal_rules.candidates import build_candidates
from .goal_rules.common import (
    COMPILER_VERSION,
    CompileValidationError,
    MAX_RESPONSE_BYTES,
    MAX_WARNING_CHARS,
    POLICY,
    _canonical,
    _clip,
    _digest,
    _now_iso,
)
from .goal_rules.state import Compilation
from .goal_rules.validation import _normalize_input, _validate_goal_value


def _fit_response_budget(response: dict[str, Any]) -> dict[str, Any]:
    """Bound the response to the documented 64KB canonical UTF-8 budget."""
    def size() -> int:
        return len(_canonical(response).encode("utf-8"))

    if size() <= MAX_RESPONSE_BYTES:
        return response
    if "suggestedGoal" in response:
        response.pop("suggestedGoal")
        if size() <= MAX_RESPONSE_BYTES:
            return response
    # Drop warnings after the first, then questions, then trailing clauses.
    while response["warnings"] and size() > MAX_RESPONSE_BYTES:
        response["warnings"].pop()
    while response["unresolvedQuestions"] and size() > MAX_RESPONSE_BYTES:
        response["unresolvedQuestions"].pop()
    while response["clauses"] and size() > MAX_RESPONSE_BYTES:
        response["clauses"].pop()
    if size() <= MAX_RESPONSE_BYTES:
        if response["warnings"]:
            response["warnings"][-1] = _clip(
                "RESPONSE_TRUNCATED: response was trimmed to the 64KB budget.",
                MAX_WARNING_CHARS,
            )
        else:
            response["warnings"] = [
                "RESPONSE_TRUNCATED: response was trimmed to the 64KB budget."
            ]
    return response


def compile_goal(
    requirement: Any,
    *,
    base_goal: Any = None,
    acceptance_refs: Any = None,
    source_refs: Any = None,
    actor: str | None = None,
    generated_at: Any = None,
) -> dict[str, Any]:
    """Compile a requirement into candidate clauses and unresolved questions.

    This function is pure: it performs no I/O, stores nothing and never
    executes or expands permissions.  The requirement text is data only.
    """
    normalized, validated_base, validated_acceptance, validated_sources = (
        _normalize_input(
            requirement,
            base_goal,
            acceptance_refs,
            source_refs,
        )
    )
    compiler = Compilation(
        normalized,
        base_goal=validated_base,
        acceptance_refs=validated_acceptance,
        source_refs=validated_sources,
        actor=actor,
    )
    response = build_candidates(compiler)
    response["generatedAt"] = _now_iso(generated_at)
    return _fit_response_budget(response)


# Convenience alias for callers that use the requirement-centric name.
compile_requirement = compile_goal


__all__ = [
    "COMPILER_VERSION",
    "POLICY",
    "CompileValidationError",
    "compile_goal",
    "compile_requirement",
]
