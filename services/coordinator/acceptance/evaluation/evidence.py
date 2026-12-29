"""Reconcile one W0 or W1 observation against its own action and evidence chain."""

from __future__ import annotations

import re
from collections import defaultdict

from ...sops import canonical_json, sha256_digest
from ..boundary import loads
from ..planning import COST_FIELDS
from .admission import EvaluationError
from .comparison import APP_FAILURES


def _json(entry):
    # A preview can be redacted, omitted or truncated. Never parse an unbound prefix.
    text = entry.get("preview")
    if (text and entry.get("redaction") == "NONE"
            and len(text.encode()) == entry.get("byteSize")):
        try:
            return loads(text)
        except (ValueError, RecursionError):
            pass
    return None


def _matches(entries, values):
    # Bind structured values even when the verifier has omitted the preview.
    if len(entries) != len(values):
        return False
    for entry, value in zip(entries, values):
        text = canonical_json(value)
        if entry.get("digest") != sha256_digest(text) or entry.get("byteSize") != len(text.encode()):
            return False
    return True


def _test_report(entries, status):
    report = _json(entries[0]) if len(entries) == 1 else None
    if not isinstance(report, dict) or not isinstance(report.get("warnings"), list):
        return "INVALID_REPORT"
    case = "test_visible_pages"
    if (report.get("skipped") != [] or not isinstance(report.get("cases"), list)
            or len(report["cases"]) != 1 or not isinstance(report["cases"][0], dict)
            or report["cases"][0].get("id") != case or report["cases"][0].get("status") == "SKIP"):
        return "REQUIRED_TEST_MISSING"
    failed = status == "FAIL"
    if (type(report.get("exitCode")) is not int or report["exitCode"] != int(failed)
            or report.get("failures") != ([case] if failed else [])
            or report.get("status") != status or report["cases"][0].get("status") != status):
        return "RESULT_CONFLICT"
    return None


def _binding(comparator, fixture, result, collected):
    """Cross-check the material used to obtain each structured comparison."""
    value = result["value"]
    wanted = {}
    if comparator == "wheel.sector.equals@1":
        wanted["geometry"] = [{k: result[k] for k in ("sectors", "pointerDeg", "rotationDeg")}]
        wanted["resultText"] = [value["display"]]
    elif comparator == "animation.motion@1":
        wanted["angleSeries"] = [value]
        wanted["click"] = [{"target": "spin"}]
    elif comparator == "interaction.trace@1":
        wanted["interactionTrail"] = [value]
    elif comparator == "ids.ordered@1":
        issue = _test_report(collected["testReport"], result["status"])
        if issue:
            return issue
        wanted["visibleIds"] = [value]
        wanted["filterState"] = [result["filterState"]]
        wanted["browserTrace"] = [list(range(1, len(value) + 1))]
    elif comparator == "ids.multiset@1":
        wanted["pageTrail"] = [list(range(1, len(value) + 1))]
        wanted["rows"] = value
        wanted["parserReport"] = [{"column": "id", "records": len(page)} for page in value]
        wanted["filterState"] = ["true"]
        wanted["interaction"] = [{"target": "filter", "before": "false"}]
        for artifact in collected["artifactDigest"]:
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", str(_json(artifact))):
                return "INVALID_DOWNLOAD"
        for page, entry in enumerate(collected["downloadEvent"], 1):
            event = _json(entry)
            if (not isinstance(event, dict) or type(event.get("page")) is not int
                    or event["page"] != page or type(event.get("clicks")) is not int
                    or event["clicks"] != 1 or type(event.get("bytes")) is not int or event["bytes"] <= 0):
                return "INVALID_DOWNLOAD"
    if "viewport" in fixture:
        nav = collected["navigation"]
        geometry = _json(nav[0]) if len(nav) == 1 else None
        if not isinstance(geometry, dict) or [geometry.get(k) for k in ("width", "height")] != fixture["viewport"]:
            return "INPUT_MISMATCH"
    if any(not _matches(collected[kind], values) for kind, values in wanted.items()):
        return "RESULT_CONFLICT"
    return None


def _chain(item, rows, app_failure):
    expected = [step["id"] for step in item.steps]
    actual = [r["stepId"] for r in rows]
    if app_failure:
        # An observed application error can interrupt the remaining action path.
        expected = expected[:len(actual)]
    return bool(rows) and actual == expected


def audit(item, rev, actions, index, result):
    rows = item.trace[rev]
    check = item.spec["check"]
    issues = []
    app_failure = result["reasonCode"] in APP_FAILURES
    if not _chain(item, rows, app_failure):
        issues.append("MISSING_STEP")
    steps = {s["id"]: s for s in item.steps}
    collected = defaultdict(list)
    required = set(check["requiredEvidence"])
    linked = set(item.record.get("evidenceIds", []))
    for row in rows:
        step = steps[row["stepId"]]
        cost = row.get("cost", {})
        if not set(COST_FIELDS) <= cost.keys() or cost.get("toolCalls") != 1:
            issues.append("MISSING_COST")
        elif cost["durationMs"] > step["timeoutMs"]:
            issues.append("STEP_TIMEOUT")
        if step["fallbacks"] and step["actionRef"] != "browser.open@1" and "branch" not in row:
            issues.append("MISSING_BRANCH")
        kinds = set()
        for ref in row.get("evidenceIds", []):
            entry = index.get(ref)
            if not entry or ref not in linked:
                issues.append("MISSING_EVIDENCE")
                continue
            kind = entry["kind"]
            if kind in kinds:
                raise EvaluationError("DUPLICATE_EVIDENCE", "methodTrace.evidenceIds")
            kinds.add(kind)
            if (not entry.get("digest") or not entry.get("byteSize")
                    or entry.get("availability") != "AVAILABLE"
                    or entry.get("redaction") not in ("NONE", "REDACTED")):
                issues.append("EVIDENCE_UNAVAILABLE")
            collected[kind].append(entry)
        emitted = set(actions[row["actionRef"]]["evidence"])
        if not (kinds & emitted) or (not app_failure and not (emitted & required) <= kinds):
            issues.append("MISSING_EVIDENCE")
    if not app_failure and not required <= collected.keys():
        issues.append("MISSING_EVIDENCE")
    if not issues and result["status"] != "UNKNOWN" and not app_failure:
        issue = _binding(check["comparatorRef"], item.fixture, result, collected)
        if issue:
            issues.append(issue)
    return issues
