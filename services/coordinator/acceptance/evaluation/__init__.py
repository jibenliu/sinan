"""Pure acceptance evaluation. The calling transaction authenticates and binds the attempt."""

from __future__ import annotations

from copy import deepcopy
from itertools import chain

from ...sops import sha256_digest
from .admission import CONTROL_CATEGORIES, EvaluationError, admit
from .comparison import compare, established, qualified
from .evidence import audit

__all__ = ["EvaluationError", "evaluate"]


def _unique(codes):
    return list(dict.fromkeys(codes))


def _status(rows):
    if any(row["status"] == "FAIL" for row in rows):
        return "FAIL"
    return "PASS" if rows and all(row["status"] == "PASS" for row in rows) else "UNKNOWN"


def _key(row):
    return f"{row['checkId']}/{row['instanceId']}"


def _claims(record, before, after, status):
    """Check reported results against the comparisons, independently of admission gaps."""
    issues = []
    reason = ("BASELINE_NOT_ESTABLISHED" if after["status"] == "PASS" and status == "UNKNOWN"
              else after["reasonCode"])
    if not record.get("status") or not record.get("reasonCode"):
        issues.append("MISSING_RESULT")
    elif record["status"] != status or record["reasonCode"] != reason:
        issues.append("RESULT_CONFLICT")
    for field, result in (("observation", after), ("baselineObservation", before)):
        raw = record.get(field) or {}
        if raw and raw.get("status") != result["status"]:
            issues.append("RESULT_CONFLICT")
        if any(k in raw and raw[k] != v for k, v in result.items() if k not in ("status", "value")):
            issues.append("RESULT_CONFLICT")
    if record.get("baselineStatus", before["status"]) != before["status"]:
        issues.append("RESULT_CONFLICT")
    return issues


def _evaluate_instance(item, actions, evidence, self_check, browser_version):
    spec, row = item.spec, item.record
    check = spec["check"]
    identity = {
        "criterionId": spec["criterionId"], "checkId": spec["checkId"],
        "instanceId": spec["instanceId"], "probeRef": check["probeRef"],
        "comparatorRef": check["comparatorRef"], "source": "INDEPENDENT_VERIFIER",
        "inputsDigest": sha256_digest(check["inputs"]),
    }
    if row is None:
        return {**identity, "status": "UNKNOWN", "reasonCode": "MISSING_CHECK",
                "reasonCodes": ["MISSING_CHECK"], "evidenceIds": []}

    objective = spec["objective"]
    before = compare(check, item.fixture, row.get("baselineObservation"))
    after = compare(check, item.fixture, row.get("observation"))
    common = []
    if identity["inputsDigest"] != row.get("inputsDigest"):
        common.append("INPUT_MISMATCH")
    if not self_check:
        common.append("SELF_CHECK_FAILED")
    rows = item.trace["W0"] + item.trace["W1"]
    if any(not browser_version or r.get("browserVersion") != browser_version for r in rows):
        common.append("ENVIRONMENT_MISMATCH")
    refs = row.get("evidenceIds", [])

    # Only a recorded, genuinely unavailable FEATURE baseline permits W1-only
    # evaluation. A dropped W0 observation or incomplete claimed run does not.
    unavailable = (objective == "FEATURE" and not item.trace["W0"]
                   and before["reasonCode"] == "FIXTURE_UNAVAILABLE")
    w0 = [] if unavailable else audit(item, "W0", actions, evidence, before)
    w1 = audit(item, "W1", actions, evidence, after)
    untraced = set(refs) - {ref for step in rows for ref in step.get("evidenceIds", [])}
    if untraced and not w0 and not w1:
        common.append("MISSING_STEP")
    baseline_ok = established(objective, item.fixture, before)
    expected = "UNKNOWN" if not baseline_ok and after["status"] == "PASS" else after["status"]
    conflicts = _claims(row, before, after, expected)
    reasons = []
    if after["status"] != "PASS":
        reasons.append(after["reasonCode"])
    if not baseline_ok:
        reasons.append("BASELINE_NOT_ESTABLISHED")
    if before["status"] == "UNKNOWN" and not unavailable:
        w0.append("BASELINE_UNAVAILABLE")
        w0.append(before["reasonCode"])
    reasons = _unique(reasons + common + w0 + w1 + conflicts)
    # A verified W1 fault remains a failure when the mandatory W0 is missing.
    # Keep both the fault and the unresolved prerequisites in the report.
    status = expected
    if common or w1 or (status == "PASS" and (w0 or conflicts)):
        status = "UNKNOWN"
    baseline = "UNKNOWN" if common or w0 else before["status"]
    if not reasons:
        reasons = ["MATCH"]
    primary = "RESULT_CONFLICT" if "RESULT_CONFLICT" in reasons else reasons[0]
    source = "VERIFIER_CHECKED" if after["status"] == "FAIL" else "UNVERIFIED"
    if after["value"] is not None:
        source = "COORDINATOR_RECOMPUTED"
    return {
        **identity, "status": status, "reasonCode": primary, "reasonCodes": reasons,
        "reportedStatus": row.get("status"), "reportedReasonCode": row.get("reasonCode"),
        "reportedInputsDigest": row.get("inputsDigest"),
        "comparisonSource": source,
        **({"reportedObservations": {k: row.get(k) for k in ("observation", "baselineObservation")}}
           if "RESULT_CONFLICT" in reasons else {}),
        "observation": after, "baselineObservation": before,
        "baselineStatus": baseline, "baselineEstablished": baseline_ok and not (common or w0),
        "regression": baseline == "PASS" and status == "FAIL",
        "alreadyPresent": objective == "FEATURE" and baseline == status == "PASS",
        "evidenceIds": refs,
    }


def _parent(criterion, children):
    return {
        "criterionId": criterion["id"], "objective": criterion["objective"],
        "required": criterion["required"], "status": _status(children),
        "checks": [_key(c) for c in children],
        "failed": [_key(c) for c in children if c["status"] == "FAIL"],
        "unknown": [_key(c) for c in children if c["status"] == "UNKNOWN"],
        "reasonCodes": _unique(code for c in children for code in c["reasonCodes"] if code != "MATCH"),
    }


def _counts(parents):
    return {"total": len(parents), "passed": sum(p["status"] == "PASS" for p in parents),
            "failed": sum(p["status"] == "FAIL" for p in parents),
            "unknown": sum(p["status"] == "UNKNOWN" for p in parents)}


def evaluate(*, sample: dict, catalog: dict, attempt_id: str,
             bundle: dict, blockers: list[str]) -> dict:
    """Evaluate one submission. External blockers prevent FINAL without changing functional results.

    sample and catalog come from the frozen grant, including the compiled proposal.
    bundle contains the verifier's observations. It cannot supply authority grants.
    """
    items, controls, evidence = admit(sample, catalog, attempt_id, bundle)
    details = bundle.get("controlDetails", {})
    checks, self_checks = [], {}
    browser_version = next((r.get("browserVersion") for r in bundle.get("methodTrace", [])), None)
    totals = dict.fromkeys(CONTROL_CATEGORIES, 0)
    for (key, _), item in items.items():
        if key not in self_checks:
            self_checks[key] = qualified(item.spec["check"], item.fixture, controls.get(key), details.get(key))
            category = controls.get(key, {}).get("negative", "UNAVAILABLE")
            if category not in CONTROL_CATEGORIES or (category == "DETECTED" and not self_checks[key]):
                category = "INVALID"
            totals[category] += 1
        checks.append(_evaluate_instance(item, catalog["actions"], evidence, self_checks[key], browser_version))
    criteria = [_parent(p, [c for c in checks if c["criterionId"] == p["id"]])
                for p in sample["contract"]["criteria"]]
    required = [p for p in criteria if p["required"]]
    outcome = _status(required)
    summary = {
        "required": _counts(required), "advisory": _counts([p for p in criteria if not p["required"]]),
        "failed": list(chain.from_iterable(p["failed"] for p in required)),
        "unknown": list(chain.from_iterable(p["unknown"] for p in required)),
        "conflicts": [_key(c) for c in checks if "RESULT_CONFLICT" in c["reasonCodes"]],
        "regressions": [_key(c) for c in checks if c.get("regression")],
        "functionalPass": outcome == "PASS",
    }
    reasons = list(blockers)
    if not required:
        reasons.append("EMPTY_REQUIRED_SET")
    reasons.extend(code for p in required for code in p["reasonCodes"])
    if summary["conflicts"]:
        reasons.append("RESULT_CONFLICT")
    if sum(e.get("byteSize") or 0 for e in evidence.values()) > 32 * 1024 * 1024:
        reasons.append("EVIDENCE_BUDGET_EXCEEDED")
    return deepcopy({
        "criteria": criteria, "summary": summary, "checks": checks,
        "evidence": list(evidence.values()), "methodTrace": bundle.get("methodTrace", []),
        "controls": list(controls.values()), "controlDetails": details, "controlSummary": totals,
        "outcome": outcome, "eligible": outcome == "PASS" and not reasons, "blockers": _unique(reasons),
    })
