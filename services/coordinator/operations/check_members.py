"""Freeze concrete checks on each legacy goal, before dispatch to the worker."""
from __future__ import annotations

import json
from typing import Any

from node.core.domain.code_starter import code_goal_allowed, code_roots
from node.core.domain.requirement_plan import RECEIPT, build_plan

from ..queries.nodes import _acceptance_catalog
from ..service.types import Conflict, ValidationError
from ..service.values import _canonical_json
from ..workspace_policy import effective_delivery_type


def validate_registered_checks(
    capabilities: list[Any], goal: dict[str, Any], delivery_type: str | None,
) -> None:
    # Older workers did not publish a catalog. Never synthesize a different
    # reference when the worker did publish one and the selection went stale.
    catalog = _acceptance_catalog(capabilities)
    if not catalog:
        return
    selected = goal["acceptanceRefs"]
    by_id = {item["acceptanceId"]: item for item in catalog}
    if any(not isinstance(ref, str) or ref not in by_id for ref in selected):
        raise Conflict("NODE_CHECKS_CHANGED", "selected checks are no longer available")
    roots = code_roots(catalog)
    if roots and not code_goal_allowed(goal, roots[0]):
        raise Conflict("CODE_SCOPE_MISMATCH", "Choose one path in the reviewed source directory and keep the project checks.")
    if effective_delivery_type(delivery_type, goal) != "analysis":
        return
    allowed = [clause.get("objectRef", "") for clause in goal["allow"] if isinstance(clause, dict)]
    if len(allowed) != 1 or not isinstance(allowed[0], str) or not allowed[0].startswith("path:"):
        raise ValidationError("analysis requires a single output path")
    path = allowed[0][5:]
    missing = {"file_exists", "path_scope", "material_citations", "markdown_sections"}
    for ref in selected:
        for target in by_id[ref].get("targets", []):
            kind = target["kind"]
            if kind == "path_scope":
                if any(path == p or path.startswith(p.rstrip("/") + "/") for p in target["paths"]):
                    missing.discard(kind)
            elif path in target["paths"]:
                missing.discard(kind)
    if missing:
        raise Conflict("ANALYSIS_CHECKS_INCOMPLETE", "missing output checks: " + ", ".join(sorted(missing)))


def freeze_checks(conn, task_id, version, capabilities, goal, *, parent=None):
    refs = goal["acceptanceRefs"]
    if any(not isinstance(ref, str) or not ref.strip() for ref in refs) or len(set(refs)) != len(refs):
        raise ValidationError("acceptanceRefs must be distinct identifiers")
    groups = {}
    seen = set()
    catalog = _acceptance_catalog(capabilities)
    code = code_roots(catalog)
    previous = {}
    previous_plan = None
    if parent is not None:
        row = conn.execute("SELECT required_checks_json, requirement_plan_json FROM goal_versions WHERE task_id=? AND version=?",
                           (task_id, parent)).fetchone()
        if row and row["required_checks_json"]:
            previous = json.loads(row["required_checks_json"])
            previous_plan = json.loads(row["requirement_plan_json"] or "null")
    if "CODEUNIT" in previous and (not code or refs != ["CODEUNIT"]):
        raise Conflict("NODE_CHECKS_CHANGED", "the reviewed code checks must be retained")
    checks = next((cap.get("checks") for cap in capabilities if isinstance(cap, dict)
                   and cap.get("type") == "acceptanceCatalog"), None)
    checks = checks[:32] if isinstance(checks, list) else []
    receipts = [item["ref"] for item in goal.get("sourceRefs", []) if isinstance(item, dict)
                and isinstance(item.get("ref"), str) and item["ref"].startswith(RECEIPT)]
    descriptor = catalog[0].get("requirementChecks") if code and refs == ["CODEUNIT"] else None
    advertised = any(isinstance(c, dict) and c.get("acceptanceId") == "CODEUNIT"
                     and "requirementChecks" in c for c in checks)
    if descriptor:
        modules = descriptor.get("modules")
        if modules and (modules[0]["source"], modules[0]["tests"]) != code:
            raise Conflict("NODE_CHECKS_CHANGED", "the primary module and registered checks disagree")
        try:
            plan, _ = build_plan(goal["instructionRef"], descriptor)
        except ValueError as exc:
            raise ValidationError("check each example and use distinct JSON inputs") from exc
        if receipts and receipts != [RECEIPT + plan["digest"]]:
            raise Conflict("NODE_CHECKS_CHANGED", "review the updated requirements and module")
        if previous_plan and previous_plan.get("checks", {}).get("modules") and (
            previous_plan["checks"]["fingerprint"] != descriptor["fingerprint"]
            or previous_plan["checks"]["modules"] != descriptor.get("modules")
        ):
            raise Conflict("NODE_CHECKS_CHANGED", "the frozen joint checks changed")
        if previous_plan and previous_plan["exampleCount"] > plan["exampleCount"] and not receipts:
            raise Conflict("NODE_CHECKS_CHANGED", "review the change to the required examples")
        conn.execute("UPDATE goal_versions SET requirement_plan_json=? WHERE task_id=? AND version=?",
                     (_canonical_json(plan), task_id, version))
    elif receipts or previous_plan or (advertised and "CODEUNIT" in refs):
        raise Conflict("NODE_CHECKS_CHANGED", "the reviewed requirement checks are unavailable")
    for ref in refs:
        rows = [row for row in checks if isinstance(row, dict) and row.get("acceptanceId") == ref]
        if not rows:
            if ref in previous:
                raise Conflict("NODE_CHECKS_CHANGED", "a required group is unavailable")
            continue
        row = rows[0]
        # Old generated packs have a known, fixed membership. Hand-authored
        # groups on older workers continue to require the original reference.
        fixed = None
        if code and ref == "CODEUNIT":
            fixed = ["CODEUNIT", "CODEUNIT-TESTS"]
            if row.get("assertionCount") == 3:
                fixed.append("CODEUNIT-PROTECTED")
        if (ref == "ANALYSISDOC" and row.get("assertionCount") == 4 and len(catalog) == 1
                and {t["kind"] for t in catalog[0].get("targets", [])} == {
                    "file_exists", "path_scope", "material_citations", "markdown_sections"
                }):
            fixed = ["ANALYSISDOC", "ANALYSISDOC-SCOPE", "ANALYSISDOC-CITATIONS", "ANALYSISDOC-SECTIONS"]
        members = row.get("assertionIds", fixed)
        if members is None and "assertionIds" not in row and ref not in previous:
            continue
        if (len(rows) != 1 or not isinstance(members, list) or not members
                or type(row.get("assertionCount")) is not int or len(members) != row["assertionCount"]
                or any(not isinstance(item, str) or not item or item != item.strip() for item in members)
                or len(set(members)) != len(members) or seen.intersection(members)
                or (fixed and set(fixed) != set(members))
                or not set(previous.get(ref, [])).issubset(members)):
            raise Conflict("NODE_CHECKS_CHANGED", "check membership is invalid or was reduced")
        seen.update(members)
        groups[ref] = members
    if groups:
        conn.execute("UPDATE goal_versions SET required_checks_json=? WHERE task_id=? AND version=?",
                     (_canonical_json(groups), task_id, version))
