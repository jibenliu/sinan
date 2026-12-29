"""Tests for 1.1 run-to-run handoff records (task-68)."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from services.coordinator.api import CoordinatorApp
from services.coordinator.audit_export import (
    SECTION_ORDER,
    compute_bundle_digest,
    export_audit_bundle,
    verify_bundle_digest,
)
from services.coordinator.identity import trusted_header_actor_resolver
from services.coordinator.service import (
    NotFound,
    Principal,
    SequenceIdGenerator,
    TaskService,
)
from services.coordinator.store import SqliteStore
from services.coordinator.tests.helpers import (
    FakeClock,
    assertion_result,
    context_manifest,
    correction_bound_facts,
    create_task,
    make_service,
    p2_request,
    run_event,
)


def canonical(value) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def compute_handoff_digest(summary: dict) -> str:
    payload = {
        key: value
        for key, value in summary.items()
        if key not in {"handoffDigest", "createdAt"}
    }
    return "sha256:" + hashlib.sha256(
        canonical(payload).encode("utf-8")
    ).hexdigest()


def preview_with_secret(secret: str) -> dict:
    preview = {
        "schemaVersion": "1",
        "workspaceRev": "W0",
        "generatedAt": "2026-12-22T09:00:00Z",
        "files": [
            {
                "path": "secret.txt",
                "status": "ADDED",
                "additions": 1,
                "deletions": 0,
                "binary": False,
                "protected": False,
                "outsideAllow": False,
                "diff": f"+{secret}",
            }
        ],
        "fileCount": 1,
        "truncated": False,
        "redactions": 0,
    }
    payload = {
        key: value
        for key, value in preview.items()
        if key not in {"generatedAt", "previewDigest"}
    }
    preview["previewDigest"] = "sha256:" + hashlib.sha256(
        canonical(payload).encode("utf-8")
    ).hexdigest()
    return preview


def rich_replan_prior_run(
    service,
    *,
    manifest_count: int = 2,
    assertion_count: int = 9,
    unresolved_count: int = 1,
    manifest_secret: str | None = None,
    assertion_secret: str | None = None,
    approval_secret: str | None = None,
    extra_approvals: int = 0,
) -> dict:
    """Drive run-1 through E2 + FINAL RETURN + hold + CORRECTION REPLAN + P3."""
    created = create_task(service, sop_ref="legacy-handoff@1")
    claim = service.claim_command(
        created.command_id,
        node_id="N3",
        capability_ref="K1",
    )
    service.submit_receipt(
        created.command_id,
        run_id=claim.run_id,
        epoch=claim.epoch,
        receipt_seq="1",
        status="APPLIED",
    )
    manifests = []
    for index in range(manifest_count):
        manifest = context_manifest(plan_ref=f"S{index + 1:02d}")
        if manifest_secret is not None:
            manifest["includedEvidence"][0]["ref"] = manifest_secret
            manifest["summarySources"][0]["ref"] = manifest_secret
        stored = service.store_context_manifest(
            "run-1",
            manifest=manifest,
            command_id="cmd-1",
            idempotency_key=f"rich-manifest-{index}",
        )
        manifests.append(stored["manifestDigest"])

    assertions = []
    for index in range(1, assertion_count + 1):
        assertion_id = (
            f"AC{index:02d}" if index <= 9 else f"EX{index:02d}"
        )
        result = assertion_result(assertion_id, "PASS")
        if assertion_secret is not None and index == 1:
            result["expected"] = assertion_secret
            result["actual"] = assertion_secret
            result["evidenceRef"] = f"evidence:{assertion_secret}"
        assertions.append(result)
    bundle = service.submit_bundle(
        "run-1",
        workspace_rev="W1",
        goal_version="1",
        plan_ref="S1",
        bundle_ref="B1",
        assertion_results=assertions,
        artifact_ref="artifact:W1",
        idempotency_key="rich-bundle",
    )
    if not bundle["acceptanceEligible"]:
        raise AssertionError("rich prior bundle must be acceptance-eligible")

    events = []
    for index in range(unresolved_count):
        events.append(
            run_event(
                f"rich-evt-{index + 1}",
                str(index + 1),
                call_id=f"X{index + 1}",
                effect="UNKNOWN",
                payload_ref=(
                    f"local:{assertion_secret}"
                    if assertion_secret is not None
                    else None
                ),
            )
        )
    if events:
        service.ingest_events(
            "run-1",
            epoch="1",
            stream_id="node-N3-R1",
            events=events,
            idempotency_key="rich-events",
        )

    final_approval = service.get_approval(bundle["approvalId"])
    service.decide_approval(
        approval_id=bundle["approvalId"],
        choice="RETURN",
        expected_task_rev=5,
        expected_approval_rev=1,
        bound_digest=final_approval["boundDigest"],
        actor="actor:U7",
        idempotency_key="rich-return",
    )
    service.hold_task(
        "task-1",
        expected_rev=6,
        actor="actor:U7",
        idempotency_key="rich-hold",
    )
    expires_at = "2026-12-22T09:15:00Z"
    correction_facts = correction_bound_facts(
        "run-1",
        expires_at=expires_at,
    )
    if approval_secret is not None:
        correction_facts["secretNote"] = approval_secret
        correction_facts["preview"] = preview_with_secret(approval_secret)
    correction = service.open_approval(
        run_id="run-1",
        kind="CORRECTION",
        decision_ref="D1",
        expected_task_rev=7,
        bound_facts=correction_facts,
        choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
        expires_at=expires_at,
        idempotency_key="rich-correction",
    )
    service.decide_approval(
        approval_id=correction["approvalId"],
        choice="REPLAN",
        expected_task_rev=8,
        expected_approval_rev=1,
        bound_digest=correction["boundDigest"],
        actor="actor:U7",
        idempotency_key="rich-replan",
    )
    if extra_approvals:
        with service.store.transaction() as conn:
            for index in range(extra_approvals):
                conn.execute(
                    """
                    INSERT INTO approvals(
                        approval_id, task_id, run_id, kind, decision_ref,
                        task_rev, approval_rev, state, bound_digest,
                        bound_facts_json, choices_json, expires_at, actor,
                        choice, created_at, updated_at
                    ) VALUES (?, 'task-1', 'run-1', 'CORRECTION', ?, 8, 1,
                              'PENDING', ?, '{}', '[]', ?, NULL, NULL, ?, ?)
                    """,
                    (
                        f"extra-approval-{index + 1:02d}",
                        f"DX{index + 1}",
                        "sha256:" + "0" * 64,
                        expires_at,
                        "2026-12-22T09:00:00Z",
                        "2026-12-22T09:00:00Z",
                    ),
                )

    goal = p2_request()["goal"]
    goal["instructionRef"] = "user-message:T42:instruction-v2"
    revision = service.revise_goal(
        "task-1",
        expected_task_rev=9,
        parent_goal_version="1",
        goal=goal,
        reason="revised goal after replan",
        actor="actor:U7",
        idempotency_key="rich-p3",
    )
    return {
        "created": created,
        "run_id": claim.run_id,
        "bundle": bundle,
        "manifests": manifests,
        "final_approval": final_approval,
        "correction": correction,
        "revision": revision,
        "goal": goal,
    }


def revision_prior_run(
    service,
    *,
    manifest_secret: str | None = None,
) -> dict:
    """Drive run-1 through hold + REQUEST_REVISION + P3 (no bundle)."""
    created = create_task(service)
    claim = service.claim_command(
        created.command_id,
        node_id="N3",
        capability_ref="K1",
    )
    service.submit_receipt(
        created.command_id,
        run_id=claim.run_id,
        epoch=claim.epoch,
        receipt_seq="1",
        status="APPLIED",
    )
    manifest = context_manifest(plan_ref="S1")
    if manifest_secret is not None:
        manifest["includedEvidence"][0]["ref"] = manifest_secret
    stored_manifest = service.store_context_manifest(
        "run-1",
        manifest=manifest,
        command_id="cmd-1",
        idempotency_key="revision-manifest",
    )
    service.hold_task(
        "task-1",
        expected_rev=3,
        actor="actor:U7",
        idempotency_key="revision-hold",
    )
    expires_at = "2026-12-22T09:15:00Z"
    approval = service.open_approval(
        run_id="run-1",
        kind="CORRECTION",
        decision_ref="D1",
        expected_task_rev=4,
        bound_facts=correction_bound_facts(
            "run-1",
            expires_at=expires_at,
        ),
        choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
        expires_at=expires_at,
        idempotency_key="revision-approval",
    )
    decision = service.decide_approval(
        approval_id=approval["approvalId"],
        choice="REQUEST_REVISION",
        expected_task_rev=5,
        expected_approval_rev=1,
        bound_digest=approval["boundDigest"],
        actor="actor:U7",
        idempotency_key="revision-decision",
    )
    task = service.get_task("task-1")
    goal = p2_request()["goal"]
    goal["instructionRef"] = "user-message:T42:instruction-v2"
    revision = service.revise_goal(
        "task-1",
        expected_task_rev=int(task["rev"]),
        parent_goal_version="1",
        goal=goal,
        reason="revised goal after request revision",
        actor="actor:U7",
        idempotency_key="revision-p3",
    )
    return {
        "created": created,
        "run_id": claim.run_id,
        "approval": approval,
        "decision": decision,
        "manifest_digest": stored_manifest["manifestDigest"],
        "revision": revision,
        "goal": goal,
    }


class RunHandoffServiceTests(unittest.TestCase):
    def make_service(self):
        store, service, clock = make_service()
        self.addCleanup(store.close)
        return store, service, clock

    def test_migration_adds_run_handoffs_table(self):
        store, _, _ = self.make_service()
        columns = {
            row["name"]
            for row in store.query_all("PRAGMA table_info(run_handoffs)")
        }
        for column in (
            "handoff_id",
            "task_id",
            "from_run_id",
            "from_epoch",
            "from_goal_version",
            "to_run_id",
            "to_epoch",
            "to_goal_version",
            "prior_workspace_rev",
            "prior_bundle_id",
            "assertion_summary_json",
            "prior_approvals_json",
            "prior_manifest_count",
            "prior_manifest_digests_json",
            "from_instruction_ref",
            "to_instruction_ref",
            "unresolved_effects_json",
            "handoff_digest",
            "summary_json",
            "created_at",
        ):
            self.assertIn(column, columns)
        self.assertEqual(
            store.query_one(
                "SELECT version FROM schema_migrations WHERE version = 11"
            )["version"],
            11,
        )

    def test_first_run_has_no_handoff(self):
        store, service, _ = self.make_service()
        created = create_task(service)
        service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        task = service.get_task("task-1")
        self.assertEqual(task["currentRunId"], "run-1")
        self.assertIsNone(task["latestHandoff"])
        self.assertEqual(
            store.query_one(
                "SELECT COUNT(*) AS n FROM run_handoffs"
            )["n"],
            0,
        )
        with self.assertRaises(NotFound):
            service.get_run_handoff("run-1")
        with self.assertRaises(NotFound):
            service.get_run_handoff("run-missing")

    def test_p3_replan_run2_handoff_q1_endpoint_and_replay(self):
        store, service, _ = self.make_service()
        prior = rich_replan_prior_run(service)
        # P3 queued run-2's START_RUN; no run-2 yet.
        queued_task = service.get_task("task-1")
        self.assertEqual(queued_task["phase"], "QUEUED")
        self.assertIsNone(queued_task["currentRunId"])
        self.assertIsNone(queued_task["latestHandoff"])
        self.assertEqual(
            store.query_one(
                "SELECT COUNT(*) AS n FROM run_handoffs"
            )["n"],
            0,
        )
        # Replaying P3 returns the cached revision and does not create a run
        # or handoff.
        replayed_revision = service.revise_goal(
            "task-1",
            expected_task_rev=9,
            parent_goal_version="1",
            goal=prior["goal"],
            reason="revised goal after replan",
            actor="actor:U7",
            idempotency_key="rich-p3",
        )
        self.assertEqual(replayed_revision, prior["revision"])
        self.assertEqual(
            store.query_one(
                "SELECT COUNT(*) AS n FROM run_handoffs"
            )["n"],
            0,
        )

        claim = service.claim_command(
            prior["revision"]["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        self.assertEqual((claim.run_id, claim.epoch), ("run-2", 2))
        task = service.get_task("task-1")
        handoff = task["latestHandoff"]
        self.assertIsNotNone(handoff)
        self.assertEqual(handoff["handoffId"], "handoff-1")
        self.assertEqual(handoff["taskId"], "task-1")
        self.assertEqual(handoff["fromRunId"], "run-1")
        self.assertEqual(handoff["fromEpoch"], "1")
        self.assertEqual(handoff["fromGoalVersion"], "1")
        self.assertEqual(handoff["toRunId"], "run-2")
        self.assertEqual(handoff["toEpoch"], "2")
        self.assertEqual(handoff["toGoalVersion"], "2")
        self.assertEqual(handoff["priorWorkspaceRev"], "W1")
        self.assertEqual(handoff["priorBundleId"], "bundle-1")
        self.assertEqual(handoff["priorBundleRef"], "B1")
        self.assertEqual(handoff["priorArtifactRef"], "artifact:W1")
        self.assertIs(handoff["priorBundleEligible"], True)
        self.assertRegex(
            handoff["priorBundleDigest"],
            r"^sha256:[0-9a-f]{64}$",
        )
        self.assertEqual(
            handoff["assertions"],
            {
                "total": 9,
                "PASS": 9,
                "FAIL": 0,
                "UNKNOWN": 0,
                "pass": 9,
                "fail": 0,
                "unknown": 0,
                "byStatus": {"PASS": 9, "FAIL": 0, "UNKNOWN": 0},
                "missing": 0,
                "missingAssertionIds": [],
            },
        )
        self.assertEqual(
            handoff["assertionSummary"],
            handoff["assertions"],
        )
        self.assertEqual(handoff["priorApprovalCount"], 2)
        approvals = handoff["priorApprovals"]
        self.assertEqual(
            [(item["approvalId"], item["kind"], item["state"], item["choice"])
             for item in approvals],
            [
                ("approval-1", "FINAL", "DECIDED", "RETURN"),
                ("approval-2", "CORRECTION", "DECIDED", "REPLAN"),
            ],
        )
        self.assertEqual(
            handoff["priorManifests"],
            {
                "count": 2,
                "digests": prior["manifests"],
                "truncated": False,
            },
        )
        self.assertEqual(handoff["priorManifestCount"], 2)
        self.assertEqual(
            handoff["priorManifestDigests"],
            prior["manifests"],
        )
        self.assertEqual(
            handoff["instructionRefs"],
            {
                "prior": p2_request()["goal"]["instructionRef"],
                "new": "user-message:T42:instruction-v2",
            },
        )
        self.assertEqual(handoff["unresolvedEffects"], ["call:X1"])
        self.assertFalse(handoff["truncated"])
        self.assertEqual(handoff["createdAt"], "2026-12-22T09:00:00Z")
        self.assertEqual(
            handoff["handoffDigest"],
            compute_handoff_digest(handoff),
        )
        self.assertRegex(
            handoff["handoffDigest"],
            r"^sha256:[0-9a-f]{64}$",
        )

        # Q7 returns the same summary for the receiving run only.
        self.assertEqual(service.get_run_handoff("run-2"), handoff)
        with self.assertRaises(NotFound):
            service.get_run_handoff("run-1")
        with self.assertRaises(NotFound):
            service.get_run_handoff("run-unknown")

        # DB row mirrors the summary columns.
        row = store.query_one(
            "SELECT * FROM run_handoffs WHERE to_run_id = 'run-2'"
        )
        self.assertEqual(row["handoff_id"], "handoff-1")
        self.assertEqual(row["from_run_id"], "run-1")
        self.assertEqual(row["from_epoch"], 1)
        self.assertEqual(row["from_goal_version"], "1")
        self.assertEqual(row["to_epoch"], 2)
        self.assertEqual(row["to_goal_version"], "2")
        self.assertEqual(row["prior_workspace_rev"], "W1")
        self.assertEqual(row["prior_bundle_id"], "bundle-1")
        self.assertEqual(row["prior_manifest_count"], 2)
        self.assertEqual(row["from_instruction_ref"], "user-message:T42:instruction")
        self.assertEqual(row["to_instruction_ref"], "user-message:T42:instruction-v2")
        self.assertEqual(row["handoff_digest"], handoff["handoffDigest"])
        self.assertEqual(json.loads(row["summary_json"]), handoff)
        self.assertEqual(
            json.loads(row["assertion_summary_json"]),
            handoff["assertions"],
        )
        self.assertEqual(
            json.loads(row["prior_approvals_json"]),
            handoff["priorApprovals"],
        )
        self.assertEqual(
            json.loads(row["prior_manifest_digests_json"]),
            handoff["priorManifests"]["digests"],
        )
        self.assertEqual(
            json.loads(row["unresolved_effects_json"]),
            ["call:X1"],
        )

        # Claim replay is idempotent and does not create another handoff.
        replay = service.claim_command(
            prior["revision"]["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        self.assertEqual((replay.run_id, replay.epoch), ("run-2", 2))
        self.assertEqual(
            store.query_one(
                "SELECT COUNT(*) AS n FROM run_handoffs"
            )["n"],
            1,
        )
        self.assertEqual(
            service.get_task("task-1")["latestHandoff"],
            handoff,
        )

    def test_request_revision_flow_handoff_and_chain_current_run_match(self):
        store, service, _ = self.make_service()
        prior = revision_prior_run(service)
        claim = service.claim_command(
            prior["revision"]["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        self.assertEqual(claim.run_id, "run-2")
        handoff = service.get_task("task-1")["latestHandoff"]
        self.assertEqual(handoff["fromRunId"], "run-1")
        self.assertEqual(handoff["toRunId"], "run-2")
        self.assertEqual(handoff["priorWorkspaceRev"], "W0")
        self.assertIsNone(handoff["priorBundleId"])
        self.assertIsNone(handoff["priorBundleEligible"])
        self.assertEqual(
            handoff["assertions"]["total"],
            0,
        )
        self.assertEqual(handoff["priorApprovalCount"], 1)
        self.assertEqual(
            [
                (item["kind"], item["state"], item["choice"])
                for item in handoff["priorApprovals"]
            ],
            [("CORRECTION", "DECIDED", "REQUEST_REVISION")],
        )
        self.assertEqual(
            handoff["priorManifests"],
            {
                "count": 1,
                "digests": [prior["manifest_digest"]],
                "truncated": False,
            },
        )
        self.assertEqual(handoff["unresolvedEffects"], [])
        self.assertEqual(
            handoff["instructionRefs"]["new"],
            "user-message:T42:instruction-v2",
        )
        self.assertEqual(
            handoff["handoffDigest"],
            compute_handoff_digest(handoff),
        )
        self.assertEqual(service.get_run_handoff("run-2"), handoff)

        # Advance run-2 into a successful RUNNING turn, hold, and P3 to
        # run-3; Q1 latestHandoff must follow the current run only.
        service.submit_receipt(
            prior["revision"]["commandId"],
            run_id="run-2",
            epoch=2,
            receipt_seq="1",
            status="APPLIED",
        )
        running_task = service.get_task("task-1")
        service.hold_task(
            "task-1",
            expected_rev=int(running_task["rev"]),
            actor="actor:U7",
            idempotency_key="second-hold",
        )
        held_task = service.get_task("task-1")
        goal = p2_request()["goal"]
        goal["instructionRef"] = "user-message:T42:instruction-v3"
        revision2 = service.revise_goal(
            "task-1",
            expected_task_rev=int(held_task["rev"]),
            parent_goal_version="2",
            goal=goal,
            reason="third run",
            actor="actor:U7",
            idempotency_key="second-p3",
        )
        queued = service.get_task("task-1")
        self.assertIsNone(queued["currentRunId"])
        self.assertIsNone(queued["latestHandoff"])
        claim2 = service.claim_command(
            revision2["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        self.assertEqual((claim2.run_id, claim2.epoch), ("run-3", 3))
        task3 = service.get_task("task-1")
        handoff2 = task3["latestHandoff"]
        self.assertEqual(handoff2["handoffId"], "handoff-2")
        self.assertEqual(handoff2["fromRunId"], "run-2")
        self.assertEqual(handoff2["fromEpoch"], "2")
        self.assertEqual(handoff2["fromGoalVersion"], "2")
        self.assertEqual(handoff2["toRunId"], "run-3")
        self.assertEqual(handoff2["toEpoch"], "3")
        self.assertEqual(handoff2["toGoalVersion"], "3")
        self.assertEqual(
            handoff2["instructionRefs"],
            {
                "prior": "user-message:T42:instruction-v2",
                "new": "user-message:T42:instruction-v3",
            },
        )
        self.assertEqual(
            handoff2["priorWorkspaceRev"],
            None,
        )
        self.assertEqual(
            handoff2["priorApprovals"],
            [],
        )
        # Old run endpoint still returns its own incoming handoff; run-3
        # returns the new one.
        self.assertEqual(service.get_run_handoff("run-2"), handoff)
        self.assertEqual(service.get_run_handoff("run-3"), handoff2)
        with self.assertRaises(NotFound):
            service.get_run_handoff("run-1")

    def test_plain_p3_from_holding_builds_minimal_handoff(self):
        store, service, _ = self.make_service()
        created = create_task(service)
        claim = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        service.submit_receipt(
            created.command_id,
            run_id=claim.run_id,
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
        )
        service.hold_task(
            "task-1",
            expected_rev=3,
            actor="actor:U7",
            idempotency_key="plain-hold",
        )
        goal = p2_request()["goal"]
        goal["instructionRef"] = "user-message:T42:instruction-v2"
        revision = service.revise_goal(
            "task-1",
            expected_task_rev=4,
            parent_goal_version="1",
            goal=goal,
            reason="plain P3",
            actor="actor:U7",
            idempotency_key="plain-p3",
        )
        service.claim_command(
            revision["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        handoff = service.get_task("task-1")["latestHandoff"]
        self.assertEqual(handoff["fromRunId"], "run-1")
        self.assertEqual(handoff["toRunId"], "run-2")
        self.assertIsNone(handoff["priorWorkspaceRev"])
        self.assertIsNone(handoff["priorBundleId"])
        self.assertIsNone(handoff["priorBundleEligible"])
        self.assertEqual(handoff["assertions"]["total"], 0)
        self.assertEqual(handoff["priorApprovals"], [])
        self.assertEqual(handoff["priorApprovalCount"], 0)
        self.assertEqual(
            handoff["priorManifests"],
            {"count": 0, "digests": [], "truncated": False},
        )
        self.assertEqual(handoff["unresolvedEffects"], [])
        self.assertFalse(handoff["truncated"])
        self.assertEqual(
            handoff["instructionRefs"],
            {
                "prior": p2_request()["goal"]["instructionRef"],
                "new": "user-message:T42:instruction-v2",
            },
        )
        self.assertEqual(
            handoff["handoffDigest"],
            compute_handoff_digest(handoff),
        )
        self.assertEqual(service.get_run_handoff("run-2"), handoff)
        row = store.query_one(
            "SELECT * FROM run_handoffs WHERE to_run_id = 'run-2'"
        )
        self.assertEqual(row["prior_manifest_count"], 0)
        self.assertIsNone(row["prior_bundle_id"])
        self.assertIsNone(row["prior_workspace_rev"])

    def test_handoff_digest_excludes_created_at_and_is_stable(self):
        _, service_a, clock_a = self.make_service()
        prior_a = revision_prior_run(service_a)
        service_a.claim_command(
            prior_a["revision"]["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        handoff_a = service_a.get_task("task-1")["latestHandoff"]

        _, service_b, clock_b = self.make_service()
        prior_b = revision_prior_run(service_b)
        clock_b.advance(3600)
        service_b.claim_command(
            prior_b["revision"]["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        handoff_b = service_b.get_task("task-1")["latestHandoff"]
        self.assertEqual(handoff_a["createdAt"], "2026-12-22T09:00:00Z")
        self.assertEqual(handoff_b["createdAt"], "2026-12-22T10:00:00Z")
        self.assertEqual(
            handoff_a["handoffDigest"],
            handoff_b["handoffDigest"],
        )
        without_created_a = {
            key: value
            for key, value in handoff_a.items()
            if key != "createdAt"
        }
        without_created_b = {
            key: value
            for key, value in handoff_b.items()
            if key != "createdAt"
        }
        self.assertEqual(without_created_a, without_created_b)
        self.assertEqual(
            handoff_a["handoffDigest"],
            compute_handoff_digest(handoff_a),
        )
        self.assertEqual(
            handoff_b["handoffDigest"],
            compute_handoff_digest(handoff_b),
        )

    def test_handoff_excludes_secrets_and_raw_evidence(self):
        secret_manifest = "TOP_SECRET_MANIFEST_BODY"
        secret_assertion = "TOP_SECRET_ASSERTION_VALUE"
        secret_approval = "TOP_SECRET_PREVIEW_DIFF"
        store, service, _ = self.make_service()
        prior = rich_replan_prior_run(
            service,
            manifest_secret=secret_manifest,
            assertion_secret=secret_assertion,
            approval_secret=secret_approval,
        )
        service.claim_command(
            prior["revision"]["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        handoff = service.get_task("task-1")["latestHandoff"]
        serialized = canonical(handoff)
        for secret in (secret_manifest, secret_assertion, secret_approval):
            self.assertNotIn(secret, serialized)
        for forbidden in (
            "assertionResults",
            "boundFacts",
            "preview",
            "manifest\"",
            "manifestJson",
            "prompt",
            "token",
            "cookie",
        ):
            self.assertNotIn(forbidden, serialized)
        self.assertEqual(handoff["priorWorkspaceRev"], "W1")
        self.assertEqual(
            handoff["instructionRefs"]["prior"],
            p2_request()["goal"]["instructionRef"],
        )
        self.assertEqual(handoff["unresolvedEffects"], ["call:X1"])
        # The raw manifest/assertion rows still exist; only the summary avoids
        # them.
        self.assertEqual(
            store.query_one(
                "SELECT COUNT(*) AS n FROM context_manifests"
            )["n"],
            2,
        )
        self.assertIn(
            secret_approval,
            store.query_one(
                "SELECT bound_facts_json FROM approvals "
                "WHERE approval_id = 'approval-2'"
            )["bound_facts_json"],
        )

    def test_handoff_bounds_lists_and_summary_size(self):
        store, service, _ = self.make_service()
        prior = rich_replan_prior_run(
            service,
            manifest_count=40,
            assertion_count=25,
            unresolved_count=40,
            extra_approvals=18,
        )
        service.claim_command(
            prior["revision"]["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        handoff = service.get_task("task-1")["latestHandoff"]
        self.assertLessEqual(
            len(canonical(handoff).encode("utf-8")),
            32 * 1024,
        )
        self.assertTrue(handoff["truncated"])
        self.assertTrue(handoff["priorManifests"]["truncated"])
        self.assertEqual(handoff["priorManifests"]["count"], 40)
        self.assertEqual(
            len(handoff["priorManifests"]["digests"]),
            32,
        )
        self.assertEqual(
            handoff["priorManifestDigests"],
            handoff["priorManifests"]["digests"],
        )
        self.assertEqual(handoff["assertions"]["total"], 25)
        self.assertEqual(handoff["assertions"]["PASS"], 25)
        self.assertEqual(
            handoff["assertionSummary"],
            handoff["assertions"],
        )
        self.assertEqual(len(handoff["unresolvedEffects"]), 32)
        self.assertEqual(handoff["unresolvedEffects"][0], "call:X1")
        self.assertEqual(handoff["priorApprovalCount"], 20)
        self.assertEqual(len(handoff["priorApprovals"]), 16)
        self.assertEqual(
            handoff["handoffDigest"],
            compute_handoff_digest(handoff),
        )
        row = store.query_one(
            "SELECT * FROM run_handoffs WHERE to_run_id = 'run-2'"
        )
        self.assertLessEqual(
            len(row["summary_json"].encode("utf-8")),
            32 * 1024,
        )
        self.assertEqual(row["prior_manifest_count"], 40)
        self.assertEqual(
            len(json.loads(row["prior_manifest_digests_json"])),
            32,
        )


class RunHandoffApiAndAuthTests(unittest.TestCase):
    def _build_claims_handoff(
        self,
        app,
        service,
        *,
        claims_headers: dict[str, str],
        actor: str = "actor:U7",
        authorized_projects: frozenset[str] | None = frozenset({"P9"}),
        project_id: str = "P9",
        node_id: str = "N3",
    ) -> tuple[str, str]:
        request = p2_request()
        request["projectId"] = project_id
        status, created = app.handle(
            "POST",
            "/v1/tasks",
            {**claims_headers, "Idempotency-Key": "handoff-api-task"},
            json.dumps(request).encode("utf-8"),
        )
        self.assertEqual(status, 201, created)
        task_id = created["taskId"]
        claim = service.claim_command(
            created["commandId"],
            node_id=node_id,
            capability_ref="K1",
        )
        service.submit_receipt(
            created["commandId"],
            run_id=claim.run_id,
            epoch=claim.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        principal = Principal(actor, authorized_projects)
        service.hold_task(
            task_id,
            expected_rev=3,
            actor=actor,
            principal=principal,
            idempotency_key="handoff-api-hold",
        )
        expires_at = "2026-12-22T09:15:00Z"
        approval = service.open_approval(
            run_id=claim.run_id,
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(
                claim.run_id,
                task_id=task_id,
                expires_at=expires_at,
            ),
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key="handoff-api-approval",
        )
        service.decide_approval(
            approval_id=approval["approvalId"],
            choice="REQUEST_REVISION",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor=actor,
            principal=principal,
            idempotency_key="handoff-api-decision",
        )
        task = service.get_task(task_id, principal=principal)
        goal = p2_request()["goal"]
        goal["instructionRef"] = "user-message:T42:instruction-v2"
        revision = service.revise_goal(
            task_id,
            expected_task_rev=int(task["rev"]),
            parent_goal_version="1",
            goal=goal,
            reason="handoff auth api",
            actor=actor,
            principal=principal,
            idempotency_key="handoff-api-p3",
        )
        new_claim = service.claim_command(
            revision["commandId"],
            node_id=node_id,
            capability_ref="K1",
        )
        return task_id, new_claim.run_id

    def test_unscoped_api_q1_and_endpoint(self):
        store, service, _ = make_service()
        self.addCleanup(store.close)
        prior = revision_prior_run(service)
        service.claim_command(
            prior["revision"]["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        app = CoordinatorApp(service)
        status, task = app.handle("GET", "/v1/tasks/task-1", {}, b"")
        self.assertEqual(status, 200)
        handoff = task["latestHandoff"]
        self.assertEqual(handoff["handoffId"], "handoff-1")
        status, body = app.handle(
            "GET",
            "/v1/runs/run-2/handoff",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(body, handoff)
        for run_id in ("run-1", "run-missing"):
            status, error = app.handle(
                "GET",
                f"/v1/runs/{run_id}/handoff",
                {},
                b"",
            )
            self.assertEqual(status, 404)
            self.assertEqual(error["code"], "NOT_FOUND")

    def test_handoff_endpoint_auth_device_project_claims_and_node_token(self):
        # Device-binding creator path.
        store, service, _ = make_service(enforce_device_scope=True)
        self.addCleanup(store.close)
        pairing = service.create_pairing(
            project_id="P9",
            desktop_identity="desktop-handoff",
            expires_in="10m",
            idempotency_key="handoff-pairing",
        )
        service.confirm_pairing(
            pairing["pairingId"],
            ticket=pairing["ticket"],
            mobile_identity="actor:U7",
            confirmation={"scope": {"projectId": "P9"}},
            idempotency_key="handoff-confirm",
        )
        app = CoordinatorApp(
            service,
            actor_resolver=trusted_header_actor_resolver(),
        )
        task_id, run_id = self._build_claims_handoff(
            app,
            service,
            claims_headers={"X-Authenticated-Subject": "actor:U7"},
            authorized_projects=None,
        )
        status, handoff = app.handle(
            "GET",
            f"/v1/runs/{run_id}/handoff",
            {"X-Authenticated-Subject": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(handoff["toRunId"], run_id)
        self.assertEqual(
            app.handle(
                "GET",
                f"/v1/runs/{run_id}/handoff",
                {"X-Authenticated-Subject": "actor:U8"},
                b"",
            )[0],
            403,
        )
        self.assertEqual(
            app.handle(
                "GET",
                f"/v1/runs/{run_id}/handoff",
                {},
                b"",
            )[0],
            401,
        )
        # Device-scope mode without node token config: assigned node header is
        # accepted as before.
        status, node_handoff = app.handle(
            "GET",
            f"/v1/runs/{run_id}/handoff",
            {"X-Node-Id": "N3"},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(node_handoff, handoff)

        # Project-claims + per-node token path.
        store2, service2, _ = make_service(enforce_device_scope=True)
        self.addCleanup(store2.close)
        app2 = CoordinatorApp(
            service2,
            actor_resolver=trusted_header_actor_resolver(),
            node_token_map={"N3": "tok-n3", "N4": "tok-n4"},
        )
        claims = {
            "X-Authenticated-Subject": "actor:U7",
            "X-Authenticated-Projects": "P9",
        }
        task2, run2 = self._build_claims_handoff(
            app2,
            service2,
            claims_headers=claims,
            authorized_projects=frozenset({"P9"}),
        )
        status, handoff2 = app2.handle(
            "GET",
            f"/v1/runs/{run2}/handoff",
            claims,
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(handoff2["toRunId"], run2)
        status, task_projection = app2.handle(
            "GET",
            f"/v1/tasks/{task2}",
            claims,
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(task_projection["latestHandoff"], handoff2)

        for headers in (
            {"X-Authenticated-Subject": "actor:U7", "X-Authenticated-Projects": "P10"},
            {"X-Authenticated-Subject": "actor:U8", "X-Authenticated-Projects": "P9"},
            {"X-Node-Id": "N4", "X-Node-Token": "tok-n4"},
            {"X-Node-Id": "N3", "X-Node-Token": "wrong"},
        ):
            with self.subTest(headers=headers):
                status, _ = app2.handle(
                    "GET",
                    f"/v1/runs/{run2}/handoff",
                    headers,
                    b"",
                )
                self.assertIn(status, (401, 403))
        for headers in (
            {"X-Node-Id": "N3", "X-Node-Token": "tok-n3"},
            {"X-Node-Token": "tok-n3"},
        ):
            with self.subTest(headers=headers):
                status, body = app2.handle(
                    "GET",
                    f"/v1/runs/{run2}/handoff",
                    headers,
                    b"",
                )
                self.assertEqual(status, 200)
                self.assertEqual(body, handoff2)
        status, _ = app2.handle(
            "GET",
            "/v1/runs/run-1/handoff",
            claims,
            b"",
        )
        self.assertEqual(status, 404)
        status, _ = app2.handle(
            "GET",
            "/v1/runs/run-missing/handoff",
            claims,
            b"",
        )
        self.assertEqual(status, 404)


class RunHandoffAuditTests(unittest.TestCase):
    def test_audit_export_includes_handoffs_and_latest_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "coordinator.sqlite"
            store = SqliteStore(str(db_path))
            clock = FakeClock()
            service = TaskService(
                store,
                clock=clock,
                ids=SequenceIdGenerator(),
            )
            prior = revision_prior_run(service)
            service.claim_command(
                prior["revision"]["commandId"],
                node_id="N3",
                capability_ref="K1",
            )
            handoff = service.get_task("task-1")["latestHandoff"]
            store.close()

            bundle = export_audit_bundle(str(db_path))
            self.assertIn("handoffs", SECTION_ORDER)
            self.assertTrue(verify_bundle_digest(bundle))
            self.assertEqual(
                bundle["bundleDigest"],
                compute_bundle_digest(bundle),
            )
            self.assertEqual(
                bundle["manifest"]["counts"]["handoffs"],
                1,
            )
            task_bundle = bundle["tasks"][0]
            self.assertEqual(task_bundle["handoffs"], [handoff])
            self.assertEqual(task_bundle["task"]["latestHandoff"], handoff)
            self.assertEqual(
                handoff["handoffDigest"],
                compute_handoff_digest(handoff),
            )

            # Time filters apply to handoffs and latestHandoff consistently.
            excluded = export_audit_bundle(
                str(db_path),
                task_ids="task-1",
                since="2026-12-22T09:01:00Z",
            )
            excluded_task = excluded["tasks"][0]
            self.assertEqual(excluded_task["handoffs"], [])
            self.assertIsNone(excluded_task["task"]["latestHandoff"])
            self.assertEqual(
                excluded["manifest"]["counts"]["handoffs"],
                0,
            )
            included = export_audit_bundle(
                str(db_path),
                task_ids="task-1",
                until="2026-12-22T09:01:00Z",
            )
            self.assertEqual(included["tasks"][0]["handoffs"], [handoff])
            self.assertEqual(
                included["tasks"][0]["task"]["latestHandoff"],
                handoff,
            )


if __name__ == "__main__":
    unittest.main()
