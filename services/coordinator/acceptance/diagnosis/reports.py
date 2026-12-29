"""Facts from settled, coordinator-evaluated reports. Never interpret evidence previews."""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy

from ...sops import sha256_digest
from ..evaluation.comparison import APP_FAILURES


# Only failures of the probe itself can be retried after confirmed recovery.
_ENVIRONMENT = {"BROWSER_UNAVAILABLE", "DRIVER_TIMEOUT", "TEST_UNAVAILABLE", "PROBE_UNAVAILABLE"}
# B3 emits these additional gaps when the driver cannot even run its controls.
_INTERRUPTED = {"BASELINE_UNAVAILABLE", "BASELINE_NOT_ESTABLISHED", "SELF_CHECK_FAILED",
                "MISSING_STEP", "MISSING_EVIDENCE"}
_CONFLICT = {"RESULT_CONFLICT", "INPUT_MISMATCH", "UNKNOWN_COMPARATOR", "UNRESOLVED_CANDIDATE_FAILURE"}
# Accept references to the observed result, not an unrelated screenshot or a
# new navigation timestamp. These kinds are bound to the value by B3.
_OBSERVATIONS = {
    "ORDER_MISMATCH": {"visibleIds"},
    "COUNT_MISMATCH": {"rows"},
    "NO_MOTION": {"angleSeries"},
    "NO_STABLE_STOP": {"angleSeries"},
    "PRIZE_MISMATCH": {"geometry", "resultText"},
}


def key(row):
    return row["checkId"], row["instanceId"]


def required(report):
    ids = {item["criterionId"] for item in report["criteria"] if item["required"]}
    return [row for row in report["checks"] if row["criterionId"] in ids]


def difference(row):
    """Exclude trial, clock, attempt, sampling rate and other incidental detail."""
    observation, reason = row["observation"], row["reasonCode"]
    if reason == "COUNT_MISMATCH":
        return {k: observation[k] for k in ("missing", "extra")}
    if reason == "ORDER_MISMATCH":
        return {"pages": observation["value"]}
    if reason == "PRIZE_MISMATCH":
        return {k: observation[k] for k in ("expectedPrize", "displayed")}
    if reason in {"NO_MOTION", "NO_STABLE_STOP"}:
        return {"starts": reason != "NO_MOTION", "stops": reason != "NO_STABLE_STOP"}
    # An application exception may have interrupted collection before any value.
    return {}


def fingerprint(row):
    return sha256_digest([row["checkId"], row["reasonCode"], difference(row)])


def _failures(report, rows):
    entries = {e["evidenceId"]: e for e in report["evidence"]}
    traces = defaultdict(list)
    for step in report["methodTrace"]:
        if step["workspaceRev"] == "W1":
            traces[key(step)].append(step)
    failures = []
    for row in rows:
        if row["status"] != "FAIL":
            continue
        code = row["reasonCode"]
        steps = traces[key(row)]
        kinds = _OBSERVATIONS.get(code)
        refs = [ref for step in steps for ref in step.get("evidenceIds", [])
                if ref in row["evidenceIds"] and ref in entries
                and entries[ref].get("availability") == "AVAILABLE" and entries[ref].get("digest")
                and (kinds is None or entries[ref]["kind"] in kinds)]
        failures.append({
            "criterionId": row["criterionId"], "checkId": row["checkId"], "instanceId": row["instanceId"],
            "reasonCode": code, "fingerprint": fingerprint(row), "actual": difference(row),
            "steps": [step["actionRef"] for step in steps], "evidenceIds": refs,
        })
    return failures


def _classify(report, rows, failures):
    blockers = set(report["blockers"])
    if blockers & _CONFLICT:
        return "CONFLICT", next(code for code in report["blockers"] if code in _CONFLICT)
    observed = {reason for row in rows for reason in row["reasonCodes"]}
    for code in report["blockers"]:
        if code not in observed:
            return "BLOCKED", code
    if report["summary"]["regressions"]:
        return "BLOCKED", "NEW_REGRESSION"
    if report["eligible"]:
        return "PASS", "REVIEW_REQUIRED"
    unknown = [row for row in rows if row["status"] == "UNKNOWN"]
    if unknown:
        if (not failures and blockers <= _ENVIRONMENT | _INTERRUPTED
                and all(row.get("observation", {}).get("reasonCode") in _ENVIRONMENT for row in unknown)):
            return "ENVIRONMENT", unknown[0]["observation"]["reasonCode"]
        return "MISSING_OBSERVATION", unknown[0]["reasonCode"]
    if not failures:
        return "BLOCKED", next(iter(report["blockers"]), "NO_REQUIRED_FAILURE")
    reasons = {f["reasonCode"] for f in failures}
    if blockers - reasons:
        return "BLOCKED", next(code for code in report["blockers"] if code not in reasons)
    if (not reasons <= (_OBSERVATIONS.keys() | set(APP_FAILURES))
            or any(not f["evidenceIds"] for f in failures)
            or any(not row.get("baselineEstablished") for row in rows)):
        return "MISSING_OBSERVATION", "INCOMPLETE_FAILURE"
    return "PRODUCT", failures[0]["reasonCode"]


def diagnose(report):
    """Classify a B3 report without granting an action, even when eligible."""
    rows = required(report)
    failures = _failures(report, rows)
    category, reason = _classify(report, rows, failures)
    return {"category": category, "reasonCode": reason, "failures": deepcopy(failures)}
