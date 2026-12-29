"""Deterministic acceptance previews, with no I/O or model dependency."""

from __future__ import annotations

from collections.abc import Collection
from copy import deepcopy

from .controls import control_examples, expected_for, validate_controls
from .methods import assess_method, compose
from .requirements import PlanningError, infer_criteria, merge_criteria

__all__ = ["PlanningError", "assess_method", "control_examples", "expected_for",
           "plan_acceptance", "validate_controls"]


def plan_acceptance(
    *, requirement: str, requirement_ref: str, context: dict, catalog: dict,
    effective_policy: dict, available_actions: Collection[str], controls: dict,
    criteria: list[dict] | None = None, method_proposal: dict | None = None,
    mandatory_criteria: Collection[dict] = (),
) -> dict:
    """Propose a preview from server-owned facts, catalog, capabilities and policy.

    The caller binds the resulting draft to the goal and validates the boundary
    before returning a creatable preview. Caller-supplied plans are never run.
    """
    facts = context["projectFacts"]
    gaps = []
    if criteria is None:
        criteria, gaps = infer_criteria(
            requirement, requirement_ref, facts, catalog, controls, mandatory_criteria,
        )
    elif not criteria:
        raise PlanningError("EMPTY_CRITERIA", "criteria")
    if not facts:
        gaps.append({"code": "PROJECT_FACTS_UNAVAILABLE", "description": "尚无可复核的项目事实。"})
    items = merge_criteria(criteria, mandatory_criteria)
    contract, proposal, coverage = None, None, []
    if items:
        contract = {
            "schemaVersion": "acceptance/v1", "requirementRef": requirement_ref,
            "catalogVersion": catalog["version"], "criteria": items,
            "reviewQuestions": [], "assumptions": [],
        }
        proposal = method_proposal
        if proposal is None:
            proposal, missing = compose(contract, catalog, effective_policy, available_actions)
            gaps.extend(missing)
        assessment = assess_method(
            contract=contract, proposal=proposal, catalog=catalog, effective_policy=effective_policy,
            available_actions=available_actions, controls=controls,
        )
        gaps.extend(assessment["unresolved"])
        coverage = assessment["coverage"]
        if any(gap["code"] in {"INVALID_METHOD", "INVALID_STEP", "ACTION_NOT_ALLOWED"} for gap in gaps):
            # Do not echo a free-form command or an unregistered script in a draft.
            proposal = None
            coverage = []
    needs_input = any("question" in gap for gap in gaps)
    ready = bool(contract and proposal and coverage and not gaps)
    return deepcopy({
        "previewState": "NEEDS_INPUT" if needs_input else "READY" if ready else "PLAN_ONLY",
        "contextRef": context["contextRef"], "projectFacts": facts,
        "methodProposal": proposal, "contract": contract, "coverage": coverage,
        "unresolved": gaps, "effectivePolicy": effective_policy, "canCreate": ready,
    })
