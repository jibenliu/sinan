"""Diagnostic mutations on isolated control copies, never on a candidate or a grant."""
from __future__ import annotations

from copy import deepcopy

from ...sops import sha256_digest
from ..evaluation.admission import CONTROL_CATEGORIES
from ..evaluation.comparison import compare, qualified


def _mutate(ref, fixture, good):
    # Keep all unrelated observations (geometry, page count, filter, etc.) fixed.
    bad = {k: deepcopy(good[k]) for k in ("value", "pointerDeg", "sectors", "filterState") if k in good}
    value = bad["value"]
    if ref == "interactionMismatch@1":
        fault = fixture["negativeControl"]
        value[fault["index"]] = deepcopy(fault["event"])
    elif ref == "wrongLabel@1":
        value["display"] = next(prize for prize in fixture["prizes"] if prize != value["display"])
    elif ref == "stationary@1":
        value[:] = [value[0]] * len(value)
    elif ref == "duplicateRow@1":
        value[1][0] = value[0][-1]
    elif ref == "equalCountMissingId@1":
        last = next(page for page in reversed(value) if page)
        last[-1] = next(item for page in value for item in page if item != last[-1])
    else:
        raise ValueError("UNKNOWN_CONTROL")
    return bad


def _exercise(check, fixture, control, detail):
    if not control or not detail:
        return "UNAVAILABLE", "MISSING_CONTROL"
    positive, negative = detail.get("positive"), detail.get("negative")
    if not positive or not negative:
        return "UNAVAILABLE", "MISSING_OBSERVATION"
    if not qualified(check, fixture, control, detail):
        for obs in (positive, negative):
            if obs.get("status") == "UNKNOWN":
                return "UNAVAILABLE", obs.get("reasonCode") or "MISSING_OBSERVATION"
        if positive.get("status") != "PASS":
            return "INVALID", "POSITIVE_FAILED"
        if positive.get("value") == negative.get("value"):
            return "EQUIVALENT", "NO_MUTATION"
        return "UNDETECTED", "TARGET_FAILURE_NOT_VERIFIED"

    # First require the actual end-to-end controls to pass. A generated
    # diagnostic can never rescue an unrelated failing assertion or a timeout.
    bad = _mutate(check["selfCheckRef"], fixture, positive)
    result = compare(check, fixture, bad)
    if result["status"] == "UNKNOWN":
        return "UNAVAILABLE", result["reasonCode"]
    if not qualified(check, fixture, control, {**detail, "negative": result}):
        return "UNDETECTED", "TARGET_FAILURE_NOT_VERIFIED"
    return "DETECTED", result["reasonCode"]


def counterexamples(sample, catalog, report):
    """Exercise each registered fault once, retaining no raw observation copies."""
    controls = {c["checkId"]: c for c in report["controls"]}
    counts = dict.fromkeys(CONTROL_CATEGORIES, 0)
    rows = []
    for item in sample["contract"]["criteria"]:
        for check in item["checks"]:
            key = check["id"]
            fixture = catalog["fixtures"][check["inputs"]["fixture"]]
            try:
                state, reason = _exercise(check, fixture, controls.get(key), report["controlDetails"].get(key))
            except (ValueError, TypeError, IndexError, KeyError, StopIteration, OverflowError):
                state, reason = "INVALID", "INVALID_CONTROL"
            counts[state] += 1
            rows.append({"criterionId": item["id"], "checkId": key, "ref": check["selfCheckRef"],
                         "category": state, "reasonCode": reason})
    return {"checks": rows, "counts": counts, "methodDigest": sha256_digest(sample["methodProposal"])}
