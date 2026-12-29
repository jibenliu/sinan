"""Independent acceptance probes for the registered isolated pilot."""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path

from services.coordinator.acceptance.boundary import BoundaryError, freeze, instances, loads
from services.coordinator.acceptance.planning import compile_method
from services.coordinator.sops import canonical_json, sha256_digest

from .driver import ACTION_REFS, CONFIGS, config_for, execute
from .observe import compare_versions, observe, unavailable

# Require the specific fault to fail the target comparator, never a different
# assertion or an environmental error. The variants are isolated pilot data.
CONTROLS = {
    "stationary@1": ("stationary", "NO_MOTION"),
    "wrongLabel@1": ("wrong-label", "PRIZE_MISMATCH"),
    "duplicateRow@1": ("duplicate", "ORDER_MISMATCH"),
    "equalCountMissingId@1": ("equal-count", "COUNT_MISMATCH"),
}


def _path(steps, output):
    path = []
    while output != "subject":
        step = steps[output]
        ref = step["actionRef"]
        if ref not in ACTION_REFS:
            raise BoundaryError("UNAVAILABLE_ACTION", ref)
        required = {"browser.pages@1": "nextButton", "browser.download@1": "completionEvent"}.get(ref)
        if required and required not in step["fallbacks"]:
            raise BoundaryError("UNAVAILABLE_BRANCH", ref)
        path.append(step)
        output = step["inputRef"]
    return list(reversed(path))


def _qualify(cases, output_dir, browser):
    jobs, expected = [], []
    for item in cases:
        ref = item["check"]["selfCheckRef"]
        if ref == "interactionMismatch@1":
            variant = item["fixture"]["negativeControl"]["variant"]
            reason = "INTERACTION_MISMATCH"
        else:
            variant, reason = CONTROLS[ref]
        if variant == "duplicate" and item["fixture"].get("filter"):
            variant = "regression"
        expected.append(reason)
        for variant_name in ("good", variant):
            jobs.append({**item["job"], "config": CONFIGS.get(variant_name)})
    if any(job["config"] is None for job in jobs):
        results = iter([{"reason": "FIXTURE_UNAVAILABLE"}] * len(jobs))
    else:
        results = iter(execute(jobs, output_dir, browser))
    details = {}
    for item, reason in zip(cases, expected, strict=True):
        check = item["check"]
        positive, negative = (observe(check, item["fixture"], next(results)) for _ in range(2))
        detected = negative["status"] == "FAIL" and negative["reasonCode"] == reason
        if detected and check["selfCheckRef"] == "interactionMismatch@1" and positive["status"] == "PASS":
            fault = item["fixture"]["negativeControl"]
            target = positive["value"].copy()
            target[fault["index"]] = fault["event"]
            detected = canonical_json(negative["value"]) == canonical_json(target)
        code = "DETECTED" if detected else "UNDETECTED"
        if positive["status"] == "FAIL":
            code = "INVALID"
        if "UNKNOWN" in (positive["status"], negative["status"]):
            code = "UNAVAILABLE"
        details[check["id"]] = {
            "control": {"checkId": check["id"], "ref": check["selfCheckRef"],
                        "positive": positive["status"], "negative": code},
            "positive": positive, "negative": negative,
            "qualified": positive["status"] == "PASS" and detected,
        }
    return details


def _evidence(output_dir, attempt_id, index, kind, data):
    if kind == "screenshot":
        raw = base64.b64decode(data, validate=True)
        preview = "PNG"
    else:
        preview = canonical_json(data)
        raw = preview.encode()
    with (output_dir / str(index)).open("xb") as file:
        file.write(raw)
    return {
        "evidenceId": f"{attempt_id}:{index}", "kind": kind,
        "digest": "sha256:" + hashlib.sha256(raw).hexdigest(), "byteSize": len(raw),
        "availability": "AVAILABLE", "redaction": "NONE", "preview": preview[:256],
    }


def run_probes(sample: dict, catalog: dict, baseline: Path | None, candidate: Path | None,
               *, attempt_id: str, output_dir: Path, browser: bool = True) -> dict:
    """Execute both snapshots independently. Caller supplies a fresh evidence directory.

    The verifier rechecks the confirmed plan before any browser work. Only the
    reviewed pilot app is available. A workspace without an allowlisted inert
    fixture cannot be promoted to a browser-capable project.
    """
    frozen = freeze(sample, catalog)
    method = compile_method(frozen, sample["methodProposal"])
    sample, catalog = loads(frozen.confirmed), loads(frozen.catalog)
    steps = {step["id"]: step for step in method["steps"]}
    entries = {(i["checkId"], i["instanceId"]): i for i in instances(sample["contract"], catalog)}
    for binding in method["instances"]:
        item = entries[binding["checkId"], binding["instanceId"]]
        fixture = catalog["fixtures"][binding["fixture"]]
        item["fixture"] = fixture
        item["job"] = {"fixture": fixture, "steps": _path(steps, binding["outputRef"]),
                       "trial": int(binding["instanceId"].split("-")[1])}
    snapshots = {"W0": baseline, "W1": candidate}
    if any(root and output_dir.resolve().is_relative_to(root.resolve()) for root in snapshots.values()):
        raise ValueError("evidence must be outside the input snapshots")
    output_dir.mkdir(parents=True, exist_ok=True)
    first_trials = [item for item in entries.values() if item["instanceId"] == "trial-1"]
    details = _qualify(first_trials, output_dir, browser)
    configs = {rev: config_for(root) for rev, root in snapshots.items()}
    jobs, keys = [], []
    for key, item in entries.items():
        if details[item["checkId"]]["qualified"]:
            for rev, config in configs.items():
                if config is not None:
                    jobs.append({**item["job"], "config": config})
                    keys.append((key, rev))
    results = dict(zip(keys, execute(jobs, output_dir, browser), strict=True))
    checks, evidence, traces = [], [], []
    for key, item in entries.items():
        check = item["check"]
        control = details[item["checkId"]]
        ids, observations = [], {}
        identity = {"checkId": key[0], "instanceId": key[1]}
        for rev in snapshots:
            if not control["qualified"]:
                reason = control["positive"]["reasonCode"]
                observations[rev] = unavailable(
                    reason if control["positive"]["status"] == "UNKNOWN" else "SELF_CHECK_FAILED"
                )
                continue
            if configs[rev] is None:
                observations[rev] = unavailable("FIXTURE_UNAVAILABLE")
                continue
            result = results[key, rev]
            observations[rev] = observe(check, item["fixture"], result)
            for step in result["trace"]:
                stage_ids = []
                for kind, data in step["evidence"].items():
                    record = _evidence(output_dir, attempt_id, len(evidence) + 1, kind, data)
                    evidence.append(record)
                    stage_ids.append(record["evidenceId"])
                ids.extend(stage_ids)
                traces.append({
                    **identity, "workspaceRev": rev, "stepId": step["id"],
                    "actionRef": steps[step["id"]]["actionRef"], "evidenceIds": stage_ids,
                    "cost": {"toolCalls": 1, "durationMs": step["durationMs"], "modelCostMicros": 0},
                    **({"branch": step["branch"]} if "branch" in step else {}),
                    "browserVersion": result["browserVersion"],
                })
        checks.append({
            **identity, "criterionId": item["criterionId"], "probeRef": check["probeRef"],
            "comparatorRef": check["comparatorRef"], "inputsDigest": sha256_digest(check["inputs"]),
            **compare_versions(item["objective"], item["fixture"], observations["W0"], observations["W1"]),
            "evidenceIds": ids,
        })
    controls = [details[k]["control"] for k in sorted(details)]
    categories = ("DETECTED", "UNDETECTED", "INVALID", "EQUIVALENT", "UNAVAILABLE")
    counts = {key: sum(row["negative"] == key for row in controls) for key in categories}
    return {"checks": checks, "evidence": evidence, "methodTrace": traces,
            "controls": controls, "controlDetails": details, "controlSummary": counts}
