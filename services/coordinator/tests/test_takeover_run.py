"""Tests for P6 explicit same-node run takeover (task-73 / F25)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from services.coordinator.api import CoordinatorApp
from services.coordinator.audit_export import (
    compute_bundle_digest,
    export_audit_bundle,
    verify_bundle_digest,
)
from services.coordinator.identity import trusted_header_actor_resolver
from services.coordinator.service import (
    Conflict,
    Forbidden,
    KeyReused,
    NotFound,
    Principal,
    SequenceIdGenerator,
    ServiceError,
    TaskService,
    ValidationError,
)
from services.coordinator.store import SqliteStore
from services.coordinator.tests.helpers import (
    FakeClock,
    assertion_result,
    context_manifest,
    correction_bound_facts,
    create_task,
    hold_for_decision,
    make_service,
    p2_request,
    run_event,
)


def _row(store, sql, params=()):
    row = store.query_one(sql, params)
    return None if row is None else dict(row)


def _rows(store, sql, params=()):
    return [dict(row) for row in store.query_all(sql, params)]


def running_task(service):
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
    return created, claim


def holding_task(service, *, pending_steer: bool = False):
    created, claim = running_task(service)
    steer = None
    if pending_steer:
        steer = service.request_command(
            created.task_id,
            expected_task_rev=3,
            run_id=claim.run_id,
            epoch=claim.epoch,
            kind="STEER_RUN",
            reason="steer before hold",
            instruction="keep working",
            actor="actor:U7",
            idempotency_key="takeover-steer",
        )
    service.hold_task(
        created.task_id,
        expected_rev=3,
        actor="actor:U7",
        idempotency_key="takeover-hold",
    )
    return created, claim, steer


def waiting_decision_task(service, *, pending_steer: bool = False):
    created, claim, steer = holding_task(
        service,
        pending_steer=pending_steer,
    )
    expires_at = "2026-12-22T09:15:00Z"
    approval = service.open_approval(
        run_id=claim.run_id,
        kind="CORRECTION",
        decision_ref="D1",
        expected_task_rev=4,
        bound_facts=correction_bound_facts(
            claim.run_id,
            expires_at=expires_at,
        ),
        choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
        expires_at=expires_at,
        idempotency_key="takeover-approval",
    )
    return created, claim, approval, steer


def awaiting_acceptance_task(
    service,
    *,
    with_evidence: bool = True,
):
    created, claim = running_task(service)
    manifest_digest = None
    if with_evidence:
        stored_manifest = service.store_context_manifest(
            "run-1",
            manifest=context_manifest(plan_ref="S1"),
            command_id="cmd-1",
            idempotency_key="takeover-manifest",
        )
        manifest_digest = stored_manifest["manifestDigest"]
    bundle = service.submit_bundle(
        "run-1",
        workspace_rev="W1",
        goal_version="1",
        plan_ref="S1",
        bundle_ref="B1",
        assertion_results=[
            assertion_result(f"AC{index:02d}", "PASS")
            for index in range(1, 10)
        ],
        artifact_ref="artifact:W1",
        idempotency_key="takeover-bundle",
    )
    if with_evidence:
        service.ingest_events(
            "run-1",
            epoch="1",
            stream_id="node-N3-R1",
            events=[run_event("takeover-evt", "1", call_id="X1")],
            idempotency_key="takeover-event",
        )
    return created, claim, bundle, manifest_digest


def request_takeover(
    service,
    *,
    expected_task_rev: int,
    run_id: str = "run-1",
    epoch: int = 1,
    reason: str = "operator takeover",
    actor: str = "actor:U7",
    idempotency_key: str = "takeover-1",
):
    return service.takeover_run(
        "task-1",
        expected_task_rev=expected_task_rev,
        run_id=run_id,
        epoch=epoch,
        reason=reason,
        actor=actor,
        idempotency_key=idempotency_key,
    )


class TakeoverServiceTests(unittest.TestCase):
    def make_service(self):
        store, service, clock = make_service()
        self.addCleanup(store.close)
        return store, service, clock

    def test_migration_adds_takeover_from_run_id_and_projections(self):
        store, service, _ = self.make_service()
        columns = {
            row["name"]
            for row in store.query_all("PRAGMA table_info(commands)")
        }
        self.assertIn("takeover_from_run_id", columns)
        self.assertEqual(
            store.query_one(
                "SELECT version FROM schema_migrations WHERE version = 12"
            )["version"],
            12,
        )
        created = create_task(service)
        command = service.get_command(created.command_id)
        self.assertIsNone(command["takeoverFromRunId"])
        page = service.pull_commands("N3", after_cursor="0")
        self.assertIsNone(page["commands"][0]["takeoverFromRunId"])

    def test_takeover_from_holding_expires_steer_claims_run2_and_handoff(self):
        store, service, _ = self.make_service()
        created, claim, steer = holding_task(service, pending_steer=True)
        self.assertEqual(service.get_task("task-1")["phase"], "HOLDING")
        self.assertEqual(service.get_task("task-1")["rev"], "4")
        before = {
            "task": _row(store, "SELECT * FROM tasks WHERE task_id='task-1'"),
            "run": _row(store, "SELECT * FROM runs WHERE run_id='run-1'"),
        }
        result = request_takeover(
            service,
            expected_task_rev=4,
            reason="  operator takeover  ",
            idempotency_key="takeover-hold",
        )
        self.assertEqual(
            result,
            {
                "taskId": "task-1",
                "fromRunId": "run-1",
                "targetNodeId": "N3",
                "commandId": "cmd-3",
                "phase": "QUEUED",
                "taskRev": "5",
                "goalVersion": "1",
                "reason": "operator takeover",
            },
        )
        task = service.get_task("task-1")
        self.assertEqual(task["phase"], "QUEUED")
        self.assertEqual(task["rev"], "5")
        self.assertIsNone(task["currentRunId"])
        self.assertIsNone(task["currentRunEpoch"])
        self.assertEqual(task["goalVersion"], "1")
        self.assertIsNone(task["latestHandoff"])
        self.assertEqual(task["latestControlCommand"]["commandId"], steer["commandId"])
        self.assertEqual(task["latestControlCommand"]["status"], "EXPIRED")
        run = _row(store, "SELECT * FROM runs WHERE run_id='run-1'")
        self.assertEqual(run["state"], "CLOSED")
        self.assertEqual(run["updated_at"], "2026-12-22T09:00:00Z")
        self.assertEqual(
            _row(
                store,
                "SELECT COUNT(*) AS n FROM leases WHERE task_id='task-1'",
            )["n"],
            0,
        )
        self.assertEqual(
            _row(store, "SELECT COUNT(*) AS n FROM runs")["n"],
            1,
        )
        self.assertEqual(
            _row(store, "SELECT COUNT(*) AS n FROM goal_versions")["n"],
            1,
        )

        old_start = _row(store, "SELECT * FROM commands WHERE command_id='cmd-1'")
        old_steer = _row(store, "SELECT * FROM commands WHERE command_id='cmd-2'")
        new_start = _row(store, "SELECT * FROM commands WHERE command_id='cmd-3'")
        self.assertEqual(old_start["status"], "APPLIED")
        self.assertEqual(old_steer["status"], "EXPIRED")
        self.assertIsNone(old_steer["takeover_from_run_id"])
        self.assertEqual(new_start["kind"], "START_RUN")
        self.assertEqual(new_start["status"], "PENDING")
        self.assertEqual(new_start["expected_phase"], "QUEUED")
        self.assertEqual(new_start["target_node_id"], "N3")
        self.assertEqual(new_start["capability_ref"], "K1")
        self.assertIsNone(new_start["run_id"])
        self.assertIsNone(new_start["epoch"])
        self.assertEqual(new_start["takeover_from_run_id"], "run-1")
        self.assertIsNone(new_start["approval_id"])
        self.assertNotEqual(new_start["payload_digest"], old_start["payload_digest"])

        events = _rows(store, "SELECT * FROM outbox ORDER BY outbox_id")
        event_types = [event["event_type"] for event in events]
        self.assertIn("CommandQueued", event_types)
        self.assertIn("TaskTakeoverRequested", event_types)
        self.assertIn("TaskPhaseChanged", event_types)
        self.assertNotIn("RunClosed", event_types)
        takeover_event = next(
            json.loads(event["payload_json"])
            for event in events
            if event["event_type"] == "TaskTakeoverRequested"
        )
        self.assertEqual(
            takeover_event,
            {
                "taskId": "task-1",
                "fromRunId": "run-1",
                "targetNodeId": "N3",
                "commandId": "cmd-3",
                "goalVersion": "1",
                "taskRev": 5,
                "reason": "operator takeover",
            },
        )
        queued_event = next(
            json.loads(event["payload_json"])
            for event in events
            if event["event_type"] == "CommandQueued"
            and json.loads(event["payload_json"]).get("claimId") is None
            and json.loads(event["payload_json"]).get("commandId") == "cmd-3"
        )
        self.assertEqual(queued_event["takeoverFromRunId"], "run-1")
        self.assertEqual(queued_event["goalVersion"], "1")
        phase_event = next(
            json.loads(event["payload_json"])
            for event in events
            if event["event_type"] == "TaskPhaseChanged"
            and json.loads(event["payload_json"]).get("rev") == 5
        )
        self.assertEqual(phase_event["fromPhase"], "HOLDING")
        self.assertEqual(phase_event["toPhase"], "QUEUED")

        # D2 / GET command expose takeoverFromRunId.
        page = service.pull_commands("N3", after_cursor="0")
        self.assertEqual(
            [
                (item["commandId"], item["kind"], item["takeoverFromRunId"])
                for item in page["commands"]
            ],
            [("cmd-3", "START_RUN", "run-1")],
        )
        self.assertEqual(
            page["commands"][0]["payloadDigest"],
            new_start["payload_digest"],
        )
        command_view = service.get_command("cmd-3")
        self.assertEqual(command_view["takeoverFromRunId"], "run-1")
        self.assertEqual(command_view["expectedPhase"], "QUEUED")
        self.assertEqual(command_view["targetNodeId"], "N3")
        self.assertIsNone(service.get_command("cmd-2")["takeoverFromRunId"])

        # Idempotent replay and changed-body KEY_REUSED; repeat in QUEUED is
        # rejected (phase is checked before stale rev for repeated attempt).
        replay = request_takeover(
            service,
            expected_task_rev=4,
            reason="operator takeover",
            idempotency_key="takeover-hold",
        )
        self.assertEqual(replay, result)
        with self.assertRaises(KeyReused):
            request_takeover(
                service,
                expected_task_rev=4,
                reason="different reason",
                idempotency_key="takeover-hold",
            )
        with self.assertRaises(Conflict) as repeat:
            request_takeover(
                service,
                expected_task_rev=5,
                reason="second takeover",
                idempotency_key="takeover-second",
            )
        self.assertEqual(repeat.exception.code, "INVALID_TASK_STATE")
        self.assertEqual(
            _row(
                store,
                "SELECT COUNT(*) AS n FROM commands WHERE task_id='task-1'",
            )["n"],
            3,
        )

        # Claiming the takeover START_RUN creates run-2 and its handoff from
        # the closed run-1.
        new_claim = service.claim_command(
            "cmd-3",
            node_id="N3",
            capability_ref="K1",
        )
        self.assertEqual((new_claim.run_id, new_claim.epoch), ("run-2", 2))
        self.assertEqual(service.get_command("cmd-3")["takeoverFromRunId"], "run-1")
        claimed_task = service.get_task("task-1")
        self.assertEqual(claimed_task["phase"], "PREPARING")
        self.assertEqual(claimed_task["currentRunId"], "run-2")
        handoff = claimed_task["latestHandoff"]
        self.assertIsNotNone(handoff)
        self.assertEqual(handoff["handoffId"], "handoff-1")
        self.assertEqual(handoff["fromRunId"], "run-1")
        self.assertEqual(handoff["toRunId"], "run-2")
        self.assertEqual(handoff["fromEpoch"], "1")
        self.assertEqual(handoff["toEpoch"], "2")
        self.assertEqual(handoff["fromGoalVersion"], "1")
        self.assertEqual(handoff["toGoalVersion"], "1")
        self.assertIsNone(handoff["priorWorkspaceRev"])
        self.assertEqual(handoff["priorApprovals"], [])
        self.assertEqual(handoff["unresolvedEffects"], [])
        self.assertEqual(service.get_run_handoff("run-2"), handoff)
        # Same-key replay still returns the original 202 after claim.
        self.assertEqual(
            request_takeover(
                service,
                expected_task_rev=4,
                reason="operator takeover",
                idempotency_key="takeover-hold",
            ),
            result,
        )

    def test_takeover_from_waiting_decision_supersedes_approval(self):
        store, service, _ = self.make_service()
        created, claim, approval, _ = waiting_decision_task(service)
        self.assertEqual(service.get_task("task-1")["phase"], "WAITING_DECISION")
        self.assertEqual(service.get_task("task-1")["rev"], "5")
        self.assertEqual(service.get_approval(approval["approvalId"])["state"], "PENDING")
        result = request_takeover(
            service,
            expected_task_rev=5,
            reason="takeover while waiting",
            idempotency_key="takeover-waiting",
        )
        self.assertEqual(result["phase"], "QUEUED")
        self.assertEqual(result["taskRev"], "6")
        self.assertEqual(result["goalVersion"], "1")
        self.assertEqual(result["commandId"], "cmd-2")
        superseded = service.get_approval(approval["approvalId"])
        self.assertEqual(superseded["state"], "SUPERSEDED")
        self.assertEqual(superseded["approvalRev"], "2")
        self.assertIsNone(superseded["choice"])
        self.assertFalse(superseded["executable"])
        self.assertEqual(
            _row(store, "SELECT state FROM runs WHERE run_id='run-1'")["state"],
            "CLOSED",
        )
        self.assertEqual(
            _row(store, "SELECT COUNT(*) AS n FROM leases")["n"],
            0,
        )
        events = _rows(store, "SELECT * FROM outbox ORDER BY outbox_id")
        superseded_events = [
            json.loads(event["payload_json"])
            for event in events
            if event["event_type"] == "ApprovalSuperseded"
        ]
        self.assertEqual(len(superseded_events), 1)
        self.assertEqual(
            superseded_events[0],
            {
                "approvalId": approval["approvalId"],
                "taskId": "task-1",
                "reason": "takeover while waiting",
            },
        )
        self.assertEqual(
            [
                (row["command_id"], row["status"], row["takeover_from_run_id"])
                for row in _rows(
                    store,
                    "SELECT * FROM commands ORDER BY rowid",
                )
            ],
            [
                ("cmd-1", "APPLIED", None),
                ("cmd-2", "PENDING", "run-1"),
            ],
        )
        # No goal version created; takeover keeps goal 1.
        self.assertEqual(
            _row(store, "SELECT COUNT(*) AS n FROM goal_versions")["n"],
            1,
        )

        service.claim_command(
            result["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        handoff = service.get_task("task-1")["latestHandoff"]
        self.assertEqual(handoff["fromRunId"], "run-1")
        self.assertEqual(handoff["toRunId"], "run-2")
        self.assertEqual(handoff["fromGoalVersion"], "1")
        self.assertEqual(handoff["toGoalVersion"], "1")
        self.assertEqual(handoff["priorWorkspaceRev"], "W0")
        self.assertIsNone(handoff["priorBundleId"])
        self.assertEqual(
            handoff["instructionRefs"],
            {
                "prior": p2_request()["goal"]["instructionRef"],
                "new": p2_request()["goal"]["instructionRef"],
            },
        )
        self.assertEqual(handoff["priorApprovalCount"], 1)
        self.assertEqual(
            [
                (item["kind"], item["state"], item["choice"])
                for item in handoff["priorApprovals"]
            ],
            [("CORRECTION", "SUPERSEDED", None)],
        )
        self.assertEqual(service.get_run_handoff("run-2"), handoff)

    def test_takeover_from_awaiting_acceptance_preserves_evidence_handoff(self):
        store, service, _ = self.make_service()
        created, claim, bundle, manifest_digest = awaiting_acceptance_task(
            service
        )
        self.assertEqual(service.get_task("task-1")["phase"], "AWAITING_ACCEPTANCE")
        self.assertEqual(service.get_task("task-1")["rev"], "5")
        self.assertEqual(service.get_approval(bundle["approvalId"])["state"], "PENDING")
        result = request_takeover(
            service,
            expected_task_rev=5,
            reason="takeover at acceptance",
            idempotency_key="takeover-awaiting",
        )
        self.assertEqual(result["phase"], "QUEUED")
        self.assertEqual(result["taskRev"], "6")
        self.assertEqual(result["goalVersion"], "1")
        self.assertEqual(result["commandId"], "cmd-2")
        final_approval = service.get_approval(bundle["approvalId"])
        self.assertEqual(final_approval["state"], "SUPERSEDED")
        self.assertEqual(final_approval["approvalRev"], "2")
        self.assertEqual(
            _row(store, "SELECT state FROM runs WHERE run_id='run-1'")["state"],
            "CLOSED",
        )
        self.assertEqual(
            _row(store, "SELECT COUNT(*) AS n FROM leases")["n"],
            0,
        )
        self.assertEqual(
            _row(store, "SELECT COUNT(*) AS n FROM runs")["n"],
            1,
        )
        service.claim_command(
            result["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        handoff = service.get_task("task-1")["latestHandoff"]
        self.assertEqual(handoff["fromRunId"], "run-1")
        self.assertEqual(handoff["toRunId"], "run-2")
        self.assertEqual(handoff["priorWorkspaceRev"], "W1")
        self.assertEqual(handoff["priorBundleId"], bundle["bundleId"])
        self.assertIs(handoff["priorBundleEligible"], True)
        self.assertEqual(handoff["assertions"]["total"], 9)
        self.assertEqual(handoff["assertions"]["PASS"], 9)
        self.assertEqual(
            handoff["priorApprovals"],
            [
                {
                    "approvalId": bundle["approvalId"],
                    "kind": "FINAL",
                    "state": "SUPERSEDED",
                    "choice": None,
                    "decisionRef": "bundle-1",
                    "approvalRev": "2",
                    "createdAt": "2026-12-22T09:00:00Z",
                    "updatedAt": "2026-12-22T09:00:00Z",
                }
            ],
        )
        self.assertEqual(handoff["priorManifests"]["count"], 1)
        self.assertEqual(
            handoff["priorManifests"]["digests"],
            [manifest_digest],
        )
        self.assertEqual(handoff["unresolvedEffects"], ["call:X1"])
        self.assertEqual(service.get_run_handoff("run-2"), handoff)

    def test_active_and_unsafe_phases_rejected_without_side_effects(self):
        # Active phases: PREPARING, CORRECTING, RUNNING.
        for phase in ("PREPARING", "CORRECTING", "RUNNING"):
            with self.subTest(phase=phase):
                store, service, _ = self.make_service()
                if phase == "PREPARING":
                    created = create_task(service)
                    claim = service.claim_command(
                        created.command_id,
                        node_id="N3",
                        capability_ref="K1",
                    )
                    expected_rev = 2
                elif phase == "CORRECTING":
                    created, claim, approval, _ = waiting_decision_task(service)
                    service.decide_approval(
                        approval_id=approval["approvalId"],
                        choice="CORRECT",
                        expected_task_rev=5,
                        expected_approval_rev=1,
                        bound_digest=approval["boundDigest"],
                        actor="actor:U7",
                        idempotency_key="takeover-correct",
                    )
                    expected_rev = 6
                else:
                    created, claim = running_task(service)
                    expected_rev = 3
                self.assertEqual(
                    service.get_task("task-1")["phase"],
                    phase,
                )
                before = {
                    "task": _row(store, "SELECT * FROM tasks WHERE task_id='task-1'"),
                    "run": _row(store, "SELECT * FROM runs WHERE run_id='run-1'"),
                    "lease": _row(store, "SELECT * FROM leases WHERE task_id='task-1'"),
                    "commands": _rows(store, "SELECT * FROM commands ORDER BY rowid"),
                }
                with self.assertRaises(Conflict) as raised:
                    request_takeover(
                        service,
                        expected_task_rev=expected_rev,
                        idempotency_key="takeover-active",
                    )
                self.assertEqual(raised.exception.code, "INVALID_TASK_STATE")
                self.assertEqual(raised.exception.status, 409)
                self.assertIn(
                    "cancel/stop before takeover",
                    raised.exception.message,
                )
                self.assertEqual(
                    {
                        "task": _row(store, "SELECT * FROM tasks WHERE task_id='task-1'"),
                        "run": _row(store, "SELECT * FROM runs WHERE run_id='run-1'"),
                        "lease": _row(store, "SELECT * FROM leases WHERE task_id='task-1'"),
                        "commands": _rows(store, "SELECT * FROM commands ORDER BY rowid"),
                    },
                    before,
                )

        # Unsafe non-active phases: QUEUED, STOPPING, CANCELLED, DONE, BLOCKED.
        for phase in ("QUEUED", "STOPPING", "CANCELLED", "DONE", "BLOCKED"):
            with self.subTest(phase=phase):
                store, service, _ = self.make_service()
                expected_rev = 1
                run_id = "run-1"
                if phase == "QUEUED":
                    create_task(service)
                    expected_rev = 1
                elif phase == "STOPPING":
                    created, claim = running_task(service)
                    service.request_command(
                        "task-1",
                        expected_task_rev=3,
                        run_id="run-1",
                        epoch=1,
                        kind="REQUEST_STOP",
                        reason="stop for state",
                        actor="actor:U7",
                        idempotency_key="stop-for-unsafe",
                    )
                    expected_rev = 4
                elif phase == "CANCELLED":
                    created, claim = running_task(service)
                    stop = service.request_command(
                        "task-1",
                        expected_task_rev=3,
                        run_id="run-1",
                        epoch=1,
                        kind="REQUEST_STOP",
                        reason="stop for cancel",
                        actor="actor:U7",
                        idempotency_key="stop-for-cancel",
                    )
                    service.claim_command(
                        stop["commandId"],
                        node_id="N3",
                        capability_ref="K1",
                        expected_epoch=1,
                    )
                    service.submit_receipt(
                        stop["commandId"],
                        run_id="run-1",
                        epoch=1,
                        receipt_seq="1",
                        status="APPLIED",
                    )
                    expected_rev = 5
                elif phase == "DONE":
                    created, claim, bundle, _ = awaiting_acceptance_task(
                        service,
                        with_evidence=False,
                    )
                    approval = service.get_approval(bundle["approvalId"])
                    service.decide_approval(
                        approval_id=bundle["approvalId"],
                        choice="ACCEPT",
                        expected_task_rev=5,
                        expected_approval_rev=1,
                        bound_digest=approval["boundDigest"],
                        actor="actor:U7",
                        idempotency_key="accept-for-done",
                    )
                    expected_rev = 6
                else:
                    created = create_task(service)
                    service.claim_command(
                        created.command_id,
                        node_id="N3",
                        capability_ref="K1",
                    )
                    service.submit_receipt(
                        created.command_id,
                        run_id="run-1",
                        epoch=1,
                        receipt_seq="1",
                        status="REJECTED",
                        reason="node rejected start",
                    )
                    expected_rev = 3
                self.assertEqual(service.get_task("task-1")["phase"], phase)
                with self.assertRaises(Conflict) as raised:
                    request_takeover(
                        service,
                        expected_task_rev=expected_rev,
                        run_id=run_id,
                        epoch=1,
                        idempotency_key="takeover-unsafe",
                    )
                self.assertEqual(raised.exception.code, "INVALID_TASK_STATE")
                self.assertEqual(raised.exception.status, 409)
                self.assertEqual(service.get_task("task-1")["phase"], phase)

    def test_validation_stale_errors_reason_bounds_and_no_side_effects(self):
        store, service, _ = self.make_service()
        created, claim, _ = holding_task(service)
        before = {
            "task": _row(store, "SELECT * FROM tasks WHERE task_id='task-1'"),
            "run": _row(store, "SELECT * FROM runs WHERE run_id='run-1'"),
            "lease": _row(store, "SELECT * FROM leases WHERE task_id='task-1'"),
            "commands": _rows(store, "SELECT * FROM commands ORDER BY rowid"),
        }
        cases = [
            (
                dict(expected_task_rev=3),
                Conflict,
                "REV_CONFLICT",
                409,
            ),
            (
                dict(expected_task_rev=4, run_id="run-other"),
                Conflict,
                "RUN_CONFLICT",
                409,
            ),
            (
                dict(expected_task_rev=4, epoch=2),
                Conflict,
                "EPOCH_STALE",
                412,
            ),
            (
                dict(expected_task_rev=0),
                ValidationError,
                "INVALID_REQUEST",
                400,
            ),
            (
                dict(expected_task_rev=4, reason=""),
                ValidationError,
                "INVALID_REQUEST",
                400,
            ),
            (
                dict(expected_task_rev=4, reason="   "),
                ValidationError,
                "INVALID_REQUEST",
                400,
            ),
            (
                dict(expected_task_rev=4, reason="bad\x00reason"),
                ValidationError,
                "INVALID_REQUEST",
                400,
            ),
            (
                dict(expected_task_rev=4, reason="x" * 1001),
                ValidationError,
                "INVALID_REQUEST",
                400,
            ),
            (
                dict(expected_task_rev=4, reason=5),
                ValidationError,
                "INVALID_REQUEST",
                400,
            ),
            (
                dict(expected_task_rev=4, epoch=-1),
                ValidationError,
                "INVALID_REQUEST",
                400,
            ),
            (
                dict(expected_task_rev=4, run_id=""),
                ValidationError,
                "INVALID_REQUEST",
                400,
            ),
        ]
        for index, (overrides, error_type, code, status) in enumerate(cases):
            with self.subTest(index=index, code=code):
                kwargs = {
                    "expected_task_rev": 4,
                    "run_id": "run-1",
                    "epoch": 1,
                    "reason": "operator takeover",
                    "actor": "actor:U7",
                    "idempotency_key": f"invalid-{index}",
                }
                kwargs.update(overrides)
                with self.assertRaises(error_type) as raised:
                    service.takeover_run("task-1", **kwargs)
                self.assertEqual(raised.exception.code, code)
                self.assertEqual(raised.exception.status, status)
        self.assertEqual(
            {
                "task": _row(store, "SELECT * FROM tasks WHERE task_id='task-1'"),
                "run": _row(store, "SELECT * FROM runs WHERE run_id='run-1'"),
                "lease": _row(store, "SELECT * FROM leases WHERE task_id='task-1'"),
                "commands": _rows(store, "SELECT * FROM commands ORDER BY rowid"),
            },
            before,
        )
        self.assertEqual(
            _row(
                store,
                "SELECT COUNT(*) AS n FROM idempotency_keys "
                "WHERE scope = 'P4:takeover_run'",
            )["n"],
            0,
        )

        # Boundary reason lengths: exactly 1000 trimmed chars accepted; outer
        # whitespace is trimmed; 1001 trimmed chars rejected.
        for raw, expected in (
            ("x" * 1000, "x" * 1000),
            ("  " + "y" * 1000 + "  ", "y" * 1000),
        ):
            with self.subTest(reason_length=len(expected)):
                inner_store, inner_service, _ = self.make_service()
                holding_task(inner_service)
                result = request_takeover(
                    inner_service,
                    expected_task_rev=4,
                    reason=raw,
                    idempotency_key="boundary-reason",
                )
                self.assertEqual(result["reason"], expected)
                self.assertEqual(len(result["reason"]), len(expected))
        _, trimmed_service, _ = self.make_service()
        holding_task(trimmed_service)
        with self.assertRaises(ValidationError):
            request_takeover(
                trimmed_service,
                expected_task_rev=4,
                reason="  " + "z" * 1001 + "  ",
                idempotency_key="too-long-trimmed",
            )

    def test_takeover_then_claim_handoff_and_repeat_after_claim(self):
        store, service, _ = self.make_service()
        created, claim = running_task(service)
        service.hold_task(
            "task-1",
            expected_rev=3,
            actor="actor:U7",
            idempotency_key="hold-for-claim",
        )
        result = request_takeover(
            service,
            expected_task_rev=4,
            reason="takeover then claim",
            idempotency_key="takeover-then-claim",
        )
        self.assertEqual(result["commandId"], "cmd-2")
        with self.assertRaises(NotFound) as inactive_endpoint:
            service.get_run_handoff("run-2")
        self.assertEqual(inactive_endpoint.exception.code, "NOT_FOUND")
        claim2 = service.claim_command(
            result["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        self.assertEqual((claim2.run_id, claim2.epoch), ("run-2", 2))
        task = service.get_task("task-1")
        self.assertEqual(task["currentRunId"], "run-2")
        self.assertEqual(task["latestHandoff"]["handoffId"], "handoff-1")
        self.assertEqual(task["latestHandoff"]["fromRunId"], "run-1")
        self.assertEqual(task["latestHandoff"]["toRunId"], "run-2")
        # After the new run is claimed, takeover is rejected (active phase),
        # while same-key replay still returns the cached 202.
        with self.assertRaises(Conflict) as active_again:
            request_takeover(
                service,
                expected_task_rev=6,
                reason="during new run",
                idempotency_key="takeover-new-key",
            )
        self.assertEqual(active_again.exception.code, "INVALID_TASK_STATE")
        self.assertIn(
            "cancel/stop before takeover",
            active_again.exception.message,
        )
        self.assertEqual(
            request_takeover(
                service,
                expected_task_rev=4,
                reason="takeover then claim",
                idempotency_key="takeover-then-claim",
            ),
            result,
        )
        # One takeover START_RUN only; old START_RUN remains APPLIED; run-2
        # has lease and run-1 stays CLOSED.
        self.assertEqual(
            [
                (row["command_id"], row["status"], row["takeover_from_run_id"])
                for row in _rows(
                    store,
                    "SELECT * FROM commands ORDER BY rowid",
                )
            ],
            [
                ("cmd-1", "APPLIED", None),
                ("cmd-2", "ACCEPTED", "run-1"),
            ],
        )
        self.assertEqual(
            [
                (row["run_id"], row["state"], row["epoch"])
                for row in _rows(
                    store,
                    "SELECT * FROM runs ORDER BY epoch",
                )
            ],
            [
                ("run-1", "CLOSED", 1),
                ("run-2", "STARTING", 2),
            ],
        )
        lease = _row(store, "SELECT * FROM leases WHERE task_id='task-1'")
        self.assertEqual((lease["run_id"], lease["epoch"]), ("run-2", 2))


class TakeoverApiAuthTests(unittest.TestCase):
    def _build_holding(
        self,
        app,
        service,
        *,
        headers: dict[str, str],
        actor: str = "actor:U7",
        authorized_projects: frozenset[str] | None = frozenset({"P9"}),
        project_id: str = "P9",
    ) -> tuple[str, str]:
        request = p2_request()
        request["projectId"] = project_id
        status, created = app.handle(
            "POST",
            "/v1/tasks",
            {**headers, "Idempotency-Key": "takeover-api-task"},
            json.dumps(request).encode("utf-8"),
        )
        self.assertEqual(status, 201, created)
        task_id = created["taskId"]
        claim = service.claim_command(
            created["commandId"],
            node_id="N3",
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
            idempotency_key="takeover-api-hold",
        )
        return task_id, claim.run_id

    def _takeover_body(self, **overrides):
        body = {
            "expectedTaskRev": "4",
            "runId": "run-1",
            "epoch": "1",
            "reason": "web takeover",
        }
        body.update(overrides)
        return body

    def test_api_node_headers_rejected_and_unscoped_actor_creator(self):
        store, service, _ = make_service()
        self.addCleanup(store.close)
        holding_task(service)
        app = CoordinatorApp(service)
        status, error = app.handle(
            "POST",
            "/v1/tasks/task-1/takeover",
            {"X-Actor": "actor:U7", "Idempotency-Key": "tk-node-1"},
            json.dumps(self._takeover_body()).encode(),
        )
        self.assertEqual(status, 202, error)

        # Fresh tasks for rejection checks (default X-Actor user auth).
        for headers in (
            {"X-Actor": "actor:U8", "Idempotency-Key": "tk-other"},
            {"Idempotency-Key": "tk-missing-actor"},
            {
                "X-Actor": "actor:U7",
                "X-Node-Id": "N3",
                "Idempotency-Key": "tk-node-id",
            },
            {
                "X-Actor": "actor:U7",
                "X-Node-Token": "node-secret",
                "Idempotency-Key": "tk-node-token",
            },
            {
                "X-Actor": "actor:U7",
                "Idempotency-Key": "tk-extra-target",
                "X-Node-Id": "N4",
            },
        ):
            with self.subTest(headers=headers):
                store2, service2, _ = make_service()
                self.addCleanup(store2.close)
                holding_task(service2)
                app2 = CoordinatorApp(service2)
                body = self._takeover_body()
                if headers.get("Idempotency-Key") == "tk-other":
                    expected = 403
                elif headers.get("Idempotency-Key") == "tk-missing-actor":
                    expected = 401
                else:
                    expected = 403
                status, _ = app2.handle(
                    "POST",
                    "/v1/tasks/task-1/takeover",
                    headers,
                    json.dumps(body).encode(),
                )
                self.assertEqual(status, expected)
                self.assertEqual(
                    service2.get_task("task-1")["phase"],
                    "HOLDING",
                )

        # Unknown body field rejected; an unknown target now surfaces as
        # TARGET_NODE_UNAVAILABLE (task-77 cross-node extension).
        store3, service3, _ = make_service()
        self.addCleanup(store3.close)
        holding_task(service3)
        app3 = CoordinatorApp(service3)
        status, error = app3.handle(
            "POST",
            "/v1/tasks/task-1/takeover",
            {"X-Actor": "actor:U7", "Idempotency-Key": "tk-target"},
            json.dumps(
                {**self._takeover_body(), "targetNodeId": "N4"}
            ).encode(),
        )
        self.assertEqual(status, 409)
        self.assertEqual(error["code"], "TARGET_NODE_UNAVAILABLE")
        status, error = app3.handle(
            "POST",
            "/v1/tasks/task-1/takeover",
            {"X-Actor": "actor:U7", "Idempotency-Key": "tk-unknown-field"},
            json.dumps(
                {**self._takeover_body(), "nodeId": "N4"}
            ).encode(),
        )
        self.assertEqual(status, 400)
        self.assertEqual(error["code"], "INVALID_REQUEST")
        self.assertEqual(service3.get_task("task-1")["phase"], "HOLDING")

    def test_f25_creator_only_project_claims_device_and_node_tokens(self):
        # Project claims + per-node tokens.
        store, service, _ = make_service(enforce_device_scope=True)
        self.addCleanup(store.close)
        app = CoordinatorApp(
            service,
            actor_resolver=trusted_header_actor_resolver(),
            node_token_map={"N3": "tok-n3", "N4": "tok-n4"},
        )
        claims = {
            "X-Authenticated-Subject": "actor:U7",
            "X-Authenticated-Projects": "P9",
        }
        task_id, run_id = self._build_holding(
            app,
            service,
            headers=claims,
            authorized_projects=frozenset({"P9"}),
        )
        body = self._takeover_body(expectedTaskRev="4", runId=run_id)
        denials = [
            (
                {
                    **claims,
                    "X-Authenticated-Projects": "P10",
                    "Idempotency-Key": "tk-foreign-project",
                },
                403,
            ),
            (
                {
                    "X-Authenticated-Subject": "actor:U8",
                    "X-Authenticated-Projects": "P9",
                    "Idempotency-Key": "tk-other-user",
                },
                403,
            ),
            (
                {"Idempotency-Key": "tk-no-auth"},
                401,
            ),
            (
                {
                    **claims,
                    "X-Node-Id": "N3",
                    "X-Node-Token": "tok-n3",
                    "Idempotency-Key": "tk-node-both",
                },
                403,
            ),
            (
                {
                    **claims,
                    "X-Node-Id": "N3",
                    "Idempotency-Key": "tk-node-id",
                },
                403,
            ),
            (
                {
                    **claims,
                    "X-Node-Token": "tok-n3",
                    "Idempotency-Key": "tk-node-token",
                },
                403,
            ),
            (
                {
                    **claims,
                    "X-Node-Id": "N3",
                    "X-Node-Token": "tok-n4",
                    "Idempotency-Key": "tk-foreign-node",
                },
                403,
            ),
            (
                {
                    "X-Node-Id": "N3",
                    "X-Node-Token": "tok-n3",
                    "Idempotency-Key": "tk-node-only",
                },
                403,
            ),
        ]
        for headers, expected in denials:
            with self.subTest(headers=headers):
                status, error = app.handle(
                    "POST",
                    f"/v1/tasks/{task_id}/takeover",
                    headers,
                    json.dumps(body).encode(),
                )
                self.assertEqual(status, expected, error)
                if expected == 403 and (
                    "X-Node-Id" in headers or "X-Node-Token" in headers
                ):
                    self.assertEqual(error["code"], "NODE_FORBIDDEN")
                self.assertEqual(
                    service.get_task(task_id, principal=Principal("actor:U7", frozenset({"P9"})))["phase"],
                    "HOLDING",
                )

        # Creator succeeds; API accepts integer wire values as well.
        status, result = app.handle(
            "POST",
            f"/v1/tasks/{task_id}/takeover",
            {**claims, "Idempotency-Key": "tk-creator"},
            json.dumps(
                {
                    "expectedTaskRev": 4,
                    "runId": run_id,
                    "epoch": 1,
                    "reason": "claimed takeover",
                }
            ).encode(),
        )
        self.assertEqual(status, 202, result)
        self.assertEqual(result["phase"], "QUEUED")
        self.assertEqual(result["taskRev"], "5")
        self.assertEqual(result["fromRunId"], run_id)
        self.assertEqual(result["targetNodeId"], "N3")
        self.assertEqual(result["reason"], "claimed takeover")

        # Device-binding creator path (no project claims header).
        store2, service2, _ = make_service(enforce_device_scope=True)
        self.addCleanup(store2.close)
        pairing = service2.create_pairing(
            project_id="P9",
            desktop_identity="desktop-takeover",
            expires_in="10m",
            idempotency_key="tk-pairing",
        )
        service2.confirm_pairing(
            pairing["pairingId"],
            ticket=pairing["ticket"],
            mobile_identity="actor:U7",
            confirmation={"scope": {"projectId": "P9"}},
            idempotency_key="tk-confirm",
        )
        app2 = CoordinatorApp(
            service2,
            actor_resolver=trusted_header_actor_resolver(),
        )
        task2, run2 = self._build_holding(
            app2,
            service2,
            headers={"X-Authenticated-Subject": "actor:U7"},
            authorized_projects=None,
        )
        body2 = self._takeover_body(expectedTaskRev="4", runId=run2)
        for headers, expected in (
            (
                {"X-Authenticated-Subject": "actor:U8", "Idempotency-Key": "tk-dev-other"},
                403,
            ),
            ({"Idempotency-Key": "tk-dev-noauth"}, 401),
            (
                {
                    "X-Authenticated-Subject": "actor:U7",
                    "X-Node-Id": "N3",
                    "Idempotency-Key": "tk-dev-node",
                },
                403,
            ),
        ):
            with self.subTest(device_headers=headers):
                status, _ = app2.handle(
                    "POST",
                    f"/v1/tasks/{task2}/takeover",
                    headers,
                    json.dumps(body2).encode(),
                )
                self.assertEqual(status, expected)
        status, result2 = app2.handle(
            "POST",
            f"/v1/tasks/{task2}/takeover",
            {
                "X-Authenticated-Subject": "actor:U7",
                "Idempotency-Key": "tk-dev-creator",
            },
            json.dumps(body2).encode(),
        )
        self.assertEqual(status, 202, result2)
        self.assertEqual(result2["taskRev"], "5")

        # Unscoped service still enforces F25 creator + principal claims.
        store3, service3, _ = make_service()
        self.addCleanup(store3.close)
        holding_task(service3)
        with self.assertRaises(Forbidden):
            service3.takeover_run(
                "task-1",
                expected_task_rev=4,
                run_id="run-1",
                epoch=1,
                reason="foreign principal",
                principal=Principal("actor:U7", frozenset({"P10"})),
                idempotency_key="tk-unscoped-foreign",
            )
        with self.assertRaises(Forbidden):
            request_takeover(
                service3,
                expected_task_rev=4,
                actor="actor:U8",
                idempotency_key="tk-unscoped-other",
            )
        with self.assertRaises(ServiceError) as missing:
            service3.takeover_run(
                "task-1",
                expected_task_rev=4,
                run_id="run-1",
                epoch=1,
                reason="missing actor",
                idempotency_key="tk-unscoped-missing",
            )
        self.assertEqual(missing.exception.code, "UNAUTHENTICATED")
        self.assertEqual(missing.exception.status, 401)


class TakeoverAuditTests(unittest.TestCase):
    def test_audit_export_includes_takeover_command_and_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "coordinator.sqlite"
            store = SqliteStore(str(db_path))
            clock = FakeClock()
            service = TaskService(
                store,
                clock=clock,
                ids=SequenceIdGenerator(),
            )
            created, claim, approval, _ = waiting_decision_task(service)
            result = request_takeover(
                service,
                expected_task_rev=5,
                reason="audit takeover",
                idempotency_key="tk-audit",
            )
            store.close()

            bundle = export_audit_bundle(str(db_path))
            self.assertTrue(verify_bundle_digest(bundle))
            self.assertEqual(
                bundle["bundleDigest"],
                compute_bundle_digest(bundle),
            )
            task_bundle = bundle["tasks"][0]
            self.assertEqual(task_bundle["task"]["phase"], "QUEUED")
            self.assertEqual(task_bundle["task"]["rev"], "6")
            self.assertIsNone(task_bundle["task"]["currentRunId"])
            self.assertIsNone(task_bundle["task"]["latestHandoff"])
            runs = {
                row["runId"]: row for row in task_bundle["runs"]
            }
            self.assertEqual(runs["run-1"]["state"], "CLOSED")
            commands = {
                row["commandId"]: row for row in task_bundle["commands"]
            }
            self.assertIsNone(commands["cmd-1"]["takeoverFromRunId"])
            self.assertEqual(
                commands[result["commandId"]]["takeoverFromRunId"],
                "run-1",
            )
            self.assertEqual(
                commands[result["commandId"]]["kind"],
                "START_RUN",
            )
            self.assertEqual(
                commands[result["commandId"]]["status"],
                "PENDING",
            )
            self.assertEqual(
                commands[result["commandId"]]["expectedPhase"],
                "QUEUED",
            )
            events = [
                item for item in task_bundle["taskEvents"]
            ]
            takeover_events = [
                item
                for item in events
                if item["eventType"] == "TaskTakeoverRequested"
            ]
            self.assertEqual(len(takeover_events), 1)
            takeover_payload = takeover_events[0]["payload"]
            self.assertEqual(takeover_payload["fromRunId"], "run-1")
            self.assertEqual(takeover_payload["targetNodeId"], "N3")
            self.assertEqual(
                takeover_payload["commandId"],
                result["commandId"],
            )
            self.assertEqual(takeover_payload["reason"], "audit takeover")
            queued = [
                item["payload"]
                for item in events
                if item["eventType"] == "CommandQueued"
                and item["payload"].get("commandId") == result["commandId"]
            ]
            self.assertEqual(len(queued), 1)
            self.assertEqual(queued[0]["takeoverFromRunId"], "run-1")
            self.assertEqual(
                [
                    item["payload"]["approvalId"]
                    for item in events
                    if item["eventType"] == "ApprovalSuperseded"
                ],
                [approval["approvalId"]],
            )
            self.assertNotIn(
                "RunClosed",
                [item["eventType"] for item in events],
            )
            self.assertEqual(
                bundle["manifest"]["counts"]["commands"],
                2,
            )
            # The takeover's TaskTakeoverRequested event is time-filterable.
            excluded = export_audit_bundle(
                str(db_path),
                task_ids="task-1",
                since="2026-12-22T09:01:00Z",
            )
            self.assertEqual(
                [
                    item
                    for item in excluded["tasks"][0]["taskEvents"]
                    if item["eventType"] == "TaskTakeoverRequested"
                ],
                [],
            )


if __name__ == "__main__":
    unittest.main()
