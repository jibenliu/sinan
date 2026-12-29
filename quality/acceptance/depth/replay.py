"""Isolated local browser comparison. No inference calls, approvals or project writes."""
from __future__ import annotations

import json
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter_ns

from node.verification.probes import run_probes
from services.coordinator.acceptance.boundary import freeze, read
from services.coordinator.acceptance.depth import (
    distill_experience, plan_with_experience, review_depth, review_questions,
)
from services.coordinator.acceptance.evaluation import evaluate
from services.coordinator.acceptance.preview import _goal, sample as make_sample
from services.coordinator.sops import sha256_digest
from services.coordinator.tests.acceptance_fixture import example, project
from ..probes import write_fixture

HOLDOUT = Path(__file__).with_name("holdout.json")
MODES = ("fixed", "explore", "experience")
CLOCK = datetime(2026, 1, 1, tzinfo=timezone.utc)
ENVIRONMENT = "isolated-chromium@1"


def _profile(name):
    config = project("wheel" if name == "wheel" else "paid-export")
    config["scope"]["allow"] = ["fixture.json"]
    if name == "paid-export":
        # In this project the menu is the ordinary first route. The independent
        # training archive used the equally authorized direct link.
        allowed = config["effectivePolicy"]["allowedActions"]
        allowed.insert(0, allowed.pop(allowed.index("browser.menu@1")))
    if name == "returns":
        # A distinct data source with three pages and a different filter. All
        # arms get the same oracle and controls, no new method or user script.
        config["projectFacts"] = [{"ref": "receipts@2", "fact": "退件台账按签收状态筛选，可逐页下载 CSV。"}]
        config["catalog"]["fixtures"] = {"receipts@2": {
            "pages": [["R7", "R8"], ["R9", "R10"], ["R11", "R12"]],
            "received": ["R7", "R10", "R11", "R12"], "filter": "received",
            "oracle": "receiptIds@2", "comparators": ["ids.multiset@1"],
            "checkIds": {"ids.multiset@1": "returns.received"},
        }}
        config["controls"] = {"returns.received": {
            "positive": [["R7"], ["R10"], ["R11", "R12"]],
            "negative": [["R7"], ["R10"], ["R11", "R11"]],
        }}
    return config


def _inputs(case, config):
    context = {
        "projectId": "P10" if case["project"] == "returns" else "P9", "nodeId": "N3", "harness": "codex",
        "goalVersion": "G1", "contextRef": "ctx:" + case["id"], "projectFacts": config["projectFacts"],
    }
    return {
        "context": context, "requirement": case["requirement"], "requirement_ref": "req:" + case["id"],
        "catalog": config["catalog"], "controls": config["controls"], "effective_policy": config["effectivePolicy"],
        "available_actions": config["nodes"]["N3"]["availableActions"],
    }


def _plan(mode, case, config):
    inputs = _inputs(case, config)
    if mode == "fixed":
        # Only the existing wheel sample has origin TEMPLATE. Do not invoke
        # inference or compose a route when the fixed registry has no method.
        if case["project"] != "wheel":
            return None, [{"code": "NO_FIXED_TEMPLATE"}], []
        template = example("wheel")
        criteria = template["contract"]["criteria"]
        for criterion in criteria:
            criterion["sourceRef"] = inputs["requirement_ref"] + "#p1"
        inputs.update(criteria=criteria, method_proposal=template["methodProposal"])
    preview = plan_with_experience(project=config, now=CLOCK, **inputs)
    audit = preview.get("experienceAudit", [])
    if not preview["canCreate"]:
        return None, preview["unresolved"], audit

    context = inputs["context"]
    contract = preview["contract"]
    contract["reviewQuestions"] = review_questions(case["requirement"], contract, config)
    preview["goal"] = _goal({"requirementRef": inputs["requirement_ref"]}, config, contract)
    sample = make_sample(preview, {**context, "requirement": case["requirement"]})
    return sample, [], audit


def _save(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _run(folder, sample, catalog, variant, attempt_id):
    before, after = folder / "W0", folder / "W1"
    write_fixture(before, "good")
    write_fixture(after, variant)
    bundle = run_probes(sample, catalog, before, after, attempt_id=attempt_id, output_dir=folder / "evidence")
    binding = {
        "baselineDigest": sha256_digest((before / "fixture.json").read_text("utf-8")),
        "candidateDigest": sha256_digest((after / "fixture.json").read_text("utf-8")),
        "contractDigest": freeze(sample, catalog).contract_digest,
        "attemptId": attempt_id, "verifierId": "local-probes", "blockers": [],
    }
    report = evaluate(sample=sample, catalog=catalog, attempt_id=attempt_id, bundle=bundle, blockers=[])
    report["depthReview"] = review_depth(sample=sample, catalog=catalog, report=report)
    _save(folder / "report.json", {"binding": binding, "sample": sample, "report": report})
    return {**binding, "bundle": bundle}, report


def _metrics(report):
    traces = report.get("methodTrace", [])
    return {
        "toolCalls": sum(t["cost"]["toolCalls"] for t in traces),
        "actionDurationMs": sum(t["cost"]["durationMs"] for t in traces),
        "modelCostMicros": sum(t["cost"]["modelCostMicros"] for t in traces),
        "evidenceBytes": sum(e["byteSize"] for e in report.get("evidence", [])),
        "browserVersions": sorted({t["browserVersion"] for t in traces}),
    }


def _train(folder):
    # No holdout input, variant or label is visible to the extraction step.
    start = perf_counter_ns()
    sample, catalog = example("paid-export"), project()["catalog"]
    archives, measurements = [], []
    for i in range(2):
        attempt, report = _run(folder / str(i), sample, catalog, "equal-count", f"training-{i}")
        archives.append(attempt)
        measurements.append(_metrics(report))
    entry = distill_experience(sample=sample, catalog=catalog, attempts=archives,
                               environment_ref=ENVIRONMENT, expires_at="2027-01-01T00:00:00+00:00")
    ref = sha256_digest(entry)
    # This is an isolated simulated maintainer manifest. Never register it in a service.
    config = {
        "enabled": True, "entries": [entry], "approvedDigests": [ref], "revokedDigests": [],
        "activeSources": entry["sourceDigests"], "environmentRef": ENVIRONMENT,
        "baselineDigest": archives[0]["baselineDigest"],
    }
    return config, {"entryDigest": ref, "attempts": measurements, "wallMs": _elapsed(start)}


def _elapsed(start):
    return round((perf_counter_ns() - start) / 1_000_000, 3)


def _score(oracle, report, gaps):
    actual = report.get("outcome", "NEEDS_INPUT" if any("question" in gap for gap in gaps) else "PLAN_ONLY")
    target = oracle["status"]
    tally = Counter((c["checkId"], c["reasonCode"] if c["status"] == "FAIL" else c["status"])
                    for c in report.get("checks", []))
    expected = Counter({(key, result): count for key, (result, count) in oracle["checks"].items()})
    required = report.get("summary", {}).get("required", {})
    covered = required.get("passed", 0) + required.get("failed", 0)
    correct = (actual == target and tally == expected and required.get("total", 0) == covered == oracle["parents"]
               and ("gap" not in oracle or oracle["gap"] in [gap["code"] for gap in gaps])
               and (actual != "PASS" or report["eligible"]))
    return {
        "actual": actual, "expected": target, "correct": correct,
        "falseAccept": actual == "PASS" and not correct, "falseReject": actual == "FAIL" and target == "PASS",
        "coverage": {"required": oracle["parents"], "covered": covered, "instances": sum(expected.values()),
                     "matched": sum((expected & tally).values())},
        "observed": [{"checkId": key, "observation": result, "count": count}
                     for (key, result), count in sorted(tally.items())],
    }


def _arm(folder, mode, case, config, digest):
    start = perf_counter_ns()
    # Never pass the frozen candidate fault or expected verdict into a planner.
    prompt = {k: case[k] for k in ("id", "project", "requirement")}
    sample, gaps, audit = _plan(mode, prompt, config)
    report = {}
    if sample:
        _, report = _run(folder, sample, config["catalog"], case["candidate"], case["id"] + "-" + folder.name)
    row = {
        "caseId": case["id"], "inputDigest": digest, "mode": mode, "wallMs": _elapsed(start),
        "method": sample["methodProposal"]["origin"] if sample else None,
        "actions": [step["actionRef"] for step in sample["methodProposal"]["steps"]] if sample else [],
        "clarifications": sum("question" in g for g in gaps), "manualConfigurationsAdded": 0,
        "requiresNewTemplate": any(g["code"] == "NO_FIXED_TEMPLATE" for g in gaps),
        "gaps": [g["code"] for g in gaps], "experienceAudit": audit,
        "blockers": report.get("blockers", []), **_metrics(report), **_score(case["oracle"], report, gaps),
    }
    return row


def compare_holdout(folder):
    """Score each arm on identical inputs. Never promote a pilot automatically."""
    folder.mkdir(parents=True, exist_ok=False)
    config, training = _train(folder / "training")
    corpus = read(HOLDOUT)
    fixtures = read(HOLDOUT.parent.parent / "probes" / "fixtures.json")
    rows, adopted = [], None
    for case in corpus:
        profile = _profile(case["project"])
        digest = sha256_digest({"case": case, "profile": profile, "baseline": fixtures["good"],
                                "candidate": fixtures[case["candidate"]]})
        for mode in MODES:
            active = deepcopy(profile)
            if mode == "experience":
                active["experience"] = deepcopy(config)
            row = _arm(folder / case["id"] / mode, mode, deepcopy(case), active, digest)
            rows.append(row)
            if not adopted and row["method"] == "EXPERIENCE":
                adopted = (case, digest)
    summary = {mode: {key: sum(r[key] for r in rows if r["mode"] == mode)
                      for key in ("correct", "falseAccept", "falseReject", "toolCalls", "clarifications",
                                  "manualConfigurationsAdded", "modelCostMicros")} for mode in MODES}
    recommendation = suspension_reason(summary)
    fallback = None
    if recommendation:
        config["revokedDigests"].append(training["entryDigest"])
        if adopted:
            case, digest = adopted
            active = {**_profile(case["project"]), "experience": config}
            fallback = _arm(folder / "withdrawn", "experience", case, active, digest)
            if fallback["experienceAudit"][0]["code"] != "REVOKED" or fallback["method"] == "EXPERIENCE":
                raise RuntimeError("withdrawn hint still in use")
    result = {
        "corpusDigest": sha256_digest(corpus), "training": training, "summary": summary, "rows": rows,
        "suspension": recommendation, "revokedDigests": config["revokedDigests"], "expandAutomation": False,
        "afterWithdrawal": fallback,
        "projectSetup": {"returns": {"fixtures": 1, "controlPairs": 1, "newTemplates": 0}},
    }
    _save(folder / "comparison.json", result)
    return result


def suspension_reason(summary):
    baseline, aided = summary["explore"], summary["experience"]
    if aided["falseAccept"]:
        return "FALSE_ACCEPT"
    if aided["correct"] <= baseline["correct"]:
        return "NO_VERIFIED_GAIN"
    return None
