"""Pure decisions for one settled B3 report. Never dispatch or cast a vote."""

from __future__ import annotations

from copy import deepcopy

from ...sops import canonical_json
from ..planning import COST_FIELDS
from .progress import check_proposal, progress
from .reports import diagnose, key

__all__ = ["decide", "diagnose"]


def _count(value):
    return type(value) is int and value >= 0


def _cost(value, *, estimate=False):
    return (isinstance(value, dict) and value.keys() == set(COST_FIELDS)
            and all(_count(v) for v in value.values())
            and (not estimate or (value["toolCalls"] > 0 and value["durationMs"] > 0)))


def _remaining(frozen, spent, reworks, reverifies):
    if not (_cost(frozen["budget"], estimate=True) and _cost(spent)
            and all(map(_count, (reworks, reverifies, frozen["maxReworks"], frozen["maxReverifies"])))):
        return None
    return {
        **{k: max(0, frozen["budget"][k] - spent[k]) for k in COST_FIELDS},
        "reworks": max(0, min(3, frozen["maxReworks"]) - reworks) if frozen["allowAutoRework"] is True else 0,
        "reverifies": max(0, min(1, frozen["maxReverifies"]) - reverifies),
    }


def policy_allows(policy, frozen):
    # A creator may opt in to fewer actions than the entire project permits.
    limits = ("maxReworks", "maxReverifies")
    if not isinstance(policy, dict) or policy.keys() != frozen.keys():
        return False
    if any(not _count(policy[k]) or policy[k] < frozen[k] for k in limits):
        return False
    if frozen["allowAutoRework"] is True and policy["allowAutoRework"] is not True:
        return False
    if not _cost(policy["budget"]) or any(policy["budget"][k] < v for k, v in frozen["budget"].items()):
        return False
    fixed = frozen.keys() - {*limits, "allowAutoRework", "budget"}
    return all(canonical_json(frozen[k]) == canonical_json(policy[k]) for k in fixed)


def _feedback(sample, failures):
    criteria = {c["id"]: c for c in sample["contract"]["criteria"]}
    checks = {c["id"]: c for parent in criteria.values() for c in parent["checks"]}
    for failure in failures:
        check = checks[failure["checkId"]]
        parent = criteria[failure["criterionId"]]
        failure.update(sourceRef=parent["sourceRef"], clause=parent["description"],
                       inputs=deepcopy(check["inputs"]), expected=deepcopy(check["expected"]))


def decide(*, sample, report, history=(), policy=None, authorized=False, recovered=False,
           proposal=None, spent=None, reworks=0, reverifies=0, previous=(), metered=False):
    """Select an action, defaulting to PAUSE.

    The caller binds the confirmed sample and compiled method to the latest
    closed report and supplies older closed reports in chronological order.
    It independently verifies the actor, task version, scope, lease and effects.
    'spent' includes outstanding reservations. 'previous' contains executed
    rework proposals only. No fields of a proposal confer permissions.
    """
    frozen = sample["effectivePolicy"]
    remaining = _remaining(frozen, spent, reworks, reverifies)
    result = {
        **diagnose(report), "action": "PAUSE", "remainingBudget": remaining,
        "expectedCost": None, "proposal": None,
    }
    # Only the method can change. The caller already compiled its typed
    # actions and cost. Ensure the report still covers that full instance set.
    bindings = sample["methodProposal"]["bindings"]
    expected = {key(item) for item in bindings}
    if not expected or len(expected) != len(bindings) or expected != {key(row) for row in report["checks"]}:
        return {**result, "reasonCode": "INCOMPLETE_COVERAGE"}
    _feedback(sample, result["failures"])
    stop, streak = progress(report, history)
    result["noProgressRounds"] = streak

    def pause(reason):
        return {**result, "reasonCode": reason}

    if stop:
        return pause(stop)
    if result["category"] not in {"PRODUCT", "ENVIRONMENT"}:
        return result
    if authorized is not True or policy is None:
        return pause("NOT_AUTHORIZED")
    if remaining is None or metered is not True:
        return pause("METERING_UNAVAILABLE")
    if not policy_allows(policy, frozen):
        return pause("POLICY_CHANGED")

    estimate = sample["methodProposal"]["expectedCost"]
    if not _cost(estimate, estimate=True):
        return pause("INVALID_ESTIMATE")
    if result["category"] == "ENVIRONMENT":
        if not remaining["reverifies"]:
            return pause("REVERIFY_LIMIT")
        if recovered is not True:
            return pause("RECOVERY_REQUIRED")
        action = "REVERIFY"
    else:
        if frozen["allowAutoRework"] is not True or not sample["goal"]["allow"]:
            return pause("NOT_AUTHORIZED")
        if not remaining["reworks"]:
            return pause("REWORK_LIMIT")
        if reason := check_proposal(proposal, report, result["failures"], history, previous):
            return pause(reason)
        write = proposal["expectedCost"]
        if not _cost(write, estimate=True):
            return pause("INVALID_ESTIMATE")
        # Reserve the entire following verification, including regressions.
        estimate = {k: write[k] + estimate[k] for k in COST_FIELDS}
        action = "REWORK"
    result["expectedCost"] = dict(estimate)
    if any(spent[k] + estimate[k] > frozen["budget"][k] for k in COST_FIELDS):
        return pause("BUDGET_EXCEEDED")
    if action == "REWORK":
        result["proposal"] = deepcopy(proposal)
        result["scope"] = {k: deepcopy(sample["goal"][k]) for k in ("allow", "deny")}
    return {**result, "action": action, "reasonCode": "NEW_EVIDENCE" if action == "REWORK" else "RECOVERED"}
