"""Node-side observations and diagnostics. The coordinator decides acceptance."""

from collections import Counter

from services.coordinator.sops import canonical_json

from .driver import expected_pages

ANGULAR_TOLERANCE = 0.5
APP_FAILURES = {"APP_ERROR", "FILTER_NOT_APPLIED", "PAGE_TRAIL_INCOMPLETE", "INVALID_CSV"}


def unavailable(reason):
    return {"value": None, "status": "UNKNOWN", "reasonCode": reason}


def _result(value, ok, failure, **details):
    return {"value": value, "status": "PASS" if ok else "FAIL",
            "reasonCode": "MATCH" if ok else failure, **details}


def _pointer(fixture, expected, evidence):
    geometry = evidence["geometry"]
    sectors = geometry["sectors"]
    displayed = evidence["resultText"]
    if not sectors or [s[2] for s in sectors] != fixture["prizes"]:
        return unavailable("GEOMETRY_UNAVAILABLE")
    end = 0
    for left, right, _ in sectors:
        if left != end or not left < right <= 360:
            return unavailable("GEOMETRY_UNAVAILABLE")
        end = right
    offset = (geometry["pointerDeg"] - fixture["pointerDegrees"] + 180) % 360 - 180
    if end != 360 or abs(offset) >= ANGULAR_TOLERANCE:
        return unavailable("GEOMETRY_UNAVAILABLE")
    angle = (geometry["pointerDeg"] - geometry["rotationDeg"]) % 360
    value = {"rotation": geometry["rotationDeg"], "display": displayed}
    data = {**geometry, "displayed": displayed, "localDeg": angle}
    for left, right, prize in sectors:
        if left <= angle < right:
            if min(angle - left, right - angle) < ANGULAR_TOLERANCE:
                return {**unavailable("SECTOR_BOUNDARY"), **data, "value": value}
            return _result(value, expected["allMatch"] and displayed == prize,
                           "PRIZE_MISMATCH", expectedPrize=prize, **data)
    return unavailable("GEOMETRY_UNAVAILABLE")


def observe(check, fixture, result):
    reason = result.get("reason")
    if reason:
        return _result(None, False, reason) if reason in APP_FAILURES else unavailable(reason)
    trace = result["trace"]
    evidence = {k: v for step in trace for k, v in step["evidence"].items()}
    if not set(check["requiredEvidence"]) <= evidence.keys():
        return unavailable("MISSING_EVIDENCE")
    comparator, expected = check["comparatorRef"], check["expected"]
    if comparator == "animation.motion@1":
        series = evidence["angleSeries"]
        starts = len(set(series)) > 1
        stops = len(series) >= 3 and len(set(series[-3:])) == 1
        ok = {"starts": starts, "stops": stops} == expected
        return _result(series, ok, "NO_MOTION" if not starts else "NO_STABLE_STOP")
    if comparator == "wheel.sector.equals@1":
        return _pointer(fixture, expected, evidence)
    if comparator == "interaction.trace@1":
        actual = evidence["interactionTrail"]
        allowed = fixture["allowedEvents"]
        if not allowed or not isinstance(actual, list) or len(actual) != len(allowed):
            return unavailable("INVALID_OBSERVATION")
        for event, options in zip(actual, allowed, strict=True):
            if (not isinstance(event, dict) or not options or event.keys() != options[0].keys()
                    or event.get("event") != options[0]["event"]):
                return unavailable("INVALID_OBSERVATION")
        ok = all(canonical_json(event) in map(canonical_json, options)
                 for event, options in zip(actual, allowed, strict=True))
        return _result(actual, ok, "INTERACTION_MISMATCH")
    if comparator == "ids.ordered@1":
        pages = evidence["visibleIds"]
        expected_ids = fixture.get("active", fixture["rows"])
        ok = pages == expected_pages(fixture) and expected_ids == expected["orderedIds"]
        if evidence["testReport"]["status"] != ("PASS" if ok else "FAIL"):
            return unavailable("TEST_CONFLICT")
        return _result(pages, ok, "ORDER_MISMATCH", filterState=evidence["filterState"])
    if comparator == "ids.multiset@1":
        pages = [entry["evidence"]["rows"] for entry in trace if "rows" in entry["evidence"]]
        if len(pages) != len(fixture["pages"]):
            return unavailable("MISSING_EVIDENCE")
        counts = Counter(i for page in pages for i in page)
        selected = set(fixture[fixture["filter"]])
        target = Counter(i for page in fixture["pages"] for i in page if i in selected)
        if dict(target) != expected["counts"]:
            return unavailable("EXPECTED_SOURCE_MISMATCH")
        return _result(pages, counts == target, "COUNT_MISMATCH", counts=dict(counts),
                       missing=dict(target - counts), extra=dict(counts - target))
    return unavailable("UNKNOWN_COMPARATOR")


def compare_versions(objective, fixture, before, after):
    baseline = before["status"]
    established = True
    if objective == "PRESERVE":
        established = baseline == "PASS"
    if objective == "BUGFIX":
        failure = fixture["baselineFailure"]
        index = failure["page"] - 1
        pages = before["value"] or []
        established = bool(
            before["reasonCode"] == "ORDER_MISMATCH" and 0 < index < len(pages)
            and pages[index] and pages[index - 1]
            and pages[index][0] == failure["firstId"] == pages[index - 1][-1] == failure["duplicate"]
        )
    status, reason = after["status"], after["reasonCode"]
    if not established and status == "PASS":
        status, reason = "UNKNOWN", "BASELINE_NOT_ESTABLISHED"
    return {
        "status": status, "reasonCode": reason,
        "baselineObservation": before, "observation": after, "baselineStatus": baseline,
        "baselineEstablished": established, "regression": baseline == "PASS" and status == "FAIL",
        "alreadyPresent": objective == "FEATURE" and baseline == status == "PASS",
    }
