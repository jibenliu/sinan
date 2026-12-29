"""Local comparator diagnostics. These observations never qualify a candidate."""

from __future__ import annotations

import math
from collections import Counter
from copy import deepcopy

from ..sops import canonical_json


def _pages(fixture):
    if "pages" in fixture:
        pages = fixture["pages"]
    else:
        rows, size = fixture["rows"], fixture["pageSize"]
        pages = [rows[i:i + size] for i in range(0, len(rows), size)]
    if "filter" in fixture:
        selected = set(fixture[fixture["filter"]])
        pages = [[key for key in page if key in selected] for page in pages]
    return pages


def _flatten(pages):
    return [key for page in pages for key in page]


def expected_for(comparator, fixture):
    """Use only the registered independent fixture, never a proposed observation."""
    if comparator == "ids.multiset@1":
        return {"counts": dict(Counter(_flatten(_pages(fixture))))}
    if comparator == "ids.ordered@1":
        return {"orderedIds": _flatten(_pages(fixture))}
    if comparator == "animation.motion@1":
        return {"starts": True, "stops": True}
    if comparator in ("wheel.sector.equals@1", "interaction.trace@1"):
        return {"allMatch": True}
    raise ValueError("UNKNOWN_COMPARATOR")


def control_examples(comparator, fixture):
    """Suggest one valid observation and a single mutation for a maintainer.

    A suggestion is not a registered control. Missing controls still block creation.
    """
    if comparator == "interaction.trace@1":
        positive = deepcopy([options[0] for options in fixture["allowedEvents"]])
        fault = fixture["negativeControl"]
        if (type(fault["index"]) is not int or not 0 <= fault["index"] < len(positive)
                or not isinstance(fault["variant"], str) or not fault["variant"]):
            raise ValueError("INVALID_CONTROL")
        negative = deepcopy(positive)
        negative[fault["index"]] = deepcopy(fault["event"])
        return {"positive": positive, "negative": negative}
    if comparator == "ids.multiset@1":
        positive = [page.copy() for page in _pages(fixture)]
    elif comparator == "ids.ordered@1":
        rows, size = _flatten(_pages(fixture)), fixture["pageSize"]
        positive = [rows[i:i + size] for i in range(0, len(rows), size)]
    elif comparator == "animation.motion@1":
        return {"positive": [0, 90, 90, 90], "negative": [0, 0, 0, 0]}
    elif comparator == "wheel.sector.equals@1":
        prizes = fixture["prizes"]
        rotation = (fixture["pointerDegrees"] - 180 / len(prizes)) % 360
        return {
            "positive": {"rotation": rotation, "display": prizes[0]},
            "negative": {"rotation": rotation, "display": prizes[1]},
        }
    else:
        raise ValueError("UNKNOWN_COMPARATOR")
    negative = [page.copy() for page in positive]
    ids = _flatten(positive)
    last = next(page for page in reversed(negative) if page)
    # Keep total size constant whenever possible to expose duplicate-plus-omission.
    replacement = next((key for key in ids if key != last[-1]), None)
    if replacement is None:
        last.append(last[-1])
    else:
        last[-1] = replacement
    return {"positive": positive, "negative": negative}


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def trace_matches(fixture, value):
    """Compare ordered raw observations with the independent, per-step alternatives."""
    allowed = fixture["allowedEvents"]
    if not allowed or not isinstance(value, list) or len(value) != len(allowed):
        return None
    matched = True
    for actual, options in zip(value, allowed, strict=True):
        if (not isinstance(actual, dict) or not options or actual.keys() != options[0].keys()
                or actual.get("event") != options[0]["event"]):
            return None
        # Keep JSON booleans distinct from numbers, including inside nested events.
        if not any(canonical_json(actual) == canonical_json(option) for option in options):
            matched = False
    return matched


def trace_mutation(fixture, positive, negative):
    """A different failing event cannot qualify the nominated negative control."""
    fault = fixture["negativeControl"]
    changed = [i for i, (a, b) in enumerate(zip(positive, negative, strict=True))
               if canonical_json(a) != canonical_json(b)]
    return (changed == [fault["index"]]
            and canonical_json(negative[changed[0]]) == canonical_json(fault["event"]))


def _compare(comparator, fixture, value):
    """Return None for unusable observations, distinct from a detected fault."""
    if comparator == "interaction.trace@1":
        return trace_matches(fixture, value)
    if comparator == "animation.motion@1":
        if isinstance(value, list) and len(value) >= 4 and all(map(_finite, value)):
            return len(set(value)) > 1 and len(set(value[-3:])) == 1
    elif comparator == "wheel.sector.equals@1":
        prizes = fixture["prizes"]
        if (isinstance(value, dict) and _finite(value.get("rotation"))
                and value.get("display") in prizes):
            position = (fixture["pointerDegrees"] - value["rotation"]) % 360 * len(prizes) / 360
            if not position.is_integer():
                return prizes[int(position)] == value["display"]
    elif isinstance(value, list) and all(
        isinstance(page, list) and all(isinstance(key, str) and key for key in page)
        for page in value
    ):
        if comparator == "ids.multiset@1" and len(value) == len(fixture["pages"]):
            return Counter(_flatten(value)) == Counter(_flatten(_pages(fixture)))
        if comparator == "ids.ordered@1" and value:
            rows, size = _flatten(_pages(fixture)), fixture["pageSize"]
            return value == [rows[i:i + size] for i in range(0, len(rows), size)]
    return None


def control_id(fixture, comparator, controls):
    """Prefer an explicit binding. Legacy A-1 only labels vectors by check id."""
    explicit = fixture.get("checkIds", {}).get(comparator)
    if explicit is not None:
        return explicit
    matches = [
        key for key, pair in controls.items()
        if _compare(comparator, fixture, pair.get("positive")) is True
    ]
    return matches[0] if len(matches) == 1 else None


def _baseline_ok(objective, comparator, fixture, baseline):
    if objective == "FEATURE":
        return True
    result = _compare(comparator, fixture, baseline)
    if objective == "PRESERVE":
        return result is True
    failure = fixture.get("baselineFailure")
    if result is not False or not failure or comparator != "ids.ordered@1":
        return False
    page = failure["page"] - 1
    return (0 < page < len(baseline) and bool(baseline[page]) and bool(baseline[page - 1])
            and baseline[page][0] == failure["firstId"] == failure["duplicate"]
            == baseline[page - 1][-1])


def validate_controls(contract, catalog, controls):
    """List unproven checks without using examples as evidence of verification."""
    gaps = []
    for criterion in contract["criteria"]:
        for check in criterion["checks"]:
            key = check["id"]
            fixture = catalog["fixtures"].get(check["inputs"]["fixture"])
            comparator = check["comparatorRef"]
            pair = controls.get(key, {})
            try:
                if not fixture or comparator not in fixture["comparators"]:
                    gaps.append({"code": "UNKNOWN_REFERENCE", "checkId": key})
                elif (check["expectedSourceRef"] != fixture["oracle"]
                      or check["expected"] != expected_for(comparator, fixture)):
                    gaps.append({"code": "ORACLE_MISMATCH", "checkId": key})
                elif key != fixture.get("checkIds", {}).get(comparator, key):
                    gaps.append({"code": "CONTROL_ID_MISMATCH", "checkId": key})
                elif not _baseline_ok(criterion["objective"], comparator, fixture, pair.get("baseline")):
                    gaps.append({"code": "BASELINE_NOT_ESTABLISHED", "checkId": key})
                else:
                    examples = control_examples(comparator, fixture)
                    for kind, wanted in (("positive", True), ("negative", False)):
                        if (_compare(comparator, fixture, examples[kind]) is not wanted
                                or _compare(comparator, fixture, pair.get(kind)) is not wanted
                                or (comparator == "interaction.trace@1" and kind == "negative"
                                    and not trace_mutation(fixture, pair["positive"], pair["negative"]))):
                            gaps.append({"code": "CONTROL_MISMATCH", "checkId": key, "control": kind})
            except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError, StopIteration, OverflowError):
                gaps.append({"code": "INVALID_CONTROL", "checkId": key})
    return gaps
