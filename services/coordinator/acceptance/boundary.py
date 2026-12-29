"""Freeze the confirmed goal separately from the replaceable observation method."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

from services.coordinator.sops import canonical_json, sha256_digest

ROOT = Path(__file__).resolve().parents[3] / "contracts"
SPEC = ROOT / "acceptance/v1"


class BoundaryError(ValueError):
    def __init__(self, code: str, location: str):
        self.code = code
        self.location = location
        super().__init__(f"{code}: {location}")


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise BoundaryError("DUPLICATE_KEY", key)
        result[key] = value
    return result


def _number(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise BoundaryError("INVALID_NUMBER", raw)
    return value


def loads(raw):
    return json.loads(raw, object_pairs_hook=_unique, parse_constant=_number, parse_float=_number)


def read(path):
    return loads(path.read_text(encoding="utf-8"))


def validate(sample):
    from .schema import validate_document
    validate_document(sample)


@dataclass(frozen=True)
class Frozen:
    # Store bytes as canonical text so later edits to caller-owned dicts cannot
    # change the grant, the expected results, or the catalog used by a plan.
    confirmed: str
    catalog: str
    contract_digest: str
    preview_digest: str


def instances(contract, catalog):
    criteria, checks, expanded = set(), set(), []
    for criterion in contract["criteria"]:
        parent = criterion["id"]
        if parent in criteria:
            raise BoundaryError("DUPLICATE_CRITERION", parent)
        criteria.add(parent)
        for check in criterion["checks"]:
            key = check["id"]
            if key in checks:
                raise BoundaryError("DUPLICATE_CHECK", key)
            checks.add(key)
            fixture = catalog["fixtures"].get(check["inputs"]["fixture"])
            rule = catalog["comparators"].get(check["comparatorRef"])
            if not fixture or not rule:
                raise BoundaryError("UNKNOWN_REFERENCE", key)
            if check["comparatorRef"] not in fixture["comparators"]:
                raise BoundaryError("FIXTURE_MISMATCH", key)
            if set(check["expected"]) != set(rule["expectedFields"]):
                raise BoundaryError("EXPECTED_TYPE", key)
            if check["expectedSourceRef"] != fixture["oracle"]:
                raise BoundaryError("ORACLE_MISMATCH", key)
            if check["probeRef"] != rule["probeRef"] or check["selfCheckRef"] != rule["selfCheckRef"]:
                raise BoundaryError("CAPABILITY_MISMATCH", key)
            if not set(rule["evidence"]).issubset(check["requiredEvidence"]):
                raise BoundaryError("EVIDENCE_WEAKENED", key)
            if criterion["objective"] == "BUGFIX" and not fixture.get("baselineFailure"):
                raise BoundaryError("BASELINE_REQUIRED", key)
            for number in range(1, check["inputs"]["trials"] + 1):
                expanded.append({
                    "criterionId": parent, "checkId": key, "instanceId": f"trial-{number}",
                    "objective": criterion["objective"], "check": check,
                })
                if len(expanded) > 128:
                    raise BoundaryError("TOO_MANY_INSTANCES", key)
    return expanded


def freeze(sample, catalog):
    """Caller supplies a confirmed sample and a trusted catalog, never a client grant."""
    validate(sample)
    context, contract = sample["context"], sample["contract"]
    goal, policy = sample["goal"], sample["effectivePolicy"]
    ref = contract["requirementRef"]
    if goal["instructionRef"] != ref or ref not in {x["ref"] for x in goal["sourceRefs"]}:
        raise BoundaryError("SOURCE_MISMATCH", ref)
    for item in contract["criteria"]:
        if item["source"] == "USER_REQUIREMENT" and item["sourceRef"].split("#")[0] != ref:
            raise BoundaryError("SOURCE_MISMATCH", item["id"])
    if contract["catalogVersion"] != catalog["version"]:
        raise BoundaryError("STALE_CATALOG", contract["catalogVersion"])
    expanded = instances(contract, catalog)
    if goal["acceptanceRefs"] != [item["id"] for item in contract["criteria"]]:
        raise BoundaryError("PARENT_MISMATCH", "goal.acceptanceRefs")
    # Bind referenced definitions as well as versions. An unrelated catalog
    # entry or a new catalog release alone does not change the outcome sought.
    definitions = {}
    for item in expanded:
        check = item["check"]
        for kind, key in (("fixtures", check["inputs"]["fixture"]),
                          ("comparators", check["comparatorRef"])):
            definitions.setdefault(kind, {})[key] = catalog[kind][key]
    for key in policy["allowedActions"]:
        if key not in catalog["actions"]:
            raise BoundaryError("UNKNOWN_ACTION", key)
        definitions.setdefault("actions", {})[key] = catalog["actions"][key]
    fixed = {
        "projectId": context["projectId"], "goalVersion": context["goalVersion"],
        "requirementDigest": sha256_digest(sample["requirement"]),
        "scope": {"allow": goal["allow"], "deny": goal["deny"]},
        "contract": {k: v for k, v in contract.items() if k != "catalogVersion"},
        "instances": [[i["checkId"], i["instanceId"]] for i in expanded],
        "definitions": definitions, "effectivePolicy": policy,
    }
    contract_digest = sha256_digest(fixed)
    preview_digest = sha256_digest({
        "context": context, "goal": goal, "contractDigest": contract_digest,
        "catalogVersion": catalog["version"],
    })
    confirmed = {k: v for k, v in sample.items() if k != "methodProposal"}
    return Frozen(canonical_json(confirmed), canonical_json(catalog), contract_digest, preview_digest)


def check_revision(frozen, proposed, catalog):
    """Reconfirm permissions before a changed goal, and context before creation."""
    original = loads(frozen.confirmed)
    validate(proposed)
    if any(proposed["goal"][k] != original["goal"][k] for k in ("allow", "deny")):
        raise BoundaryError("NEW_AUTHORIZATION_REQUIRED", "goal")
    if proposed["effectivePolicy"] != original["effectivePolicy"]:
        raise BoundaryError("NEW_AUTHORIZATION_REQUIRED", "effectivePolicy")
    current = freeze(proposed, catalog)
    if current.contract_digest != frozen.contract_digest:
        raise BoundaryError("GOAL_REVISION_REQUIRED", "contract")
    if current.preview_digest != frozen.preview_digest:
        raise BoundaryError("PREVIEW_STALE", "context")
    return current
