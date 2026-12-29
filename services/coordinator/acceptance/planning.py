"""Validate declarative methods without running the proposed actions."""

from __future__ import annotations

import re
from copy import deepcopy

from services.coordinator.sops import sha256_digest

from .boundary import BoundaryError, instances, loads, validate

COST_FIELDS = ("toolCalls", "durationMs", "modelCostMicros")


def _paths(steps, actions, allowed):
    # An input can reference only the subject or an earlier typed output.
    paths = {"subject": []}
    for step in steps:
        key, action = step["id"], step["actionRef"]
        if key in paths:
            raise BoundaryError("DUPLICATE_STEP", key)
        if action not in actions or action not in allowed:
            raise BoundaryError("ACTION_NOT_ALLOWED", action)
        previous = paths.get(step["inputRef"])
        if previous is None:
            raise BoundaryError("INVALID_DEPENDENCY", key)
        source = previous[-1]["outputType"] if previous else "subject"
        spec = actions[action]
        if spec["inputType"] != source or any(
            spec[k] != step[k] for k in ("outputType", "successSignal")
        ):
            raise BoundaryError("SIGNATURE_MISMATCH", key)
        if not set(step["fallbacks"]).issubset(spec["fallbacks"]):
            raise BoundaryError("FALLBACK_NOT_ALLOWED", key)
        if any(step[k] > spec[k] for k in ("maxCalls", "timeoutMs")):
            raise BoundaryError("STEP_LIMIT", key)
        paths[key] = [*previous, step]
    return paths


def _cost(path, fixture, actions):
    # Both W0 and W1 run for every instance in this profile. A per-page
    # operation runs once per page, including when the UI switches to async.
    calls = duration = 0
    for step in path:
        spec = actions[step["actionRef"]]
        count = 2 * step["maxCalls"]
        if spec["perPage"]:
            if not fixture.get("pages"):
                raise BoundaryError("MISSING_PAGE_SET", step["id"])
            count *= len(fixture["pages"])
        calls += count
        duration += count * step["timeoutMs"]
    return {"toolCalls": calls, "durationMs": duration, "modelCostMicros": 0}


def compile_method(frozen, proposal):
    """Compile every binding independently. No reuse of partial passes."""
    sample, catalog = loads(frozen.confirmed), loads(frozen.catalog)
    validate({**sample, "methodProposal": proposal})
    policy, actions = sample["effectivePolicy"], catalog["actions"]
    paths = _paths(proposal["steps"], actions, policy["allowedActions"])
    remaining = {
        (i["checkId"], i["instanceId"]): i
        for i in instances(sample["contract"], catalog)
    }
    total = dict.fromkeys(COST_FIELDS, 0)
    used = set()
    compiled = []
    for binding in proposal["bindings"]:
        key = (binding["checkId"], binding["instanceId"])
        item = remaining.pop(key, None)
        if not item:
            raise BoundaryError("UNEXPECTED_OR_DUPLICATE_INSTANCE", "/".join(key))
        check = item["check"]
        path = paths.get(binding["outputRef"])
        if not path:
            raise BoundaryError("MISSING_OUTPUT", binding["outputRef"])
        rule = catalog["comparators"][check["comparatorRef"]]
        evidence = {kind for step in path for kind in actions[step["actionRef"]]["evidence"]}
        if path[-1]["outputType"] != rule["inputType"]:
            raise BoundaryError("WRONG_OBSERVATION", check["id"])
        if check["probeRef"] != "compose@1" and path[-1]["actionRef"] != check["probeRef"]:
            raise BoundaryError("WRONG_PROBE", check["id"])
        if not set(check["requiredEvidence"]).issubset(evidence):
            raise BoundaryError("MISSING_EVIDENCE", check["id"])
        fixture = catalog["fixtures"][check["inputs"]["fixture"]]
        cost = _cost(path, fixture, actions)
        for field in total:
            total[field] += cost[field]
        used.update(s["id"] for s in path)
        compiled.append({
            **binding, "objective": item["objective"], "fixture": check["inputs"]["fixture"],
            "compare": check["comparatorRef"], "selfCheckRef": check["selfCheckRef"],
            "versions": ["W0", "W1"],
        })
    if remaining:
        raise BoundaryError("MISSING_INSTANCE", "/".join(next(iter(remaining))))
    if len(used) != len(proposal["steps"]):
        raise BoundaryError("UNBOUND_STEP", "steps")
    for field, value in total.items():
        if value > policy["budget"][field]:
            raise BoundaryError("BUDGET_EXCEEDED", field)
        if value != proposal["expectedCost"][field]:
            raise BoundaryError("COST_MISMATCH", field)
    return {
        "contractDigest": frozen.contract_digest, "steps": deepcopy(proposal["steps"]),
        "instances": compiled, "worstCase": total,
    }


def verification_plan(frozen, proposal, *, candidate_digest, baseline_digest, self_checks):
    """Bind a plan to independent control results supplied by the test harness."""
    for digest in (candidate_digest, baseline_digest):
        if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise BoundaryError("INVALID_DIGEST", "workspace")
    method = compile_method(frozen, proposal)
    required = sorted({(i["checkId"], i["selfCheckRef"]) for i in method["instances"]})
    if self_checks != {
        "methodDigest": sha256_digest(method),
        "controls": [
            {"checkId": key, "ref": ref, "positive": "PASS", "negative": "DETECTED"}
            for key, ref in required
        ],
    }:
        raise BoundaryError("SELF_CHECK_REQUIRED", "selfChecks")
    plan = {
        **method, "candidateDigest": candidate_digest, "baselineDigest": baseline_digest,
        "selfChecks": deepcopy(self_checks),
    }
    return {"verificationPlan": plan, "verificationPlanDigest": sha256_digest(plan)}
