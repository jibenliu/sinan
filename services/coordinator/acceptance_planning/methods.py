"""Search the authorized action graph without invoking any action."""

from __future__ import annotations

from heapq import heappop, heappush
from typing import NamedTuple

from .controls import validate_controls

_COST = ("toolCalls", "durationMs", "modelCostMicros")
_STEP = ("outputType", "successSignal", "maxCalls", "fallbacks")
_MAX_STATES = 512


class _Route(NamedTuple):
    missing: int
    project_test: bool
    calls: int
    duration: int
    actions: tuple[str, ...]


def _project_test(spec):
    return spec.get("origin") == "PROJECT_TEST" or "testReport" in spec["evidence"]


def _timeout(spec):
    # The v1 preview uses a 5s limit per invocation, tightened by the action.
    return min(5000, spec["timeoutMs"])


def _paths(check, catalog, allowed, available):
    """Find type-correct paths. A shorter path lacking evidence cannot win."""
    rule = catalog["comparators"].get(check["comparatorRef"])
    fixture = catalog["fixtures"].get(check["inputs"]["fixture"])
    if not fixture or not rule:
        return [], "UNKNOWN_REFERENCE"
    actions = catalog["actions"]
    required = set(check["requiredEvidence"]) | set(rule["evidence"])
    pages = len(fixture.get("pages", []))
    # Missing capabilities rank after any executable path. The actual evidence
    # set is part of the state: two ways to reach one type may prove different things.
    queue = [(0, 0, 0, (), "subject", frozenset())]
    seen, matches = set(), []
    while queue and len(seen) < _MAX_STATES:
        missing, calls, duration, priority, source, evidence = heappop(queue)
        path = tuple(allowed[i] for i in priority)
        test = bool(path and _project_test(actions[path[-1]]))
        if path and source == rule["inputType"] and required <= evidence:
            if rule["probeRef"] in ("compose@1", path[-1]):
                matches.append(_Route(missing, test, calls, duration, path))
                continue
        state = (source, evidence, test)
        if state in seen or len(path) >= 128:
            continue
        seen.add(state)
        for i, action in enumerate(allowed):
            spec = actions.get(action)
            if not spec or spec["inputType"] != source or action in path:
                continue
            if spec["perPage"] and not pages:
                continue
            # Both W0 and W1, independently for each binding, even for shared steps.
            count = 2 * check["inputs"]["trials"] * spec["maxCalls"]
            if spec["perPage"]:
                count *= pages
            heappush(queue, (
                missing + (action not in available), calls + count,
                duration + count * _timeout(spec), priority + (i,), spec["outputType"],
                evidence | required.intersection(spec["evidence"]),
            ))
    matches.sort(key=lambda r: (r.missing, not r.project_test, r.calls, r.duration))
    return matches, "SEARCH_LIMIT" if queue else "NO_EVIDENCE_PATH"


def _choose(match_sets, budget):
    # Reserve the cheapest remaining complete paths before preferring an
    # existing test. Missing capabilities never displace an available route.
    cheapest = [min(routes, key=lambda r: (r.missing, r.calls, r.duration)) for routes in match_sets]
    calls = budget["toolCalls"] - sum(r.calls for r in cheapest)
    duration = budget["durationMs"] - sum(r.duration for r in cheapest)
    chosen = []
    for routes, base in zip(match_sets, cheapest):
        calls += base.calls
        duration += base.duration
        route = next((r for r in routes if r.missing == base.missing
                      and r.calls <= calls and r.duration <= duration), base)
        calls -= route.calls
        duration -= route.duration
        chosen.append(route)
    return chosen


def compose(contract, catalog, policy, available):
    checks, paths, gaps = [], [], []
    for criterion in contract["criteria"]:
        for check in criterion["checks"]:
            options, error = _paths(check, catalog, policy["allowedActions"], available)
            if options:
                checks.append(check)
                paths.append(options)
            else:
                gaps.append({"code": error, "checkId": check["id"],
                             "description": f"{criterion['description']} 未覆盖",
                             "requiredEvidence": check["requiredEvidence"]})
    if not checks:
        return None, gaps

    chosen = _choose(paths, policy["budget"])
    steps, bindings, outputs = [], [], {}
    cost = dict.fromkeys(_COST, 0)
    for check, route in zip(checks, chosen):
        cost["toolCalls"] += route.calls
        cost["durationMs"] += route.duration
        previous = "subject"
        for action in route.actions:
            key = (previous, action)
            if key not in outputs:
                if len(steps) >= 128:
                    return None, [*gaps, {"code": "TOO_MANY_STEPS"}]
                spec = catalog["actions"][action]
                outputs[key] = f"step-{len(steps) + 1}"
                steps.append({
                    "id": outputs[key], "actionRef": action, "inputRef": previous,
                    "timeoutMs": _timeout(spec), **{field: spec[field] for field in _STEP},
                })
            previous = outputs[key]
        bindings.extend(
            {"checkId": check["id"], "instanceId": f"trial-{i}", "outputRef": previous}
            for i in range(1, check["inputs"]["trials"] + 1)
        )
    if all(route.project_test for route in chosen):
        origin, reason = "PROJECT_TEST", "复用项目已有测试，逐项核对基线、候选和独立预期。"
    elif any(check["probeRef"] == "compose@1" for check in checks):
        origin, reason = "COMPOSED", "按输入输出类型与最低证据要求组合动作，逐个样本核对独立预期。"
    else:
        origin, reason = "TEMPLATE", "使用已登记探针采集每次试验的证据，逐项对照独立预期。"
    return {"origin": origin, "steps": steps, "bindings": bindings,
            "expectedCost": cost, "reason": reason}, gaps


def assess_method(*, contract, proposal, catalog, effective_policy, available_actions, controls):
    """A preview-only assessment. It grants no authority to execute this proposal.

    The coordinator validates the complete schema, graph and recalculated cost
    independently before admitting any READY response or task creation.
    """
    gaps = validate_controls(contract, catalog, controls)
    if proposal is None:
        return {"coverage": [], "unresolved": gaps}
    if (not isinstance(proposal, dict)
            or set(proposal) != {"origin", "steps", "bindings", "expectedCost", "reason"}):
        return {"coverage": [], "unresolved": [*gaps, {"code": "INVALID_METHOD"}]}
    allowed = effective_policy["allowedActions"]
    invalid, outputs = set(), set()
    for step in proposal["steps"]:
        if not isinstance(step, dict) or not {"id", "actionRef", "inputRef"} <= step.keys():
            return {"coverage": [], "unresolved": [*gaps, {"code": "INVALID_STEP"}]}
        ref = step["actionRef"]
        code = None
        if (set(step) != {"id", "actionRef", "inputRef", "timeoutMs", *_STEP}
                or ref not in catalog["actions"] or ref not in allowed):
            code = "ACTION_NOT_ALLOWED"
        elif step["inputRef"] != "subject" and step["inputRef"] not in outputs:
            code = "INVALID_DEPENDENCY"
        elif ref not in available_actions:
            code = "CAPABILITY_UNAVAILABLE"
        outputs.add(step["id"])
        if code:
            gaps.append({"code": code, "stepId": step["id"], "actionRef": ref})
        if code or step["inputRef"] in invalid:
            invalid.add(step["id"])
    for field in _COST:
        if proposal["expectedCost"][field] > effective_policy["budget"][field]:
            gaps.append({"code": "BUDGET_EXCEEDED", "field": field})

    blocked = {gap["checkId"] for gap in gaps if "checkId" in gap}
    wanted = {
        (check["id"], f"trial-{i}")
        for item in contract["criteria"] for check in item["checks"]
        for i in range(1, check["inputs"]["trials"] + 1)
    }
    coverage = []
    for binding in proposal["bindings"]:
        key = binding["checkId"], binding["instanceId"]
        if key not in wanted:
            gaps.append({"code": "UNEXPECTED_OR_DUPLICATE_INSTANCE", "checkId": key[0], "instanceId": key[1]})
        else:
            wanted.remove(key)
            if binding["outputRef"] not in outputs:
                gaps.append({"code": "MISSING_OUTPUT", "checkId": key[0], "instanceId": key[1]})
            elif key[0] not in blocked and binding["outputRef"] not in invalid:
                coverage.append(binding)
    gaps.extend({"code": "MISSING_INSTANCE", "checkId": key, "instanceId": trial}
                for key, trial in sorted(wanted))
    return {"coverage": coverage, "unresolved": gaps}
