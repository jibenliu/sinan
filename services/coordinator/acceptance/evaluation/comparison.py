"""Independent v1 comparisons. Only the confirmed check supplies expectations."""

from __future__ import annotations

from collections import Counter
from math import isfinite

from ...acceptance_planning.controls import expected_for, trace_matches, trace_mutation

APP_FAILURES = ("APP_ERROR", "FILTER_NOT_APPLIED", "PAGE_TRAIL_INCOMPLETE", "INVALID_CSV")
_ANGLE_TOLERANCE = 0.5
_CONTROL_FAULT = {
    "interactionMismatch@1": "INTERACTION_MISMATCH",
    "stationary@1": "NO_MOTION", "wrongLabel@1": "PRIZE_MISMATCH",
    "duplicateRow@1": "ORDER_MISMATCH", "equalCountMissingId@1": "COUNT_MISMATCH",
}


def _number(x):
    return type(x) in (int, float) and -1e15 < x < 1e15 and isfinite(x)


def _pages(value):
    return isinstance(value, list) and all(
        isinstance(page, list) and all(isinstance(k, str) and k for k in page)
        for page in value
    )


def _unknown(reason):
    return {"status": "UNKNOWN", "reasonCode": reason, "value": None}


def _result(value, ok, error, **data):
    return {"status": "PASS" if ok else "FAIL", "reasonCode": "MATCH" if ok else error,
            "value": value, **data}


def _wheel(fixture, obs):
    sectors, angle, value = obs.get("sectors"), obs.get("pointerDeg"), obs["value"]
    if (not _number(angle) or abs((angle - fixture["pointerDegrees"] + 180) % 360 - 180) >= _ANGLE_TOLERANCE
            or not isinstance(value, dict) or not _number(value.get("rotation"))
            or not isinstance(value.get("display"), str)
            or not isinstance(sectors, list) or len(sectors) != len(fixture["prizes"])):
        return _unknown("GEOMETRY_UNAVAILABLE")
    end = 0
    for sector, prize in zip(sectors, fixture["prizes"]):
        if (not isinstance(sector, list) or len(sector) != 3 or sector[2] != prize
                or not _number(sector[0]) or not _number(sector[1])
                or not end == sector[0] < sector[1] <= 360):
            return _unknown("GEOMETRY_UNAVAILABLE")
        end = sector[1]
    if end != 360:
        return _unknown("GEOMETRY_UNAVAILABLE")
    local = (angle - value["rotation"]) % 360
    geometry = {"sectors": sectors, "pointerDeg": angle, "localDeg": local,
                "rotationDeg": value["rotation"], "displayed": value["display"]}
    for left, right, prize in sectors:
        if left <= local < right:
            if min(local - left, right - local) < _ANGLE_TOLERANCE:
                return {**_unknown("SECTOR_BOUNDARY"), "value": value, **geometry}
            return _result(value, value["display"] == prize, "PRIZE_MISMATCH",
                           expectedPrize=prize, **geometry)
    return _unknown("GEOMETRY_UNAVAILABLE")


def compare(check, fixture, obs):
    """Do not reuse the verifier's verdict, derived angles, counts or failure lists."""
    if not obs:
        return _unknown("MISSING_OBSERVATION")
    value, reason = obs.get("value"), obs.get("reasonCode")
    if value is None:
        if reason in APP_FAILURES:
            return _result(None, False, reason)
        if obs.get("status") == "UNKNOWN" and isinstance(reason, str) and reason != "MATCH":
            return _unknown(reason)
        return _unknown("MISSING_OBSERVATION")
    ref, expected = check["comparatorRef"], check["expected"]
    if ref == "wheel.sector.equals@1":
        return _wheel(fixture, obs)
    if ref == "animation.motion@1":
        if not isinstance(value, list) or len(value) < 4 or not all(map(_number, value)):
            return _unknown("MISSING_OBSERVATION")
        starts = min(value) != max(value)
        stops = value[-1] == value[-2] == value[-3]
        return _result(value, {"starts": starts, "stops": stops} == expected,
                       "NO_MOTION" if not starts else "NO_STABLE_STOP")
    if ref == "interaction.trace@1":
        ok = trace_matches(fixture, value)
        if ok is None:
            return _unknown("INVALID_OBSERVATION")
        return _result(value, ok, "INTERACTION_MISMATCH")
    if not _pages(value):
        return _unknown("INVALID_OBSERVATION")
    if ref == "ids.ordered@1":
        rows, size = expected["orderedIds"], fixture["pageSize"]
        target = [rows[i:i + size] for i in range(0, len(rows), size)]
        state = "true" if fixture.get("filter") else "false"
        if obs.get("filterState") != state or len(value) != len(target):
            return _unknown("INPUT_MISMATCH")
        return _result(value, value == target, "ORDER_MISMATCH", filterState=state)
    if ref == "ids.multiset@1":
        if len(value) != len(fixture["pages"]):
            return _unknown("MISSING_EVIDENCE")
        target = Counter(expected["counts"])
        actual = Counter(key for page in value for key in page)
        return _result(value, actual == target, "COUNT_MISMATCH", counts=dict(actual),
                       missing=dict(target - actual), extra=dict(actual - target))
    return _unknown("UNKNOWN_COMPARATOR")


def established(objective, fixture, before):
    if objective == "FEATURE":
        return True
    if objective == "PRESERVE":
        return before["status"] == "PASS"
    failure = fixture["baselineFailure"]
    i, pages = failure["page"] - 1, before["value"]
    return bool(before["status"] == "FAIL" and before["reasonCode"] == "ORDER_MISMATCH"
                and 0 < i < len(pages) and pages[i] and pages[i - 1]
                and pages[i][0] == pages[i - 1][-1] == failure["firstId"] == failure["duplicate"])


def _mutation(ref, positive, negative, fixture):
    """Require the registered fault, not just any failed negative observation."""
    good, bad = positive["value"], negative["value"]
    if ref == "interactionMismatch@1":
        return trace_mutation(fixture, good, bad)
    if ref == "wrongLabel@1":
        return (good["rotation"] == bad["rotation"] and positive["sectors"] == negative["sectors"]
                and bad["display"] in fixture["prizes"])
    if ref == "duplicateRow@1":
        changed = [i for i, (left, right) in enumerate(zip(good, bad)) if left != right]
        if len(changed) != 1 or changed[0] == 0:
            return False
        i = changed[0]
        return bad[i] == [good[i - 1][-1], *good[i][1:]]
    if ref == "equalCountMissingId@1":
        return (sum(negative["missing"].values()) == sum(negative["extra"].values()) == 1
                and set(negative["extra"]) <= positive["counts"].keys())
    return ref == "stationary@1" and len(set(bad)) == 1


def qualified(check, fixture, control, detail):
    ref = check["selfCheckRef"]
    if (not detail or detail.get("qualified") is not True
            or not control or control != detail.get("control")
            or control.get("positive") != "PASS" or control.get("negative") != "DETECTED"
            or ref not in _CONTROL_FAULT):
        return False
    try:
        if check["expected"] != expected_for(check["comparatorRef"], fixture):
            return False
    except ValueError:
        return False
    positive = compare(check, fixture, detail.get("positive"))
    negative = compare(check, fixture, detail.get("negative"))
    return (positive["status"] == "PASS" and negative["status"] == "FAIL"
            and negative["reasonCode"] == _CONTROL_FAULT[ref]
            and all(detail[k].get(field) == result[field]
                    for k, result in (("positive", positive), ("negative", negative))
                    for field in ("status", "reasonCode"))
            and _mutation(ref, positive, negative, fixture))
