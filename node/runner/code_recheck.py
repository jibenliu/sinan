"""Recheck one unchanged personal candidate, without replaying a Harness turn."""
from __future__ import annotations

import hashlib
import json

from node.acceptance_mapping import parent_id
from node.core.domain.code_starter import code_roots
from node.runner.acceptance import acceptance_catalog_for_specs, suite_identity
from node.runner.common import logger


def _fingerprint(runner, task):
    policy = task.get("approvalPolicy") or {}
    if (task.get("acceptanceMode") or task.get("contractDigest")
            or policy.get("makerChecker") is not False or policy.get("requiredApprovals") != 1
            or not task.get("projectId") or task["projectId"] != runner.project_id
            or task.get("currentRunNodeId") != runner.node_id
            or (task.get("goal") or {}).get("acceptanceRefs") != ["CODEUNIT"]
            or not any(a.get("runId") == task["currentRunId"] and a.get("kind") == "CORRECTION"
                       and a.get("state") == "DECIDED" and a.get("choice") == "CORRECT"
                       for a in task.get("approvals", []))):
        return None
    specs = runner.assertion_specs
    specs = [
        spec for spec in specs
        if (
            parent_id(spec)
            or str(getattr(spec, "assertion_id", "") or "").split("-", 1)[0].strip().upper()
        ) == "CODEUNIT"
    ]
    if len(specs) != 3 or not code_roots(acceptance_catalog_for_specs(specs)):
        return None
    verifier = runner.runtime.verifier
    test_runner = verifier.test_runner
    name = next(s.parameters.get("suite") for s in specs if s.kind == "tests_preserve")
    suite = test_runner.suites.get(name) if test_runner else None
    if not suite or not suite.pinned_test_source_digest:
        return None
    data = (task["goalVersion"], task["goal"], task["creator"], runner.plan_ref,
            verifier.verifier_version, [s.to_dict() for s in specs], suite_identity(test_runner, suite))
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def offer(runner, task, result):
    bundle = result.get("bundle") or {}
    report = result["report"]
    if (bundle.get("acceptanceEligible") is not False or bundle.get("unresolvedEffects")
            or bundle.get("missingAssertionIds") or not report.get("hasUnknown")):
        return
    statuses = {row["assertionId"]: row["status"] for row in report["assertionResults"]}
    if statuses != {"CODEUNIT": "PASS", "CODEUNIT-PROTECTED": "PASS", "CODEUNIT-TESTS": "UNKNOWN"}:
        return
    digest = _fingerprint(runner, task)
    lease = runner.store.get_current_lease()
    if (not digest or not lease or lease.get("activationRef") or lease["runId"] != task["currentRunId"]
            or lease["taskId"] != task["taskId"]):
        return
    workspace = runner.store.get_workspace(lease["runId"])
    runner.store.offer_code_recheck(task, bundle["bundleId"], {
        "lease": lease, "rules": digest, "workspace": workspace.workspace_id,
        "manifest": report["manifestDigest"], "baseline": workspace.baseline_digest,
    })


def resume(runner):
    row = runner.store.take_code_recheck()
    if not row:
        return []
    try:
        binding = json.loads(row["binding_json"])
        lease = binding["lease"]
        task = runner.coordinator.get_task(row["task_id"])
        workspace = runner.store.get_workspace(row["run_id"])
        if (task.get("phase") != "VERIFYING" or task.get("taskId") != row["task_id"]
                or task.get("currentRunId") != row["run_id"] or task.get("projectId") != row["project_id"]
                or runner.node_id != row["node_id"] or str(task["currentRunEpoch"]) != str(lease["epoch"])
                or not workspace or workspace.workspace_id != binding["workspace"]
                or workspace.baseline_digest != binding["baseline"] or not binding["rules"]
                or _fingerprint(runner, task) != binding["rules"]
                or runner.coordinator.latest_run_bundle(row["task_id"], row["run_id"]) != row["bundle_id"]):
            return ["code-recheck-stale"]
        snapshot = runner.runtime.workspace_manager.snapshot(workspace)
        if (snapshot.get("sealed") or snapshot.get("quarantined")
                or snapshot["manifestDigest"] != binding["manifest"]
                or snapshot["baselineDigest"] != binding["baseline"]
                or not runner.store.set_current_lease_if_matches({}, lease)):
            return ["code-recheck-stale"]
        # Claim is single use even for a timeout. Subsequent reconciliation
        # releases VERIFYING leases or continues normal FINAL handling.
        runner._verify(task, recheck_of=row["bundle_id"])
        return ["code-rechecked"]
    except Exception as error:
        logger.warning("could not recheck saved workspace (%s)", type(error).__name__)
        return ["code-recheck-unavailable"]
