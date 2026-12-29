"""Project-owned, content-addressed method hints. No stored decision grants."""
from __future__ import annotations

import re
from datetime import datetime, timezone

from ...acceptance_planning import plan_acceptance
from ...sops import sha256_digest
from ..boundary import freeze
from ..evaluation import evaluate
from ..planning import compile_method
from .counterexamples import counterexamples

_FIELDS = {"version", "projectId", "baselineDigest", "environmentRef", "catalogDigest",
           "contextDigest", "applicabilityDigest", "actionRefs", "faults", "sourceDigests",
           "expiresAt", "redaction"}
_FAULTS = {"COUNT_MISMATCH", "ORDER_MISMATCH", "NO_MOTION", "NO_STABLE_STOP", "PRIZE_MISMATCH"}


def _digest(value):
    return isinstance(value, str) and bool(re.fullmatch(r"sha256:[a-f0-9]{64}", value))


def _conditions(context, contract, catalog):
    # The current contract still sets every trial, input and expected value.
    # Match task kind and data scope without retaining user text or row values.
    kinds = [(item["objective"], item["required"], check["inputs"]["fixture"],
              check["comparatorRef"], check["selfCheckRef"])
             for item in contract["criteria"] for check in item["checks"]]
    return {
        "projectId": context["projectId"], "catalogDigest": sha256_digest(catalog),
        "contextDigest": sha256_digest({k: context[k] for k in ("nodeId", "harness", "projectFacts")}),
        "applicabilityDigest": sha256_digest(sorted(kinds)),
    }


def _expiry(value):
    instant = datetime.fromisoformat(value)
    if instant.tzinfo is None:
        raise ValueError("timezone required")
    return instant


def distill_experience(*, sample, catalog, attempts, environment_ref, expires_at):
    """Offline maintainer operation on two authenticated archives of one candidate.

    Each archive contains the original verifier bundle and its server binding.
    Re-evaluate both, independently of any stored PASS or reviewer opinion.
    The output is an unapproved entry, never an executable method.
    """
    frozen = freeze(sample, catalog)
    compiled = compile_method(frozen, sample["methodProposal"])
    if (not re.fullmatch(r"[A-Za-z][A-Za-z0-9._:-]*@[1-9][0-9]*", environment_ref)
            or not sample["context"]["projectFacts"]):
        raise ValueError("invalid source conditions")
    if len(attempts) != 2 or len({a["attemptId"] for a in attempts}) != 2:
        raise ValueError("two distinct verification attempts required")
    first = attempts[0]
    if not all(_digest(first[k]) for k in ("candidateDigest", "baselineDigest")):
        raise ValueError("invalid workspace binding")
    sources, outcomes = [], []
    for attempt in attempts:
        if (attempt["contractDigest"] != frozen.contract_digest or not attempt["attemptId"]
                or not attempt["verifierId"] or attempt["blockers"]
                or any(attempt[k] != first[k] for k in ("candidateDigest", "baselineDigest"))):
            raise ValueError("unbound verification archive")
        report = evaluate(sample=sample, catalog=catalog, attempt_id=attempt["attemptId"],
                          bundle=attempt["bundle"], blockers=attempt["blockers"])
        diagnostics = counterexamples(sample, catalog, report)
        if (report["outcome"] == "UNKNOWN" or set(report["blockers"]) - _FAULTS
                or any(c["status"] == "UNKNOWN" for c in report["checks"])
                or any(c["category"] != "DETECTED" for c in diagnostics["checks"])):
            raise ValueError("unverified method")
        outcomes.append([(c["checkId"], c["instanceId"], c["status"], c["reasonCode"])
                         for c in report["checks"]])
        sources.append(sha256_digest({"attemptId": attempt["attemptId"],
                                      "evidence": [(e["evidenceId"], e["digest"]) for e in report["evidence"]]}))
    if outcomes[0] != outcomes[1]:
        raise ValueError("unreproduced finding")
    faults = sorted({reason for _, _, state, reason in outcomes[0] if state == "FAIL"})
    if set(faults) - _FAULTS:
        raise ValueError("unsupported fault")
    return {
        "version": "experience/v1", **_conditions(sample["context"], sample["contract"], catalog),
        "baselineDigest": first["baselineDigest"], "environmentRef": environment_ref,
        "actionRefs": list(dict.fromkeys(step["actionRef"] for step in compiled["steps"])),
        "faults": faults, "sourceDigests": sources, "redaction": "REFERENCES_ONLY",
        "expiresAt": _expiry(expires_at).isoformat(),
    }


def _reject(entry, ref, config, conditions, allowed, now):
    if entry.keys() != _FIELDS or entry["version"] != "experience/v1":
        return "INVALID_ENTRY"
    if entry["projectId"] != conditions["projectId"]:
        return "PROJECT_MISMATCH"
    if ref in config.get("revokedDigests", []):
        return "REVOKED"
    if ref not in config["approvedDigests"]:
        return "NOT_APPROVED"
    if _expiry(entry["expiresAt"]) <= now:
        return "EXPIRED"
    if not _digest(entry["baselineDigest"]) or entry["baselineDigest"] != config["baselineDigest"]:
        return "BASELINE_MISMATCH"
    if not entry["environmentRef"] or entry["environmentRef"] != config["environmentRef"]:
        return "ENVIRONMENT_MISMATCH"
    sources = entry["sourceDigests"]
    if (len(sources) != 2 or len(set(sources)) != 2
            or not all(_digest(s) and s in config["activeSources"] for s in sources)):
        return "SOURCE_UNAVAILABLE"
    if entry["redaction"] != "REFERENCES_ONLY" or set(entry["faults"]) - _FAULTS:
        return "INVALID_ENTRY"
    if any(entry[k] != v for k, v in conditions.items()):
        return "CONDITIONS_CHANGED"
    refs = entry["actionRefs"]
    if not isinstance(refs, list) or not refs or not set(refs) <= allowed:
        return "UNAVAILABLE_ACTION"
    return None


def plan_with_experience(*, project, now=None, **inputs):
    """Rank equal-cost routes only after fresh inference. Ignore any unusable hint."""
    base = plan_acceptance(**inputs)
    if "experience" not in project:
        return base
    config = project["experience"]
    audit = base["experienceAudit"] = []
    if not isinstance(config, dict) or config.get("enabled") is not True:
        audit.append({"code": "DISABLED"})
        return base
    if not base["canCreate"] or inputs.get("method_proposal") is not None:
        audit.append({"code": "PLAN_UNRESOLVED" if not base["canCreate"] else "EXPLICIT_METHOD"})
        return base
    if (any(not isinstance(config.get(k), list) for k in ("entries", "approvedDigests", "activeSources"))
            or not isinstance(config.get("revokedDigests", []), list)
            or not {"projectId", "nodeId", "harness"} <= inputs["context"].keys()):
        audit.append({"code": "INVALID_CONFIGURATION"})
        return base

    policy = inputs["effective_policy"]
    allowed = set(policy["allowedActions"]).intersection(inputs["available_actions"])
    conditions = _conditions(inputs["context"], base["contract"], inputs["catalog"])
    now = now or datetime.now(timezone.utc)
    for entry in config["entries"]:
        if not isinstance(entry, dict):
            audit.append({"code": "INVALID_ENTRY"})
            continue
        ref = sha256_digest(entry)
        decision = {"entryDigest": ref}
        audit.append(decision)
        try:
            reason = _reject(entry, ref, config, conditions, allowed, now)
        except (TypeError, ValueError, KeyError, OverflowError):
            reason = "INVALID_ENTRY"
        if reason:
            decision["code"] = reason
            continue
        # Recompose using only a permutation of the server's current actions.
        # The original policy, mandatory checks, and authorization remain intact.
        actions = list(dict.fromkeys([*entry["actionRefs"], *policy["allowedActions"]]))
        ranked = plan_acceptance(**{**inputs, "effective_policy": {**policy, "allowedActions": actions}})
        method = ranked["methodProposal"]
        if (not ranked["canCreate"] or ranked["contract"] != base["contract"]
                or method["expectedCost"] != base["methodProposal"]["expectedCost"]
                or list(dict.fromkeys(s["actionRef"] for s in method["steps"])) != entry["actionRefs"]):
            decision["code"] = "NO_EQUIVALENT_ROUTE"
            continue
        if method["steps"] == base["methodProposal"]["steps"]:
            decision["code"] = "NO_CHANGE"
            continue
        decision.update(code="ADOPTED", faults=list(entry["faults"]))
        method.update(origin="EXPERIENCE", reason=f"复验过的项目方法 {ref} 仅用于排序，本轮重新取证。")
        base.update(methodProposal=method, coverage=ranked["coverage"])
        break
    return base
