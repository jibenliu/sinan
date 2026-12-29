"""Synthetic A-1 comparison vectors, never evidence from a real candidate."""

from collections import Counter

from services.coordinator.sops import sha256_digest

from .boundary import BoundaryError, instances, loads


def _flatten(pages):
    return [row for page in pages for row in page]


def _compare(check, fixture, observation):
    """The fixtures use equal sectors, fixed samples and exact IDs."""
    expected = check["expected"]
    comparator = check["comparatorRef"]
    if comparator == "animation.motion@1":
        started = len(set(observation)) > 1
        stopped = len(observation) >= 3 and len(set(observation[-3:])) == 1
        return {"starts": started, "stops": stopped} == expected
    if comparator == "wheel.sector.equals@1":
        prizes = fixture["prizes"]
        angle = (fixture["pointerDegrees"] - observation["rotation"]) % 360
        sector = angle * len(prizes) / 360
        if sector.is_integer():
            return None
        return expected["allMatch"] and observation["display"] == prizes[int(sector)]
    if comparator == "ids.ordered@1":
        ids = fixture.get("active", fixture["rows"])
        size = fixture["pageSize"]
        return expected["orderedIds"] == ids and observation == [
            ids[offset:offset + size] for offset in range(0, len(ids), size)
        ]
    if comparator == "ids.multiset@1":
        counts = Counter(i for i in _flatten(fixture["pages"]) if i in fixture["paid"])
        return (
            len(observation) == len(fixture["pages"])
            and counts == expected["counts"]
            and Counter(_flatten(observation)) == counts
        )
    raise BoundaryError("UNKNOWN_COMPARATOR", comparator)


def _baseline(objective, fixture, vector, check):
    if objective == "PRESERVE":
        return "baseline" in vector and _compare(check, fixture, vector["baseline"]) is True
    if objective == "BUGFIX":
        pages = vector.get("baseline", [])
        failure = fixture["baselineFailure"]
        index = failure["page"] - 1
        return (
            0 < index < len(pages) and bool(pages[index]) and bool(pages[index - 1])
            and pages[index][0] == failure["firstId"] == pages[index - 1][-1] == failure["duplicate"]
        )
    return True


def control_report(frozen, method, vectors):
    """Require passing and failing controls for each comparator in the example."""
    sample, catalog = loads(frozen.confirmed), loads(frozen.catalog)
    controls, checked = [], set()
    for entry in instances(sample["contract"], catalog):
        check = entry["check"]
        if check["id"] in checked:
            continue
        checked.add(check["id"])
        vector = vectors.get(check["id"], {})
        fixture = catalog["fixtures"][check["inputs"]["fixture"]]
        if not _baseline(entry["objective"], fixture, vector, check):
            raise BoundaryError("BASELINE_NOT_ESTABLISHED", check["id"])
        for label, wanted in (("positive", True), ("negative", False)):
            if label not in vector or _compare(check, fixture, vector[label]) is not wanted:
                raise BoundaryError("CONTROL_MISMATCH", check["id"] + "/" + label)
        controls.append({
            "checkId": check["id"], "ref": check["selfCheckRef"],
            "positive": "PASS", "negative": "DETECTED",
        })
    return {
        "methodDigest": sha256_digest(method),
        "controls": sorted(controls, key=lambda row: row["checkId"]),
    }
