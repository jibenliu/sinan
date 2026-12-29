"""Bind an authenticated verifier's submission to the already compiled method."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from ...sops import sha256_digest
from ..boundary import BoundaryError, instances
from ..planning import COST_FIELDS, _paths

_CHECK = {
    "criterionId", "checkId", "instanceId", "probeRef", "comparatorRef", "inputsDigest",
    "observation", "baselineObservation", "status", "reasonCode", "evidenceIds",
    "baselineStatus", "baselineEstablished", "regression", "alreadyPresent",
}
_OBSERVATION = {
    "status", "reasonCode", "value", "expectedPrize", "displayed", "localDeg", "sectors",
    "rotationDeg", "pointerDeg", "filterState", "counts", "missing", "extra",
}
_EVIDENCE = {"evidenceId", "kind", "digest", "byteSize", "availability", "redaction", "preview"}
_TRACE = {
    "checkId", "instanceId", "workspaceRev", "stepId", "actionRef", "branch",
    "browserVersion", "cost", "evidenceIds",
}
_CONTROL = {"checkId", "ref", "positive", "negative"}
CONTROL_CATEGORIES = ("DETECTED", "UNDETECTED", "INVALID", "EQUIVALENT", "UNAVAILABLE")


class EvaluationError(ValueError):
    """Reject the entire submission before any attempt can be settled."""

    def __init__(self, code: str, location: str):
        self.code = code
        self.location = location
        super().__init__(f"{code}: {location}")


@dataclass
class Instance:
    spec: dict
    fixture: dict
    steps: list
    record: dict | None = None
    trace: dict = field(default_factory=lambda: {"W0": [], "W1": []})


def _closed(obj, fields, location):
    if not isinstance(obj, dict):
        raise EvaluationError("INVALID_FIELD", location)
    extra = obj.keys() - fields
    if extra & {"source", "origin", "verifier", "verifierId", "expectedSourceRef"}:
        raise EvaluationError("UNTRUSTED_SOURCE", location)
    if extra:
        raise EvaluationError("UNEXPECTED_FIELD", location)


def _array(obj, name, location):
    rows = obj.get(name, [])
    if not isinstance(rows, list):
        raise EvaluationError("INVALID_FIELD", f"{location}.{name}")
    return rows


def _observation(obs, location):
    if obs is None:
        return
    _closed(obs, _OBSERVATION, location)
    if isinstance(obs.get("value"), dict):
        _closed(obs["value"], {"rotation", "display"}, location)
    _verdict(obs, location)


def _verdict(obj, location):
    if "status" in obj and obj["status"] not in ("PASS", "FAIL", "UNKNOWN"):
        raise EvaluationError("INVALID_FIELD", location)
    code = obj.get("reasonCode")
    if "reasonCode" in obj and (not isinstance(code, str) or not re.fullmatch(r"[A-Z0-9_]{1,80}", code)):
        raise EvaluationError("INVALID_FIELD", location)


def _controls(bundle, refs):
    controls = {}
    for index, row in enumerate(_array(bundle, "controls", "bundle")):
        location = f"controls[{index}]"
        _closed(row, _CONTROL, location)
        key = row.get("checkId")
        if not isinstance(key, str) or key not in refs or row.get("ref") != refs[key]:
            raise EvaluationError("UNKNOWN_CONTROL", location)
        if key in controls:
            raise EvaluationError("DUPLICATE_CONTROL", location)
        controls[key] = row
    details = bundle.get("controlDetails", {})
    if not isinstance(details, dict) or details.keys() - refs.keys():
        raise EvaluationError("UNKNOWN_CONTROL", "controlDetails")
    for key, data in details.items():
        _closed(data, {"control", "positive", "negative", "qualified"}, "controlDetails")
        control = data.get("control", {})
        _closed(control, _CONTROL, "controlDetails.control")
        if control and (control.get("checkId") != key or control.get("ref") != refs[key]):
            raise EvaluationError("UNKNOWN_CONTROL", "controlDetails.control")
        for kind in ("positive", "negative"):
            _observation(data.get(kind), f"controlDetails.{kind}")
    return controls


def _evidence_id(value, attempt_id, location):
    if not isinstance(value, str) or not re.fullmatch(re.escape(attempt_id) + r":[1-9][0-9]*", value):
        raise EvaluationError("INVALID_EVIDENCE_ID", location)


def _evidence(bundle, attempt_id):
    evidence = {}
    for index, item in enumerate(_array(bundle, "evidence", "bundle")):
        location = f"evidence[{index}]"
        _closed(item, _EVIDENCE, location)
        key = item.get("evidenceId")
        _evidence_id(key, attempt_id, location)
        if key in evidence:
            raise EvaluationError("DUPLICATE_EVIDENCE", location)
        if not isinstance(item.get("kind"), str):
            raise EvaluationError("INVALID_FIELD", location)
        digest, size, preview = (item.get(k) for k in ("digest", "byteSize", "preview"))
        if digest is not None and (not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
            raise EvaluationError("INVALID_DIGEST", location)
        if size is not None and (type(size) is not int or size < 0):
            raise EvaluationError("INVALID_SIZE", location)
        if preview is not None:
            if not isinstance(preview, str) or len(preview) > 256:
                raise EvaluationError("INVALID_PREVIEW", location)
            if item.get("redaction") == "NONE" and item["kind"] != "screenshot" and size and digest:
                if len(preview.encode()) > size or (
                    len(preview.encode()) == size and sha256_digest(preview) != digest
                ):
                    raise EvaluationError("EVIDENCE_DIGEST_MISMATCH", location)
        evidence[key] = item
    return evidence


def _trace(item, row, location):
    rev = row.get("workspaceRev")
    if rev not in ("W0", "W1"):
        raise EvaluationError("INVALID_WORKSPACE", location)
    step = next((s for s in item.steps if s["id"] == row.get("stepId")), None)
    if not step or row.get("actionRef") != step["actionRef"]:
        raise EvaluationError("ACTION_NOT_ALLOWED", location)
    if "browserVersion" in row and not isinstance(row["browserVersion"], str):
        raise EvaluationError("INVALID_FIELD", location)
    if "branch" in row and row["branch"] not in step["fallbacks"]:
        raise EvaluationError("BRANCH_NOT_ALLOWED", location)
    cost = row.get("cost", {})
    _closed(cost, set(COST_FIELDS), location)
    if any(type(v) is not int or v < 0 for v in cost.values()):
        raise EvaluationError("INVALID_COST", location)
    if cost.get("modelCostMicros", 0) or cost.get("toolCalls", 1) > step["maxCalls"]:
        raise EvaluationError("BUDGET_EXCEEDED", location)
    item.trace[rev].append(row)


def _instances(sample, catalog):
    # The service already compiled the frozen proposal. Reuse A1's exact
    # instance expansion and typed paths, including differently routed trials.
    proposal = sample["methodProposal"]
    try:
        paths = _paths(proposal["steps"], catalog["actions"], sample["effectivePolicy"]["allowedActions"])
        specs = instances(sample["contract"], catalog)
    except BoundaryError as exc:
        raise EvaluationError(exc.code, exc.location) from exc
    outputs = {(b["checkId"], b["instanceId"]): b["outputRef"] for b in proposal["bindings"]}
    if len(outputs) != len(proposal["bindings"]) or len(outputs) != len(specs):
        raise EvaluationError("INVALID_BINDINGS", "methodProposal.bindings")
    items = {}
    for spec in specs:
        key = spec["checkId"], spec["instanceId"]
        fixture = catalog["fixtures"][spec["check"]["inputs"]["fixture"]]
        path = paths.get(outputs.get(key))
        if not path:
            raise EvaluationError("INVALID_BINDINGS", "methodProposal.bindings")
        steps = []
        for step in path:
            action = catalog["actions"][step["actionRef"]]
            calls = len(fixture["pages"]) if action["perPage"] else 1
            steps.extend([step] * calls)
        items[key] = Instance(spec, fixture, steps)
    return items


def admit(sample, catalog, attempt_id, bundle):
    _closed(bundle, {"checks", "evidence", "methodTrace", "controls", "controlDetails", "controlSummary"}, "bundle")
    _closed(bundle.get("controlSummary", {}), set(CONTROL_CATEGORIES), "controlSummary")
    items = _instances(sample, catalog)
    controls = _controls(bundle, {k: i.spec["check"]["selfCheckRef"] for (k, _), i in items.items()})
    evidence = _evidence(bundle, attempt_id)
    owners = {}
    for name, fields in (("checks", _CHECK), ("methodTrace", _TRACE)):
        seen = set()
        for index, row in enumerate(_array(bundle, name, "bundle")):
            location = f"{name}[{index}]"
            _closed(row, fields, location)
            key = row.get("checkId"), row.get("instanceId")
            if not all(isinstance(k, str) for k in key) or key not in items:
                raise EvaluationError("UNREGISTERED_INSTANCE", location)
            item = items[key]
            if name == "checks":
                if item.record is not None:
                    raise EvaluationError("DUPLICATE_CHECK", location)
                if row.get("criterionId") != item.spec["criterionId"] or any(
                    row.get(k) != item.spec["check"][k] for k in ("probeRef", "comparatorRef")
                ):
                    raise EvaluationError("CHECK_BINDING_MISMATCH", location)
                _verdict(row, location)
                for field_name in ("observation", "baselineObservation"):
                    _observation(row.get(field_name), f"{location}.{field_name}")
                item.record = row
            else:
                _trace(item, row, location)
            for ref in _array(row, "evidenceIds", location):
                _evidence_id(ref, attempt_id, location)
                if ref in seen or owners.setdefault(ref, key) != key:
                    raise EvaluationError("EVIDENCE_REUSED", location)
                seen.add(ref)
    for item in items.values():
        limits = Counter(step["id"] for step in item.steps)
        for rows in item.trace.values():
            if Counter(r["stepId"] for r in rows) - limits:
                raise EvaluationError("DUPLICATE_STEP", item.spec["checkId"])
    return items, controls, evidence
