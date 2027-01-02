import json
import threading
import time
import unittest

from services.coordinator.service import (
    Conflict,
    Expired,
    Forbidden,
    KeyReused,
    NotFound,
    Principal,
    ServiceError,
    TaskAlreadyExists,
    Unsupported,
    ValidationError,
)
from services.coordinator.identity import parse_project_claims_header
from services.coordinator.tests.helpers import (
    assertion_result,
    context_manifest,
    correction_bound_facts,
    create_task,
    final_bound_facts,
    goal_with_acceptance_refs,
    hold_for_decision,
    make_service,
    p2_request,
    run_event,
)
from node.core.application.context import manifest_digest as node_manifest_digest


class TaskServiceTests(unittest.TestCase):
    def make_service(self, **kwargs):
        store, service, clock = make_service(**kwargs)
        self.addCleanup(store.close)
        return store, service, clock

    def test_create_task_is_transactional_and_readable(self):
        store, service, _ = self.make_service()
        result = create_task(service)

        self.assertEqual(result.task_id, "task-1")
        self.assertEqual(result.goal_version, "1")
        self.assertEqual(result.task_rev, "1")
        self.assertEqual(result.phase, "QUEUED")
        self.assertEqual(result.command_id, "cmd-1")

        task = service.get_task("task-1")
        self.assertEqual(task["phase"], "QUEUED")
        self.assertEqual(task["rev"], "1")
        self.assertEqual(task["goal"]["acceptanceRefs"][0], "AC01")

        command = service.get_command("cmd-1")
        self.assertEqual(command["kind"], "START_RUN")
        self.assertEqual(command["status"], "PENDING")
        self.assertEqual(command["targetNodeId"], "N3")

        counts = {
            table: store.query_one(f"SELECT COUNT(*) AS n FROM {table}")["n"]
            for table in ("tasks", "goal_versions", "commands", "outbox", "idempotency_keys")
        }
        self.assertEqual(
            counts,
            {
                "tasks": 1,
                "goal_versions": 1,
                "commands": 1,
                "outbox": 2,
                "idempotency_keys": 1,
            },
        )

    def test_same_idempotency_key_replays(self):
        store, service, _ = self.make_service()
        first = create_task(service)
        second = create_task(service)
        self.assertEqual(first, second)
        self.assertEqual(store.query_one("SELECT COUNT(*) AS n FROM tasks")["n"], 1)
        self.assertEqual(store.query_one("SELECT COUNT(*) AS n FROM commands")["n"], 1)
        self.assertEqual(store.query_one("SELECT COUNT(*) AS n FROM outbox")["n"], 2)

    def test_same_idempotency_key_different_payload_is_reused(self):
        store, service, _ = self.make_service()
        create_task(service)
        with self.assertRaises(KeyReused):
            create_task(service, sop_ref="another-sop@1")
        self.assertEqual(store.query_one("SELECT COUNT(*) AS n FROM tasks")["n"], 1)

    def test_duplicate_client_task_id_with_new_key_is_rejected(self):
        store, service, _ = self.make_service()
        create_task(service)
        with self.assertRaises(TaskAlreadyExists):
            create_task(service, idempotency_key="mobile-draft-82")
        self.assertEqual(store.query_one("SELECT COUNT(*) AS n FROM tasks")["n"], 1)

    def test_missing_goal_field_does_not_create_rows(self):
        store, service, _ = self.make_service()
        goal = p2_request()["goal"]
        del goal["instructionRef"]
        with self.assertRaises(ValidationError):
            create_task(service, goal=goal)
        for table in ("tasks", "goal_versions", "commands", "outbox", "idempotency_keys"):
            self.assertEqual(
                store.query_one(f"SELECT COUNT(*) AS n FROM {table}")["n"],
                0,
                table,
            )

    def test_claim_creates_one_run_and_lease(self):
        store, service, clock = self.make_service()
        created = create_task(service)
        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )

        self.assertEqual(claimed.run_id, "run-1")
        self.assertEqual(claimed.epoch, 1)
        self.assertEqual(claimed.holder, "N3")
        self.assertEqual(claimed.expires_at, clock.current.replace(second=45))

        task = service.get_task(created.task_id)
        self.assertEqual(task["phase"], "PREPARING")
        self.assertEqual(task["rev"], "2")
        self.assertEqual(task["currentRunId"], "run-1")

        command = service.get_command(created.command_id)
        self.assertEqual(command["status"], "ACCEPTED")
        self.assertEqual(command["runId"], "run-1")
        self.assertEqual(command["epoch"], "1")

        run = store.query_one("SELECT * FROM runs WHERE run_id = 'run-1'")
        self.assertEqual(run["state"], "STARTING")
        lease = store.query_one("SELECT * FROM leases WHERE task_id = 'task-1'")
        self.assertEqual(lease["holder"], "N3")
        self.assertEqual(lease["epoch"], 1)

    def test_claim_is_idempotent_for_same_node(self):
        store, service, _ = self.make_service()
        created = create_task(service)
        first = service.claim_command(created.command_id, node_id="N3", capability_ref="K1")
        second = service.claim_command(created.command_id, node_id="N3", capability_ref="K1")
        self.assertEqual(first, second)
        self.assertEqual(store.query_one("SELECT COUNT(*) AS n FROM runs")["n"], 1)

    def test_claim_rejects_wrong_node_and_capability(self):
        store, service, _ = self.make_service()
        created = create_task(service)
        with self.assertRaises(Conflict):
            service.claim_command(created.command_id, node_id="N4", capability_ref="K1")
        with self.assertRaises(Conflict) as context:
            service.claim_command(created.command_id, node_id="N3", capability_ref="K2")
        self.assertEqual(context.exception.status, 412)
        self.assertEqual(store.query_one("SELECT COUNT(*) AS n FROM runs")["n"], 0)

    def test_receipt_applied_advances_task_to_running(self):
        store, service, _ = self.make_service()
        created = create_task(service)
        claimed = service.claim_command(created.command_id, node_id="N3", capability_ref="K1")
        result = service.submit_receipt(
            created.command_id,
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
            native_ref="thread-1",
        )
        self.assertEqual(result.task_phase, "RUNNING")
        self.assertEqual(result.task_rev, "3")
        self.assertEqual(result.command_status, "APPLIED")

        task = service.get_task(created.task_id)
        self.assertEqual(task["phase"], "RUNNING")
        self.assertEqual(task["rev"], "3")
        run = store.query_one("SELECT * FROM runs WHERE run_id = 'run-1'")
        self.assertEqual(run["state"], "ACTIVE")
        self.assertEqual(run["native_ref"], "thread-1")

    def test_duplicate_applied_receipt_is_idempotent(self):
        store, service, _ = self.make_service()
        created = create_task(service)
        claimed = service.claim_command(created.command_id, node_id="N3", capability_ref="K1")
        first = service.submit_receipt(
            created.command_id,
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        second = service.submit_receipt(
            created.command_id,
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        self.assertEqual(first, second)
        self.assertEqual(service.get_task(created.task_id)["rev"], "3")

    def test_rejected_receipt_blocks_task(self):
        store, service, _ = self.make_service()
        created = create_task(service)
        claimed = service.claim_command(created.command_id, node_id="N3", capability_ref="K1")
        result = service.submit_receipt(
            created.command_id,
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="REJECTED",
            reason="node rejected start",
        )
        self.assertEqual(result.task_phase, "BLOCKED")
        self.assertEqual(result.task_rev, "3")
        self.assertEqual(result.command_status, "REJECTED")

    def test_receipt_binding_mismatch_is_rejected(self):
        store, service, _ = self.make_service()
        created = create_task(service)
        claimed = service.claim_command(created.command_id, node_id="N3", capability_ref="K1")
        with self.assertRaises(Conflict):
            service.submit_receipt(
                created.command_id,
                run_id=claimed.run_id,
                epoch=claimed.epoch + 1,
                receipt_seq="1",
                status="APPLIED",
            )
        self.assertEqual(service.get_task(created.task_id)["rev"], "2")

    def _open_correction_approval(self, service, clock):
        created = create_task(service)
        run_id, _ = hold_for_decision(service, created)
        expires_at = "2026-12-22T09:15:00Z"
        approval = service.open_approval(
            run_id=run_id,
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(run_id, expires_at=expires_at),
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key="approval-open-1",
        )
        return created, run_id, approval

    def test_correction_approval_open_read_and_decide(self):
        store, service, clock = self.make_service()
        created, run_id, approval = self._open_correction_approval(service, clock)

        self.assertEqual(approval["approvalId"], "approval-1")
        self.assertEqual(approval["state"], "PENDING")
        self.assertEqual(approval["taskRev"], "5")
        self.assertEqual(approval["approvalRev"], "1")
        self.assertTrue(approval["executable"])
        self.assertEqual(approval["remainingSeconds"], 900)
        task = service.get_task(created.task_id)
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["rev"], "5")

        decision = service.decide_approval(
            approval_id=approval["approvalId"],
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            reason="keep the original scope",
            idempotency_key="decision-1",
        )
        self.assertEqual(decision["taskPhase"], "CORRECTING")
        self.assertEqual(decision["taskRev"], "6")
        self.assertEqual(decision["approvalRev"], "2")
        self.assertEqual(decision["approvalState"], "DECIDED")
        self.assertEqual(decision["commandId"], "cmd-2")
        self.assertIn("decisionId", decision)

        after = service.get_approval(approval["approvalId"])
        self.assertEqual(after["state"], "DECIDED")
        self.assertEqual(after["approvalRev"], "2")
        self.assertEqual(after["taskRev"], "6")
        self.assertEqual(after["actor"], "actor:U7")
        self.assertEqual(after["choice"], "CORRECT")
        self.assertFalse(after["executable"])

        command = service.get_command("cmd-2")
        self.assertEqual(command["kind"], "CORRECT")
        self.assertEqual(command["status"], "PENDING")
        self.assertEqual(command["runId"], run_id)
        self.assertEqual(command["targetNodeId"], "N3")

    def test_approval_idempotency_and_reuse(self):
        store, service, clock = self.make_service()
        created, run_id, approval = self._open_correction_approval(service, clock)
        again = service.open_approval(
            run_id=run_id,
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(
                run_id,
                expires_at="2026-12-22T09:15:00Z",
            ),
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at="2026-12-22T09:15:00Z",
            idempotency_key="approval-open-1",
        )
        self.assertEqual(approval, again)

        changed = correction_bound_facts(
            run_id,
            expires_at="2026-12-22T09:15:00Z",
        )
        changed["workspaceRev"] = "W0b"
        with self.assertRaises(KeyReused):
            service.open_approval(
                run_id=run_id,
                kind="CORRECTION",
                decision_ref="D1",
                expected_task_rev=4,
                bound_facts=changed,
                choices=["CORRECT"],
                expires_at="2026-12-22T09:15:00Z",
                idempotency_key="approval-open-1",
            )

        first = service.decide_approval(
            approval_id=approval["approvalId"],
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="decision-1",
        )
        second = service.decide_approval(
            approval_id=approval["approvalId"],
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="decision-1",
        )
        self.assertEqual(first, second)
        self.assertEqual(service.get_task(created.task_id)["rev"], "6")

    def test_replan_decision_queues_unbound_request_replan_command(self):
        store, service, clock = self.make_service()
        created, run_id, approval = self._open_correction_approval(service, clock)
        decision = service.decide_approval(
            approval_id=approval["approvalId"],
            choice="REPLAN",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            reason="need a new plan",
            idempotency_key="decision-replan-1",
        )
        self.assertEqual(decision["choice"], "REPLAN")
        self.assertEqual(decision["taskPhase"], "WAITING_DECISION")
        self.assertEqual(decision["taskRev"], "6")
        self.assertEqual(decision["approvalRev"], "2")
        self.assertEqual(decision["approvalState"], "DECIDED")
        self.assertEqual(decision["commandId"], "cmd-2")

        task = service.get_task(created.task_id)
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["rev"], "6")
        self.assertEqual(task["goalVersion"], "1")
        self.assertEqual(task["currentRunId"], run_id)
        after = service.get_approval(approval["approvalId"])
        self.assertEqual(after["state"], "DECIDED")
        self.assertEqual(after["choice"], "REPLAN")
        self.assertEqual(after["actor"], "actor:U7")
        self.assertEqual(after["approvalRev"], "2")
        self.assertEqual(after["taskRev"], "6")
        self.assertFalse(after["executable"])

        command = service.get_command("cmd-2")
        self.assertEqual(command["kind"], "REQUEST_REPLAN")
        self.assertEqual(command["status"], "PENDING")
        self.assertEqual(command["expectedPhase"], "WAITING_DECISION")
        self.assertEqual(command["runId"], run_id)
        self.assertEqual(command["epoch"], "1")
        self.assertEqual(command["targetNodeId"], "N3")
        self.assertIsNone(command["claimedBy"])
        self.assertIsNone(command["nativeReceipt"])

        row = store.query_one(
            "SELECT * FROM commands WHERE command_id = 'cmd-2'"
        )
        self.assertIsNone(row["approval_id"])
        self.assertIsNone(row["consumed_at"])
        self.assertIsNone(row["consumption_id"])
        self.assertEqual(row["capability_ref"], "K1")
        self.assertTrue(row["payload_digest"])
        run = store.query_one("SELECT * FROM runs WHERE run_id = ?", (run_id,))
        self.assertEqual(run["state"], "ACTIVE")

        queued = [
            json.loads(event["payload_json"])
            for event in store.query_all(
                "SELECT * FROM outbox WHERE event_type = 'CommandQueued' "
                "ORDER BY outbox_id"
            )
        ]
        self.assertEqual(len(queued), 2)
        self.assertEqual(queued[-1]["commandId"], "cmd-2")
        self.assertEqual(queued[-1]["kind"], "REQUEST_REPLAN")
        self.assertEqual(queued[-1]["runId"], run_id)
        self.assertEqual(queued[-1]["epoch"], 1)
        self.assertEqual(queued[-1]["targetNodeId"], "N3")
        decided = json.loads(
            store.query_one(
                "SELECT payload_json FROM outbox "
                "WHERE event_type = 'ApprovalDecided'"
            )["payload_json"]
        )
        self.assertEqual(decided["choice"], "REPLAN")
        self.assertEqual(decided["commandId"], "cmd-2")

        # The control command is not approval-bound and must not be consumed.
        with self.assertRaises(Conflict) as consume_error:
            service.consume_command(
                "cmd-2",
                run_id=run_id,
                epoch=1,
                observed_workspace_rev="W0",
                bound_digest=approval["boundDigest"],
                capability_ref="K1",
                idempotency_key="consume-replan",
            )
        self.assertEqual(consume_error.exception.code, "COMMAND_NOT_AUTHORIZED")

        replay = service.decide_approval(
            approval_id=approval["approvalId"],
            choice="REPLAN",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            reason="need a new plan",
            idempotency_key="decision-replan-1",
        )
        self.assertEqual(replay, decision)
        self.assertEqual(
            store.query_one("SELECT COUNT(*) AS n FROM commands")["n"],
            2,
        )
        self.assertEqual(
            store.query_one(
                "SELECT COUNT(*) AS n FROM outbox "
                "WHERE event_type = 'CommandQueued'"
            )["n"],
            2,
        )
        self.assertEqual(service.get_task(created.task_id)["rev"], "6")
        self.assertEqual(
            service.get_approval(approval["approvalId"])["approvalRev"],
            "2",
        )
        with self.assertRaises(KeyReused):
            service.decide_approval(
                approval_id=approval["approvalId"],
                choice="REPLAN",
                expected_task_rev=5,
                expected_approval_rev=1,
                bound_digest=approval["boundDigest"],
                actor="actor:U7",
                reason="different reason",
                idempotency_key="decision-replan-1",
            )
        with self.assertRaises(Conflict) as final:
            service.decide_approval(
                approval_id=approval["approvalId"],
                choice="REPLAN",
                expected_task_rev=5,
                expected_approval_rev=1,
                bound_digest=approval["boundDigest"],
                actor="actor:U7",
                reason="need a new plan",
                idempotency_key="decision-replan-2",
            )
        self.assertEqual(final.exception.code, "APPROVAL_FINAL")
        self.assertEqual(
            store.query_one(
                "SELECT COUNT(*) AS n FROM commands "
                "WHERE kind = 'REQUEST_REPLAN'"
            )["n"],
            1,
        )

    def test_replan_decision_then_node_control_and_p3_starts_next_run(self):
        store, service, clock = self.make_service()
        created, run_id, approval = self._open_correction_approval(service, clock)
        decision = service.decide_approval(
            approval_id=approval["approvalId"],
            choice="REPLAN",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            reason="need a new plan",
            idempotency_key="decision-replan-1",
        )
        command_id = decision["commandId"]

        page = service.pull_commands("N3", after_cursor="0")
        self.assertEqual(
            [command["commandId"] for command in page["commands"]],
            [command_id],
        )
        self.assertEqual(page["commands"][0]["kind"], "REQUEST_REPLAN")
        claimed = service.claim_command(
            command_id,
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        self.assertEqual((claimed.run_id, claimed.epoch), (run_id, 1))
        receipt = service.submit_receipt(
            command_id,
            run_id=run_id,
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
            reason=(
                "replan acknowledged; no active turn; old plan lease "
                "released; awaiting revised goal"
            ),
        )
        self.assertEqual(receipt.task_phase, "WAITING_DECISION")
        self.assertEqual(receipt.task_rev, "6")
        self.assertEqual(receipt.command_status, "APPLIED")
        command = service.get_command(command_id)
        self.assertEqual(command["status"], "APPLIED")
        self.assertIsNone(command["nativeReceipt"]["nativeRef"])
        task = service.get_task(created.task_id)
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["currentRunId"], run_id)
        # The node clears its local lease on APPLIED; the coordinator keeps
        # the old run authoritative until P3 closes it and re-binds the lease.
        lease_before_p3 = store.query_one(
            "SELECT * FROM leases WHERE task_id = ?",
            (created.task_id,),
        )
        self.assertEqual(
            (lease_before_p3["run_id"], lease_before_p3["epoch"]),
            (run_id, 1),
        )

        goal = p2_request()["goal"]
        goal["instructionRef"] = "user-message:T42:instruction-v2"
        revision = service.revise_goal(
            created.task_id,
            expected_task_rev=6,
            parent_goal_version="1",
            goal=goal,
            reason="revised goal after replan",
            actor="actor:U7",
            idempotency_key="goal-revise-after-replan",
        )
        self.assertEqual(revision["goalVersion"], "2")
        self.assertEqual(revision["phase"], "QUEUED")
        self.assertEqual(revision["taskRev"], "7")
        self.assertEqual(revision["commandId"], "cmd-3")
        task = service.get_task(created.task_id)
        self.assertEqual(task["phase"], "QUEUED")
        self.assertEqual(task["goalVersion"], "2")
        self.assertIsNone(task["currentRunId"])

        old_run = store.query_one("SELECT * FROM runs WHERE run_id = ?", (run_id,))
        self.assertEqual(old_run["state"], "CLOSED")
        lease = store.query_one(
            "SELECT * FROM leases WHERE task_id = ?",
            (created.task_id,),
        )
        self.assertEqual(lease["expires_at"], "2026-12-22T09:00:00Z")
        pending = store.query_all(
            """
            SELECT command_id, kind FROM commands
            WHERE task_id = ? AND status = 'PENDING'
            ORDER BY command_id
            """,
            (created.task_id,),
        )
        self.assertEqual(
            [(row["command_id"], row["kind"]) for row in pending],
            [("cmd-3", "START_RUN")],
        )
        self.assertEqual(service.get_command(command_id)["status"], "APPLIED")

        new_claim = service.claim_command(
            revision["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        self.assertEqual((new_claim.run_id, new_claim.epoch), ("run-2", 2))
        new_run = store.query_one("SELECT * FROM runs WHERE run_id = 'run-2'")
        self.assertEqual(new_run["goal_version"], "2")
        new_lease = store.query_one(
            "SELECT * FROM leases WHERE task_id = ?",
            (created.task_id,),
        )
        self.assertEqual(
            (new_lease["run_id"], new_lease["epoch"], new_lease["holder"]),
            ("run-2", 2, "N3"),
        )
        self.assertEqual(
            store.query_one(
                "SELECT COUNT(*) AS n FROM runs WHERE task_id = ?",
                (created.task_id,),
            )["n"],
            2,
        )
        self.assertEqual(
            store.query_one(
                "SELECT COUNT(*) AS n FROM commands "
                "WHERE kind = 'REQUEST_REPLAN'"
            )["n"],
            1,
        )

    def test_approval_competition_rejects_second_decision(self):
        store, service, clock = self.make_service()
        created, _run_id, approval = self._open_correction_approval(service, clock)
        service.decide_approval(
            approval_id=approval["approvalId"],
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="decision-a",
        )
        with self.assertRaises(Conflict):
            service.decide_approval(
                approval_id=approval["approvalId"],
                choice="CANCEL",
                expected_task_rev=5,
                expected_approval_rev=1,
                bound_digest=approval["boundDigest"],
                actor="actor:U7",
                idempotency_key="decision-b",
            )
        self.assertEqual(service.get_task(created.task_id)["rev"], "6")

    def test_approval_expiry_and_wrong_actor(self):
        store, service, clock = self.make_service()
        created, _run_id, approval = self._open_correction_approval(service, clock)
        with self.assertRaises(Forbidden):
            service.decide_approval(
                approval_id=approval["approvalId"],
                choice="CORRECT",
                expected_task_rev=5,
                expected_approval_rev=1,
                bound_digest=approval["boundDigest"],
                actor="actor:U8",
                idempotency_key="decision-wrong-actor",
            )

        clock.advance(901)
        expired = service.get_approval(approval["approvalId"])
        self.assertEqual(expired["state"], "EXPIRED")
        self.assertEqual(expired["remainingSeconds"], 0)
        self.assertFalse(expired["executable"])
        with self.assertRaises(Expired):
            service.decide_approval(
                approval_id=approval["approvalId"],
                choice="CORRECT",
                expected_task_rev=5,
                expected_approval_rev=1,
                bound_digest=approval["boundDigest"],
                actor="actor:U7",
                idempotency_key="decision-expired",
            )
        self.assertEqual(service.get_task(created.task_id)["phase"], "WAITING_DECISION")

    def test_approval_bound_digest_mismatch_is_precondition_failure(self):
        store, service, clock = self.make_service()
        created, _run_id, approval = self._open_correction_approval(service, clock)
        with self.assertRaises(ServiceError) as context:
            service.decide_approval(
                approval_id=approval["approvalId"],
                choice="CORRECT",
                expected_task_rev=5,
                expected_approval_rev=1,
                bound_digest="sha256:wrong",
                actor="actor:U7",
                idempotency_key="decision-wrong-digest",
            )
        self.assertEqual(context.exception.status, 412)
        self.assertEqual(service.get_task(created.task_id)["rev"], "5")

    def test_final_acceptance_moves_task_to_done(self):
        store, service, clock = self.make_service()
        created = create_task(service)
        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        service.submit_receipt(
            created.command_id,
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        with store.transaction() as conn:
            conn.execute(
                "UPDATE tasks SET phase = 'AWAITING_ACCEPTANCE', rev = 9 WHERE task_id = ?",
                (created.task_id,),
            )
        expires_at = "2026-12-22T09:15:00Z"
        approval = service.open_approval(
            run_id=claimed.run_id,
            kind="FINAL",
            decision_ref="B1",
            expected_task_rev=9,
            bound_facts=final_bound_facts(claimed.run_id, expires_at=expires_at),
            choices=["ACCEPT", "RETURN"],
            expires_at=expires_at,
            idempotency_key="final-open-1",
        )
        self.assertEqual(approval["kind"], "FINAL")
        self.assertEqual(approval["taskRev"], "9")
        decision = service.decide_approval(
            approval_id=approval["approvalId"],
            choice="ACCEPT",
            expected_task_rev=9,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="final-decision-1",
        )
        self.assertEqual(decision["taskPhase"], "DONE")
        self.assertEqual(decision["taskRev"], "10")
        self.assertNotIn("commandId", decision)
        self.assertEqual(service.get_task(created.task_id)["phase"], "DONE")
        self.assertEqual(service.get_task(created.task_id)["rev"], "10")
        run = store.query_one(
            "SELECT * FROM runs WHERE run_id = ?",
            (claimed.run_id,),
        )
        self.assertEqual(run["state"], "CLOSED")

    def test_consume_command_is_single_use_and_version_bound(self):
        store, service, clock = self.make_service()
        created, run_id, approval = self._open_correction_approval(service, clock)
        decision = service.decide_approval(
            approval_id=approval["approvalId"],
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="decision-1",
        )
        command_id = decision["commandId"]

        with self.assertRaises(Conflict):
            service.consume_command(
                command_id,
                run_id=run_id,
                epoch=1,
                observed_workspace_rev="W0",
                bound_digest=approval["boundDigest"],
                capability_ref="K1",
                idempotency_key="consume-before-claim",
            )

        claimed = service.claim_command(
            command_id,
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        self.assertEqual(claimed.run_id, run_id)
        self.assertEqual(service.get_command(command_id)["status"], "ACCEPTED")
        with self.assertRaises(Conflict):
            service.submit_receipt(
                command_id,
                run_id=run_id,
                epoch=1,
                receipt_seq="before-consume",
                status="APPLIED",
            )

        with self.assertRaises(ServiceError) as workspace_error:
            service.consume_command(
                command_id,
                run_id=run_id,
                epoch=1,
                observed_workspace_rev="W0b",
                bound_digest=approval["boundDigest"],
                capability_ref="K1",
                idempotency_key="consume-wrong-workspace",
            )
        self.assertEqual(workspace_error.exception.status, 412)

        with self.assertRaises(ServiceError) as digest_error:
            service.consume_command(
                command_id,
                run_id=run_id,
                epoch=1,
                observed_workspace_rev="W0",
                bound_digest="sha256:wrong",
                capability_ref="K1",
                idempotency_key="consume-wrong-digest",
            )
        self.assertEqual(digest_error.exception.status, 412)

        result = service.consume_command(
            command_id,
            run_id=run_id,
            epoch=1,
            observed_workspace_rev="W0",
            bound_digest=approval["boundDigest"],
            capability_ref="K1",
            idempotency_key="consume-1",
        )
        self.assertEqual(result["commandId"], command_id)
        self.assertEqual(result["runId"], run_id)
        self.assertEqual(result["epoch"], "1")
        self.assertEqual(result["validUntil"], "2026-12-22T09:01:00Z")
        row = store.query_one(
            "SELECT * FROM commands WHERE command_id = ?",
            (command_id,),
        )
        self.assertIsNotNone(row["consumed_at"])
        self.assertEqual(row["consumption_id"], result["consumptionId"])
        self.assertEqual(row["consumption_observed_workspace_rev"], "W0")
        self.assertEqual(row["consumption_bound_digest"], approval["boundDigest"])

        same = service.consume_command(
            command_id,
            run_id=run_id,
            epoch=1,
            observed_workspace_rev="W0",
            bound_digest=approval["boundDigest"],
            capability_ref="K1",
            idempotency_key="consume-2",
        )
        self.assertEqual(same, result)

        with self.assertRaises(Conflict):
            service.consume_command(
                command_id,
                run_id=run_id,
                epoch=1,
                observed_workspace_rev="W0",
                bound_digest=approval["boundDigest"],
                capability_ref="K2",
                idempotency_key="consume-3",
            )

        receipt = service.submit_receipt(
            command_id,
            run_id=run_id,
            epoch=1,
            receipt_seq="after-consume",
            status="APPLIED",
        )
        self.assertEqual(receipt.task_phase, "RUNNING")
        self.assertEqual(receipt.task_rev, "7")
        self.assertEqual(receipt.command_status, "APPLIED")

    def test_start_command_has_no_consumable_approval(self):
        store, service, _ = self.make_service()
        created = create_task(service)
        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        with self.assertRaises(Conflict):
            service.consume_command(
                created.command_id,
                run_id=claimed.run_id,
                epoch=claimed.epoch,
                observed_workspace_rev="W0",
                bound_digest="sha256:anything",
                capability_ref="K1",
                idempotency_key="consume-start",
            )

    def test_cancel_decision_consumes_and_closes_run(self):
        store, service, clock = self.make_service()
        created, run_id, approval = self._open_correction_approval(service, clock)
        decision = service.decide_approval(
            approval_id=approval["approvalId"],
            choice="CANCEL",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="cancel-decision",
        )
        self.assertEqual(decision["taskPhase"], "STOPPING")
        command_id = decision["commandId"]
        self.assertEqual(service.get_command(command_id)["kind"], "CANCEL_RUN")
        service.claim_command(
            command_id,
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        service.consume_command(
            command_id,
            run_id=run_id,
            epoch=1,
            observed_workspace_rev="W0",
            bound_digest=approval["boundDigest"],
            capability_ref="K1",
            idempotency_key="cancel-consume",
        )
        receipt = service.submit_receipt(
            command_id,
            run_id=run_id,
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
        )
        self.assertEqual(receipt.task_phase, "CANCELLED")
        self.assertEqual(receipt.task_rev, "7")
        self.assertEqual(
            service.get_task(created.task_id)["phase"],
            "CANCELLED",
        )
        run = store.query_one("SELECT * FROM runs WHERE run_id = ?", (run_id,))
        self.assertEqual(run["state"], "CLOSED")

    def test_goal_revision_from_holding_creates_new_version_and_command(self):
        store, service, clock = self.make_service()
        created = create_task(service)
        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        service.submit_receipt(
            created.command_id,
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        service.hold_task(created.task_id, expected_rev=3)
        goal = p2_request()["goal"]
        goal["instructionRef"] = "user-message:T42:instruction-v2"

        result = service.revise_goal(
            created.task_id,
            expected_task_rev=4,
            parent_goal_version="1",
            goal=goal,
            reason="change target",
            actor="actor:U7",
            idempotency_key="goal-revise-1",
        )
        self.assertEqual(result["goalVersion"], "2")
        self.assertEqual(result["previousGoalVersion"], "1")
        self.assertEqual(result["phase"], "QUEUED")
        self.assertEqual(result["taskRev"], "5")
        self.assertEqual(result["commandId"], "cmd-2")

        task = service.get_task(created.task_id)
        self.assertEqual(task["goalVersion"], "2")
        self.assertEqual(task["phase"], "QUEUED")
        self.assertEqual(task["rev"], "5")
        self.assertIsNone(task["currentRunId"])
        versions = store.query_all(
            "SELECT * FROM goal_versions WHERE task_id = ? ORDER BY version",
            (created.task_id,),
        )
        self.assertEqual([row["version"] for row in versions], ["1", "2"])
        self.assertEqual(versions[1]["parent_version"], "1")

        old_run = store.query_one(
            "SELECT * FROM runs WHERE run_id = ?",
            (claimed.run_id,),
        )
        self.assertEqual(old_run["state"], "CLOSED")
        lease = store.query_one(
            "SELECT * FROM leases WHERE task_id = ?",
            (created.task_id,),
        )
        self.assertEqual(lease["expires_at"], "2026-12-22T09:00:00Z")

        command = service.get_command("cmd-2")
        self.assertEqual(command["kind"], "START_RUN")
        self.assertEqual(command["status"], "PENDING")
        self.assertEqual(command["expectedPhase"], "QUEUED")
        self.assertEqual(command["targetNodeId"], "N3")

        again = service.revise_goal(
            created.task_id,
            expected_task_rev=4,
            parent_goal_version="1",
            goal=goal,
            reason="change target",
            actor="actor:U7",
            idempotency_key="goal-revise-1",
        )
        self.assertEqual(again, result)

        changed_goal = p2_request()["goal"]
        changed_goal["instructionRef"] = "user-message:T42:instruction-v3"
        with self.assertRaises(KeyReused):
            service.revise_goal(
                created.task_id,
                expected_task_rev=4,
                parent_goal_version="1",
                goal=changed_goal,
                reason="change target",
                actor="actor:U7",
                idempotency_key="goal-revise-1",
            )

        claimed_new = service.claim_command(
            "cmd-2",
            node_id="N3",
            capability_ref="K1",
        )
        self.assertEqual(claimed_new.run_id, "run-2")
        self.assertEqual(claimed_new.epoch, 2)
        task_after = service.get_task(created.task_id)
        self.assertEqual(task_after["phase"], "PREPARING")
        self.assertEqual(task_after["rev"], "6")
        self.assertEqual(task_after["currentRunId"], "run-2")
        new_run = store.query_one(
            "SELECT * FROM runs WHERE run_id = ?",
            ("run-2",),
        )
        self.assertEqual(new_run["goal_version"], "2")

    def test_goal_revision_supersedes_pending_approval(self):
        store, service, clock = self.make_service()
        created, run_id, approval = self._open_correction_approval(service, clock)
        goal = p2_request()["goal"]
        goal["instructionRef"] = "user-message:T42:instruction-v2"

        result = service.revise_goal(
            created.task_id,
            expected_task_rev=5,
            parent_goal_version="1",
            goal=goal,
            reason="change target",
            actor="actor:U7",
            idempotency_key="goal-revise-approval",
        )
        self.assertEqual(result["phase"], "QUEUED")
        self.assertEqual(result["taskRev"], "6")
        superseded = service.get_approval(approval["approvalId"])
        self.assertEqual(superseded["state"], "SUPERSEDED")
        self.assertEqual(superseded["approvalRev"], "2")
        self.assertFalse(superseded["executable"])
        old_run = store.query_one("SELECT * FROM runs WHERE run_id = ?", (run_id,))
        self.assertEqual(old_run["state"], "CLOSED")

    def test_goal_revision_requires_held_or_waiting_state(self):
        store, service, clock = self.make_service()
        created = create_task(service)
        self.service_claim_and_receipt(service, created)
        with self.assertRaises(Conflict):
            service.revise_goal(
                created.task_id,
                expected_task_rev=3,
                parent_goal_version="1",
                goal=p2_request()["goal"],
                reason="change target",
                actor="actor:U7",
                idempotency_key="goal-revise-running",
            )
        with self.assertRaises(Forbidden):
            service.hold_task(created.task_id, expected_rev=3)
            service.revise_goal(
                created.task_id,
                expected_task_rev=4,
                parent_goal_version="1",
                goal=p2_request()["goal"],
                reason="change target",
                actor="actor:U8",
                idempotency_key="goal-revise-forbidden",
            )

    def test_ingest_events_tracks_gaps_duplicates_and_seq_conflicts(self):
        store, service, _ = self.make_service()
        created = create_task(service)
        self.service_claim_and_receipt(service, created)
        event0 = run_event("EVT0", "0")
        first = service.ingest_events(
            "run-1",
            epoch="1",
            stream_id="node-N3-R1",
            events=[event0],
            idempotency_key="e1-1",
        )
        self.assertEqual(first["contiguousSeq"], "0")
        self.assertEqual(first["missingRanges"], [])
        self.assertEqual(first["duplicateIds"], [])

        duplicate = service.ingest_events(
            "run-1",
            epoch="1",
            stream_id="node-N3-R1",
            events=[event0],
            idempotency_key="e1-dup",
        )
        self.assertEqual(duplicate["duplicateIds"], ["EVT0"])

        gap = service.ingest_events(
            "run-1",
            epoch="1",
            stream_id="node-N3-R1",
            events=[run_event("EVT2", "2")],
            idempotency_key="e1-2",
        )
        self.assertEqual(gap["contiguousSeq"], "0")
        self.assertEqual(
            gap["missingRanges"],
            [{"from": "1", "to": "1"}],
        )

        filled = service.ingest_events(
            "run-1",
            epoch="1",
            stream_id="node-N3-R1",
            events=[run_event("EVT1", "1")],
            idempotency_key="e1-3",
        )
        self.assertEqual(filled["contiguousSeq"], "2")
        self.assertEqual(filled["missingRanges"], [])

        with self.assertRaises(Conflict) as context:
            service.ingest_events(
                "run-1",
                epoch="1",
                stream_id="node-N3-R1",
                events=[
                    run_event(
                        "EVT2B",
                        "2",
                        payload_ref="local:changed",
                    )
                ],
                idempotency_key="e1-conflict",
            )
        self.assertEqual(context.exception.code, "EVENT_SEQ_CONFLICT")

        replay = service.ingest_events(
            "run-1",
            epoch="1",
            stream_id="node-N3-R1",
            events=[event0],
            idempotency_key="e1-1",
        )
        self.assertEqual(replay, first)
        with self.assertRaises(KeyReused):
            service.ingest_events(
                "run-1",
                epoch="1",
                stream_id="node-N3-R1",
                events=[run_event("EVT0", "0", payload_ref="local:changed")],
                idempotency_key="e1-1",
            )

    def test_late_epoch_events_are_recorded_without_advancing_current_stream(self):
        store, service, _ = self.make_service()
        created = create_task(service)
        self.service_claim_and_receipt(service, created)
        result = service.ingest_events(
            "run-1",
            epoch="2",
            stream_id="old-node-stream",
            events=[
                run_event(
                    "OLDEV0",
                    "0",
                    stream_id="old-node-stream",
                    epoch="2",
                )
            ],
            idempotency_key="e1-late",
        )
        self.assertTrue(result["late"])
        row = store.query_one(
            "SELECT * FROM run_events WHERE event_id = ?",
            ("OLDEV0",),
        )
        self.assertEqual(row["late"], 1)

    def test_submit_bundle_acceptance_eligibility(self):
        store, service, _ = self.make_service()
        created = create_task(
            service,
            goal=goal_with_acceptance_refs("AC01"),
        )
        self.service_claim_and_receipt(service, created)
        result = service.submit_bundle(
            "run-1",
            workspace_rev="W1",
            goal_version="1",
            plan_ref="S1",
            bundle_ref="B1",
            assertion_results=[assertion_result("AC01", "PASS")],
            artifact_ref="artifact:W1",
            idempotency_key="e2-1",
        )
        self.assertEqual(result["bundleId"], "bundle-1")
        self.assertTrue(result["acceptanceEligible"])
        self.assertEqual(result["unresolvedEffects"], [])
        replay = service.submit_bundle(
            "run-1",
            workspace_rev="W1",
            goal_version="1",
            plan_ref="S1",
            bundle_ref="B1",
            assertion_results=[assertion_result("AC01", "PASS")],
            artifact_ref="artifact:W1",
            idempotency_key="e2-1",
        )
        self.assertEqual(replay, result)
        with self.assertRaises(KeyReused):
            service.submit_bundle(
                "run-1",
                workspace_rev="W1",
                goal_version="1",
                plan_ref="S1",
                bundle_ref="B1",
                assertion_results=[assertion_result("AC01", "FAIL")],
                artifact_ref="artifact:W1",
                idempotency_key="e2-1",
            )

    def test_submit_bundle_rejects_unknown_effect_and_failed_assertions(self):
        store, service, _ = self.make_service()
        created = create_task(
            service,
            goal=goal_with_acceptance_refs("AC01"),
        )
        self.service_claim_and_receipt(service, created)
        service.ingest_events(
            "run-1",
            epoch="1",
            stream_id="node-N3-R1",
            events=[run_event("EVT0", "0")],
            idempotency_key="e1-unknown",
        )
        result = service.submit_bundle(
            "run-1",
            workspace_rev="W1",
            goal_version="1",
            plan_ref="S1",
            bundle_ref="B1",
            assertion_results=[assertion_result("AC01", "PASS")],
            artifact_ref="artifact:W1",
            idempotency_key="e2-unknown",
        )
        self.assertFalse(result["acceptanceEligible"])
        self.assertEqual(result["unresolvedEffects"], ["call:X1"])

        second = create_task(
            service,
            client_task_id="draft-2",
            idempotency_key="draft-2",
            goal=goal_with_acceptance_refs("AC01"),
        )
        self.service_claim_and_receipt(service, second)
        failed = service.submit_bundle(
            "run-2",
            workspace_rev="W1",
            goal_version="1",
            plan_ref="S1",
            bundle_ref="B2",
            assertion_results=[assertion_result("AC01", "FAIL")],
            artifact_ref="artifact:W1",
            idempotency_key="e2-failed",
        )
        self.assertFalse(failed["acceptanceEligible"])

    def test_mapped_group_requires_exact_children_and_revision_cannot_shrink_it(self):
        store, service, _ = self.make_service()
        def publish(members, count=2):
            check = {"acceptanceId": "GROUP", "assertionCount": count, "assertionIds": members}
            service.heartbeat(
                "N3", project_id="P9", device_version="worker", current_lease={}, last_cursor="0",
                capabilities=[{"type": "acceptanceCatalog", "checks": [check]}], harness="codex",
            )
        goal = goal_with_acceptance_refs("GROUP")
        for invalid in (["A"], ["A", "A"], ["", "B"]):
            publish(invalid)
            with self.assertRaises(Conflict):
                create_task(service, goal=goal)
        publish(["A", "B"])
        created = create_task(service, goal=goal)
        self.service_claim_and_receipt(service, created)
        service.hold_task(created.task_id, expected_rev=3)
        def revise():
            return service.revise_goal(
                created.task_id, expected_task_rev=4, parent_goal_version="1",
                goal=dict(goal, instructionRef="updated"), actor="actor:U7",
                idempotency_key="revise-checks", reason="updated",
            )
        publish(["A"], count=1)
        with self.assertRaises(Conflict):
            revise()
        self.assertEqual(service.get_task(created.task_id)["goalVersion"], "1")
        publish(["A", "B", "C"], count=3)
        self.assertEqual(revise()["goalVersion"], "2")
        row = store.query_one("SELECT required_checks_json FROM goal_versions WHERE version='2'")
        self.assertEqual(json.loads(row["required_checks_json"]), {"GROUP": ["A", "B", "C"]})

    def publish_requirement_checks(self, service, **overrides):
        descriptor = dict(version="1", caseCount=3, topics={"boundary": 2},
                          fingerprint="a" * 64, exampleFunction="shipping")
        descriptor.update(overrides)
        check = {"acceptanceId": "CODEUNIT", "assertionCount": 3, "paths": ["apps/shop/src/", "apps/shop/tests/"],
                 "requirementChecks": descriptor,
                 "assertionIds": ["CODEUNIT", "CODEUNIT-TESTS", "CODEUNIT-PROTECTED"],
                 "targets": [{"kind": kind, "paths": ["apps/shop/" + path]} for kind, path in (
                     ("path_scope", "src/"), ("tests_preserve", "src/"), ("no_path_changes", "tests/"))]}
        service.heartbeat("N3", project_id="P9", device_version="worker", current_lease={}, last_cursor="0",
                          capabilities=[{"type": "acceptanceCatalog", "checks": [check]}], harness="codex")
        goal = goal_with_acceptance_refs("CODEUNIT")
        goal["allow"] = [dict(goal["allow"][0], objectRef="path:apps/shop/src/rules.py")]
        goal["instructionRef"] = '订单数量至少 1\nshipping(0) -> "invalid"\nshipping(1) -> "standard"'
        return check, goal

    def test_general_and_code_checks_can_share_one_catalog(self):
        from node.core.domain.requirement_plan import build_plan

        _, service, _ = self.make_service()
        check, goal = self.publish_requirement_checks(service)
        general = {
            "acceptanceId": "AGENTWORK", "assertionCount": 1,
            "assertionIds": ["AGENTWORK"], "summary": "workspace changed",
        }
        analysis = {
            "acceptanceId": "ANALYSISDOC", "assertionCount": 4,
            "assertionIds": [
                "ANALYSISDOC", "ANALYSISDOC-SCOPE",
                "ANALYSISDOC-CITATIONS", "ANALYSISDOC-SECTIONS",
            ],
            "summary": "analysis document complete",
            "paths": ["docs/analysis.md"],
            "targets": [
                {"kind": "file_exists", "paths": ["docs/analysis.md"]},
                {"kind": "path_scope", "paths": ["docs/analysis.md"]},
                {"kind": "material_citations", "paths": ["docs/analysis.md"]},
                {"kind": "markdown_sections", "paths": ["docs/analysis.md"]},
            ],
        }
        service.heartbeat(
            "N3", project_id="P9", device_version="worker", current_lease={},
            last_cursor="0", harness="codex",
            capabilities=[{
                "type": "acceptanceCatalog",
                "checks": [general, analysis, check],
            }],
        )
        created = create_task(service, goal=goal)
        plan, _ = build_plan(goal["instructionRef"], check["requirementChecks"])
        self.assertEqual(service.get_task(created.task_id)["requirementReview"], plan)
        generic_goal = goal_with_acceptance_refs("AGENTWORK")
        generic_goal["allow"] = [dict(generic_goal["allow"][0], objectRef="path:README.md")]
        created_generic = create_task(
            service,
            client_task_id="generic-task",
            idempotency_key="generic-key",
            goal=generic_goal,
        )
        self.assertEqual(
            service.get_task(created_generic.task_id)["goal"]["acceptanceRefs"],
            ["AGENTWORK"],
        )
        analysis_goal = goal_with_acceptance_refs("ANALYSISDOC")
        analysis_goal["allow"] = [
            dict(analysis_goal["allow"][0], objectRef="path:docs/analysis.md")
        ]
        created_analysis = create_task(
            service,
            client_task_id="analysis-task",
            idempotency_key="analysis-key",
            goal=analysis_goal,
            delivery_type="analysis",
        )
        self.assertEqual(
            service.get_task(created_analysis.task_id)["goal"]["acceptanceRefs"],
            ["ANALYSISDOC"],
        )

    def test_frozen_requirement_plan_rejects_stale_module_or_edited_examples(self):
        from node.core.domain.requirement_plan import build_plan, RECEIPT

        store, service, _ = self.make_service()
        check, goal = self.publish_requirement_checks(service)
        plan, _ = build_plan(goal["instructionRef"], check["requirementChecks"])
        goal["sourceRefs"].append({"ref": RECEIPT + plan["digest"], "locator": "code"})
        self.publish_requirement_checks(service, fingerprint="b" * 64)
        with self.assertRaises(Conflict):
            create_task(service, goal=goal)
        self.publish_requirement_checks(service)
        with self.assertRaises(Conflict):
            create_task(service, goal=dict(goal, instructionRef=goal["instructionRef"].replace("standard", "free")))
        with self.assertRaises(ValidationError):
            create_task(service, goal=dict(goal, instructionRef='shipping(true) -> NaN'))
        self.assertEqual(store.query_one("SELECT COUNT(*) AS count FROM goal_versions")["count"], 0)
        created = create_task(service, goal=goal)
        self.assertEqual(service.get_task(created.task_id)["requirementReview"], plan)

    def test_revise_requires_fresh_receipt_for_reducing_examples(self):
        from node.core.domain.requirement_plan import build_plan, RECEIPT

        _, service, _ = self.make_service()
        check, goal = self.publish_requirement_checks(service)
        created = create_task(service, goal=goal)
        self.service_claim_and_receipt(service, created)
        service.hold_task(created.task_id, expected_rev=3)
        previous = service.get_task(created.task_id)["requirementReview"]
        edited = dict(goal, instructionRef="shipping(0) -> false")
        def revise(new_goal):
            return service.revise_goal(created.task_id, expected_task_rev=4, parent_goal_version="1",
                                       goal=new_goal, actor="actor:U7", idempotency_key="revise", reason="clarify")
        with self.assertRaises(Conflict):
            revise(edited)
        def reviewed(plan):
            return dict(edited, sourceRefs=[*goal["sourceRefs"], {"ref": RECEIPT + plan["digest"], "locator": "code"}])
        with self.assertRaises(Conflict):
            revise(reviewed(previous))
        fresh, _ = build_plan(edited["instructionRef"], previous["checks"])
        self.assertEqual(previous["checks"], check["requirementChecks"])
        self.assertEqual(revise(reviewed(fresh))["goalVersion"], "2")
        self.assertEqual(service.get_task(created.task_id)["requirementReview"], fresh)
        self.assertEqual(fresh["exampleCount"], 1)

    def test_missing_or_malformed_descriptor_cannot_reduce_a_frozen_plan(self):
        _, service, _ = self.make_service()
        _, goal = self.publish_requirement_checks(service, topics={"private-name": 1})
        self.assertNotIn("requirementChecks", service.list_nodes("P9")[0]["acceptanceChecks"][0])
        with self.assertRaises(Conflict):
            create_task(service, goal=goal)
        self.publish_requirement_checks(service)
        created = create_task(service, goal=goal)
        self.service_claim_and_receipt(service, created)
        service.hold_task(created.task_id, expected_rev=3)
        service.heartbeat("N3", project_id="P9", device_version="worker", current_lease={}, last_cursor="0",
                          capabilities=[], harness="codex")
        with self.assertRaises(Conflict):
            service.revise_goal(created.task_id, expected_task_rev=4, parent_goal_version="1", goal=goal,
                                actor="actor:U7", idempotency_key="revise", reason="edited")
        self.assertEqual(service.get_task(created.task_id)["goalVersion"], "1")

    def test_joint_receipt_cannot_omit_repeat_or_weaken_a_selected_module(self):
        _, service, _ = self.make_service()
        modules = [{"source": "apps/shop/src/", "tests": "apps/shop/tests/", "caseCount": 3, "dependsOn": []},
                   {"source": "web/src/", "tests": "web/tests/", "caseCount": 4, "dependsOn": [0]}]
        check, goal = self.publish_requirement_checks(service, modules=modules)
        created = create_task(service, goal=goal)
        self.service_claim_and_receipt(service, created)
        plan = service.get_task(created.task_id)["requirementReview"]
        self.assertEqual(plan["impact"], ["primary", "consumer"])
        results = [assertion_result(key) for key in check["assertionIds"]]
        first, second = [dict(source=m["source"], caseCount=m["caseCount"], changed=1-i,
                              status="PASS", baseline="PASS", candidate="PASS") for i, m in enumerate(modules)]

        def submit(rows, key):
            proof = dict(digest=plan["digest"], baseline=["PASS", "PASS"], candidate=["PASS", "PASS"])
            if rows is not None:
                proof["modules"] = rows
            results[1].update(actual={"requirementReview": proof})
            return service.submit_bundle(
                "run-1", workspace_rev="W1", goal_version="1", plan_ref="S1", bundle_ref=key,
                assertion_results=results, artifact_ref="artifact:W1", idempotency_key=key)
        for i, invalid in enumerate([None, [first], [second, first], [first, first],
                                     [first, dict(second, changed=1)], [first, dict(second, caseCount=3)],
                                     [first, dict(second, status="UNKNOWN")], [first, dict(second, baseline="FAIL")],
                                     [first, dict(second, candidate="FAIL")]]):
            result = submit(invalid, f"wrong-joint-{i}")
            self.assertFalse(result["acceptanceEligible"])
            self.assertIn("CODEUNIT-TESTS", result["missingAssertionIds"])
        self.assertTrue(submit([first, second], "joint-ok")["acceptanceEligible"])
        self.assertEqual(service.get_task(created.task_id)["requirementReview"]["results"]["modules"],
                         [first, second])

    def test_three_green_assertions_need_independent_ordered_behavior_evidence(self):
        _, service, _ = self.make_service()
        check, goal = self.publish_requirement_checks(service)
        created = create_task(service, goal=goal)
        self.service_claim_and_receipt(service, created)
        plan = service.get_task(created.task_id)["requirementReview"]
        self.assertEqual(plan["exampleCount"], 2)
        self.assertNotIn("standard", json.dumps(plan))
        results = [assertion_result(key) for key in check["assertionIds"]]
        good = dict(digest=plan["digest"], baseline=["FAIL", "PASS"], candidate=["PASS", "PASS"])
        def submit(proof, key, source="INDEPENDENT_VERIFIER"):
            results[1].update(actual={"requirementReview": proof}, source=source)
            return service.submit_bundle(
                "run-1", workspace_rev="W1", goal_version="1", plan_ref="S1", bundle_ref=key,
                assertion_results=results, artifact_ref="artifact:W1", idempotency_key=key)
        self.assertFalse(submit(good, "untrusted", "CLIENT_SELF_REPORT")["acceptanceEligible"])
        for i, proof in enumerate([None, {}, dict(good, digest="b" * 64), dict(good, candidate=["PASS"]),
                                   dict(good, baseline=["PASS", "UNKNOWN"]), dict(good, candidate=["PASS", "FAIL"]),
                                   dict(good, candidate=["PASS", True]), dict(good, candidate=["PASS"] * 3)]):
            result = submit(proof, f"wrong-{i}")
            self.assertFalse(result["acceptanceEligible"])
            self.assertIn("CODEUNIT-TESTS", result["missingAssertionIds"])
            self.assertEqual(service.get_task(created.task_id)["phase"], "VERIFYING")
        self.assertTrue(submit(dict(good, relatedPass={"boundary": 2, "private": 3}), "complete")["acceptanceEligible"])
        proof = service.get_task(created.task_id)["requirementReview"]["results"]
        self.assertEqual(proof, {"baseline": good["baseline"], "candidate": good["candidate"], "relatedPass": {"boundary": 2}})

    def test_goal_pins_child_checks_even_after_worker_refresh(self):
        store, service, _ = self.make_service()
        check = {"acceptanceId": "CODEUNIT", "assertionCount": 3, "paths": ["src/", "tests/"],
                 "assertionIds": ["CODEUNIT", "CODEUNIT-TESTS", "CODEUNIT-PROTECTED"],
                 "targets": [{"kind": kind, "paths": [path]} for kind, path in (
                     ("path_scope", "src/"), ("tests_preserve", "src/"), ("no_path_changes", "tests/"))]}
        def publish(checks):
            service.heartbeat(
                "N3", project_id="P9", device_version="worker", current_lease={}, last_cursor="0",
                capabilities=[{"type": "acceptanceCatalog", "checks": checks}], harness="codex",
            )
        publish([check])
        self.assertNotIn("assertionIds", service.list_nodes("P9")[0]["acceptanceChecks"][0])
        goal = goal_with_acceptance_refs("CODEUNIT")
        goal["allow"] = [dict(goal["allow"][0], objectRef="path:src/")]
        created = create_task(service, goal=goal)
        self.service_claim_and_receipt(service, created)
        publish([])
        def submit(results, key):
            return service.submit_bundle(
                "run-1", workspace_rev="W1", goal_version="1", plan_ref="S1",
                bundle_ref=key, assertion_results=results, artifact_ref="artifact:W1", idempotency_key=key,
            )
        results = [assertion_result(name) for name in check["assertionIds"]]
        partial = submit(results[:1], "partial")
        self.assertFalse(partial["acceptanceEligible"])
        self.assertEqual(partial["missingAssertionIds"], ["CODEUNIT-PROTECTED", "CODEUNIT-TESTS"])
        self.assertEqual(service.get_task(created.task_id)["phase"], "VERIFYING")
        with self.assertRaises(ValidationError):
            submit([*results, results[0]], "duplicate")
        reported = submit([*results[:2], dict(results[2], source="CLIENT_SELF_REPORT")], "untrusted")
        self.assertFalse(reported["acceptanceEligible"])
        self.assertTrue(submit(results, "complete")["acceptanceEligible"])

    def test_submit_bundle_requires_all_goal_acceptance_refs(self):
        store, service, _ = self.make_service()
        created = create_task(service)
        self.service_claim_and_receipt(service, created)
        result = service.submit_bundle(
            "run-1",
            workspace_rev="W1",
            goal_version="1",
            plan_ref="S1",
            bundle_ref="B1",
            assertion_results=[assertion_result("AC01", "PASS")],
            artifact_ref="artifact:W1",
            idempotency_key="e2-missing",
        )
        self.assertFalse(result["acceptanceEligible"])
        self.assertEqual(
            result["missingAssertionIds"],
            ["AC02", "AC03", "AC04", "AC05", "AC06", "AC07", "AC08", "AC09"],
        )
        self.assertEqual(service.get_task(created.task_id)["phase"], "VERIFYING")

    def test_unknown_effect_resolves_with_same_call_result(self):
        store, service, _ = self.make_service()
        created = create_task(
            service,
            goal=goal_with_acceptance_refs("AC01"),
        )
        self.service_claim_and_receipt(service, created)
        service.ingest_events(
            "run-1",
            epoch="1",
            stream_id="node-N3-R1",
            events=[run_event("EVT0", "0", effect="UNKNOWN")],
            idempotency_key="e1-0",
        )
        service.ingest_events(
            "run-1",
            epoch="1",
            stream_id="node-N3-R1",
            events=[
                run_event(
                    "EVT1",
                    "1",
                    effect="CHANGED",
                    kind="ActionResult",
                )
            ],
            idempotency_key="e1-1",
        )
        result = service.submit_bundle(
            "run-1",
            workspace_rev="W1",
            goal_version="1",
            plan_ref="S1",
            bundle_ref="B1",
            assertion_results=[assertion_result("AC01", "PASS")],
            artifact_ref="artifact:W1",
            idempotency_key="e2-resolved",
        )
        self.assertTrue(result["acceptanceEligible"])
        self.assertEqual(result["unresolvedEffects"], [])

    def test_task_detail_exposes_approvals_and_event_pages(self):
        store, service, clock = self.make_service()
        created, _run_id, approval = self._open_correction_approval(service, clock)
        task = service.get_task(created.task_id)
        self.assertEqual(len(task["approvals"]), 1)
        self.assertEqual(task["approvals"][0]["approvalId"], approval["approvalId"])
        self.assertEqual(task["approvals"][0]["state"], "PENDING")

        first = service.get_task_events(created.task_id, limit=2)
        self.assertEqual(len(first["items"]), 2)
        self.assertTrue(first["hasMore"])
        item = first["items"][0]
        for key in (
            "schemaVersion",
            "eventId",
            "kind",
            "taskId",
            "runId",
            "goalVersion",
            "streamId",
            "seq",
            "observedAt",
        ):
            self.assertIn(key, item)
        self.assertEqual(item["taskId"], created.task_id)

        second = service.get_task_events(
            created.task_id,
            after_cursor=first["nextCursor"],
            limit=100,
        )
        first_ids = {entry["eventId"] for entry in first["items"]}
        second_ids = {entry["eventId"] for entry in second["items"]}
        self.assertTrue(first_ids.isdisjoint(second_ids))

        filtered = service.get_task_events(
            created.task_id,
            kind="ApprovalOpened",
        )
        self.assertEqual(len(filtered["items"]), 1)
        self.assertEqual(filtered["items"][0]["kind"], "ApprovalOpened")

    def test_node_heartbeat_renews_lease_and_updates_directory(self):
        store, service, clock = self.make_service()
        request = p2_request()
        created = create_task(service)
        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        self.assertEqual(
            service.list_nodes(
                request["projectId"],
                harness=request["harness"],
                required_mode="IMPLEMENT",
            ),
            [],
        )
        first = service.heartbeat(
            "N3",
            device_version="node-1.0",
            capabilities=[{"action": "write", "mode": "IMPLEMENT"}],
            current_lease={
                "taskId": created.task_id,
                "runId": claimed.run_id,
                "epoch": "1",
            },
            last_cursor="0",
        )
        self.assertEqual(first["serverTime"], "2026-12-22T09:00:00Z")
        self.assertEqual(first["revokedDevices"], [])
        self.assertTrue(first["leaseRenewal"]["renewed"])
        self.assertEqual(
            first["leaseRenewal"]["expiresAt"],
            "2026-12-22T09:00:45Z",
        )

        nodes = service.list_nodes(
            request["projectId"],
            harness=request["harness"],
            required_mode="IMPLEMENT",
        )
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0]["nodeId"], "N3")
        self.assertEqual(nodes[0]["capabilityRef"], "K1")
        self.assertEqual(nodes[0]["availableActions"], ["write"])
        self.assertEqual(nodes[0]["environment"]["deviceVersion"], "node-1.0")

        clock.advance(30)
        second = service.heartbeat(
            "N3",
            device_version="node-1.0",
            capabilities=[{"action": "write", "mode": "IMPLEMENT"}],
            current_lease={
                "taskId": created.task_id,
                "runId": claimed.run_id,
                "epoch": "1",
            },
            last_cursor="0",
        )
        self.assertEqual(
            second["leaseRenewal"]["expiresAt"],
            "2026-12-22T09:01:15Z",
        )

    def test_heartbeat_rejects_wrong_epoch_and_node(self):
        store, service, _ = self.make_service()
        created = create_task(service)
        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        with self.assertRaises(Conflict):
            service.heartbeat(
                "N3",
                device_version="node-1.0",
                capabilities=[],
                current_lease={
                    "taskId": created.task_id,
                    "runId": claimed.run_id,
                    "epoch": "2",
                },
                last_cursor="0",
            )
        with self.assertRaises(Conflict):
            service.heartbeat(
                "N4",
                device_version="node-1.0",
                capabilities=[],
                current_lease={
                    "taskId": created.task_id,
                    "runId": claimed.run_id,
                    "epoch": "1",
                },
                last_cursor="0",
            )

    def test_heartbeat_self_registers_node_before_any_task_exists(self):
        store, service, clock = self.make_service()
        self.assertEqual(service.list_tasks()["items"], [])
        heartbeat = service.heartbeat(
            "N9",
            device_version="node-2.0",
            capabilities=[{"action": "write", "mode": "IMPLEMENT"}],
            current_lease={},
            last_cursor="0",
            project_id="P9",
            harness="codex",
            capability_ref="K1",
        )
        self.assertEqual(heartbeat["revokedDevices"], [])

        nodes = service.list_nodes(
            "P9",
            harness="codex",
            required_mode="IMPLEMENT",
        )
        self.assertEqual([node["nodeId"] for node in nodes], ["N9"])
        self.assertEqual(nodes[0]["capabilityRef"], "K1")
        self.assertEqual(nodes[0]["availableActions"], ["write"])
        self.assertEqual(
            nodes[0]["environment"],
            {"harness": "codex", "deviceVersion": "node-2.0"},
        )
        self.assertEqual(service.list_nodes("P10"), [])
        self.assertEqual(service.list_nodes("P9", harness="claude"), [])

        row = store.query_one("SELECT * FROM nodes WHERE node_id = 'N9'")
        self.assertEqual(row["project_id"], "P9")
        self.assertEqual(row["harness"], "codex")
        self.assertEqual(row["capability_ref"], "K1")

    def test_heartbeat_preserves_or_updates_existing_node_registration(self):
        store, service, _ = self.make_service()
        create_task(service)
        service.heartbeat(
            "N9",
            device_version="node-2.0",
            capabilities=[{"action": "write", "mode": "IMPLEMENT"}],
            current_lease={},
            last_cursor="0",
            project_id="P9",
            harness="codex",
            capability_ref="K1",
        )
        # A later heartbeat without the optional fields must not erase them.
        service.heartbeat(
            "N9",
            device_version="node-2.1",
            capabilities=[{"action": "write", "mode": "IMPLEMENT"}],
            current_lease={},
            last_cursor="1",
        )
        service.heartbeat(
            "N3",
            device_version="node-1.0",
            capabilities=[{"action": "write", "mode": "IMPLEMENT"}],
            current_lease={},
            last_cursor="0",
        )
        nodes = service.list_nodes(
            "P9",
            harness="codex",
            required_mode="IMPLEMENT",
        )
        self.assertEqual([node["nodeId"] for node in nodes], ["N3", "N9"])
        self.assertEqual(
            {
                node["nodeId"]: (
                    node["capabilityRef"],
                    node["environment"]["deviceVersion"],
                )
                for node in nodes
            },
            {"N3": ("K1", "node-1.0"), "N9": ("K1", "node-2.1")},
        )

        # A node's project binding is immutable: trying to re-home N9 under
        # another project must fail instead of silently changing its source.
        with self.assertRaises(Conflict) as caught:
            service.heartbeat(
                "N9",
                device_version="node-2.1",
                capabilities=[{"action": "write", "mode": "MANAGED_WRITE"}],
                current_lease={},
                last_cursor="2",
                project_id="P10",
                harness="claude",
                capability_ref="K2",
            )
        self.assertEqual(caught.exception.code, "NODE_PROJECT_MISMATCH")
        self.assertEqual(caught.exception.status, 409)
        unchanged = store.query_one("SELECT * FROM nodes WHERE node_id = 'N9'")
        self.assertEqual(unchanged["project_id"], "P9")
        self.assertEqual(unchanged["harness"], "codex")
        self.assertEqual(unchanged["capability_ref"], "K1")

        # Provided registration fields replace the stored values only within
        # the node's own project.
        service.heartbeat(
            "N9",
            device_version="node-2.1",
            capabilities=[{"action": "write", "mode": "MANAGED_WRITE"}],
            current_lease={},
            last_cursor="2",
            project_id="P9",
            harness="claude",
            capability_ref="K2",
        )
        self.assertEqual(
            [node["nodeId"] for node in service.list_nodes("P9")],
            ["N3", "N9"],
        )
        self.assertEqual(service.list_nodes("P10"), [])
        moved = store.query_one("SELECT * FROM nodes WHERE node_id = 'N9'")
        self.assertEqual(moved["project_id"], "P9")
        self.assertEqual(moved["harness"], "claude")
        self.assertEqual(moved["capability_ref"], "K2")

    def test_creation_preserves_worker_heartbeat_and_rejects_wrong_tool(self):
        store, service, clock = self.make_service()
        service.heartbeat(
            "N3", project_id="P9", device_version="worker", capabilities=["read"],
            current_lease={}, last_cursor="0", harness="codex", capability_ref="K9",
        )
        before = service.list_nodes("P9")[0]
        clock.advance(3600)
        with self.assertRaises(Conflict) as caught:
            create_task(service, harness="reference")
        self.assertEqual(caught.exception.code, "NODE_HARNESS_MISMATCH")
        self.assertEqual(store.query_one("SELECT count(*) AS n FROM tasks")["n"], 0)
        create_task(service)
        after = service.list_nodes("P9")[0]
        self.assertEqual(after["lastSeen"], before["lastSeen"])
        self.assertEqual(after["capabilityRef"], "K9")
        self.assertFalse(after["online"])

    def test_read_only_worker_rejects_write_scope_before_dispatch(self):
        _, service, _ = self.make_service()
        service.heartbeat(
            "N3", project_id="P9", device_version="worker", current_lease={}, last_cursor="0",
            capabilities=[{"action": "read", "mode": "READ_ONLY"}], harness="dsh",
        )
        for mode in ("MANAGED_WRITE", "READ_ONLY"):
            with self.assertRaises(Conflict) as caught:
                create_task(service, harness="dsh", mode=mode)
            self.assertEqual(caught.exception.code, "NODE_READ_ONLY")
        goal = goal_with_acceptance_refs("AC01")
        goal["allow"] = []
        create_task(service, harness="dsh", mode="READ_ONLY", goal=goal)

    def test_creation_cannot_manufacture_a_live_worker(self):
        _, service, _ = self.make_service()
        create_task(service)
        self.assertEqual(service.list_nodes("P9"), [])
        service.claim_command("cmd-1", node_id="N3", capability_ref="K1")
        self.assertTrue(service.list_nodes("P9")[0]["online"])

    def test_analysis_checks_must_cover_requested_document_on_selected_worker(self):
        _, service, _ = self.make_service()
        checks = [
            {"acceptanceId": ref, "assertionCount": 1, "targets": [{"kind": kind, "paths": [path]}]}
            for ref, kind, path in [
                ("AC03", "file_exists", "docs/analysis.md"), ("AC04", "path_scope", "docs/"),
                ("AC05", "material_citations", "docs/analysis.md"),
                ("AC06", "markdown_sections", "docs/analysis.md"),
            ]
        ]
        service.heartbeat(
            "N3", project_id="P9", device_version="worker", current_lease={}, last_cursor="0",
            capabilities=[{"type": "acceptanceCatalog", "checks": checks}], harness="codex",
        )
        goal = goal_with_acceptance_refs("AC04")
        goal["allow"] = [dict(goal["allow"][0], objectRef="path:docs/plan.md")]
        for refs, code in [
            (["AC01"], "NODE_CHECKS_CHANGED"),
            (["AC04"], "ANALYSIS_CHECKS_INCOMPLETE"),
            (["AC03", "AC04", "AC05", "AC06"], "ANALYSIS_CHECKS_INCOMPLETE"),
        ]:
            goal["acceptanceRefs"] = refs
            with self.assertRaises(Conflict) as caught:
                create_task(service, delivery_type="analysis", goal=goal)
            self.assertEqual(caught.exception.code, code)
        goal["allow"][0]["objectRef"] = "path:docs/analysis.md"
        create_task(service, delivery_type="analysis", goal=goal)

    def test_starter_rejects_unreviewed_or_ambiguous_paths_before_queueing(self):
        store, service, _ = self.make_service()
        check = {"acceptanceId": "CODEUNIT", "assertionCount": 3, "paths": ["src/", "tests/"], "targets": [
            {"kind": "path_scope", "paths": ["src/"]},
            {"kind": "tests_preserve", "paths": ["src/"]},
            {"kind": "no_path_changes", "paths": ["tests/"]},
        ]}
        service.heartbeat(
            "N3", project_id="P9", device_version="worker", current_lease={}, last_cursor="0",
            capabilities=[{"type": "acceptanceCatalog", "checks": [check]}], harness="codex",
        )
        goal = goal_with_acceptance_refs("CODEUNIT")
        clause = goal["allow"][0]
        for path in ("tests/", "src", "src/../tests/", "src//", "src/*", "src/#private", "src/a?b", "src/a\\b"):
            with self.subTest(path=path):
                goal["allow"] = [dict(clause, objectRef="path:" + path)]
                with self.assertRaises(Conflict) as caught:
                    create_task(service, delivery_type="code", goal=goal)
                self.assertEqual(caught.exception.code, "CODE_SCOPE_MISMATCH")
        self.assertFalse(store.query_all("SELECT 1 FROM tasks"))
        goal["allow"] = [dict(clause, objectRef="path:src/calc.py")]
        create_task(service, delivery_type="code", goal=goal)

    def test_malformed_codeunit_catalog_fails_closed_before_queueing(self):
        store, service, _ = self.make_service()
        legacy = {
            "acceptanceId": "CODEUNIT",
            "assertionCount": 2,
            "paths": ["src/"],
            "targets": [
                {"kind": "path_scope", "paths": ["src/"]},
                {"kind": "tests_preserve", "paths": ["src/"]},
            ],
        }
        service.heartbeat(
            "N3", project_id="P9", device_version="worker",
            current_lease={}, last_cursor="0",
            capabilities=[{"type": "acceptanceCatalog", "checks": [legacy]}],
            harness="codex",
        )
        goal = goal_with_acceptance_refs("CODEUNIT")
        goal["allow"] = [dict(goal["allow"][0], objectRef="path:README.md")]
        with self.assertRaises(Conflict) as caught:
            create_task(service, delivery_type="code", goal=goal)
        self.assertEqual(caught.exception.code, "CODE_SCOPE_MISMATCH")
        self.assertFalse(store.query_all("SELECT 1 FROM tasks"))

    def test_list_nodes_exposes_acceptance_catalog(self):
        store, service, _ = self.make_service()
        catalog = [
            {
                "acceptanceId": "AC01",
                "summary": 'web/index.html contains "Hello from AgentConsistency"',
                "assertionCount": 1,
                "paths": ["web/index.html"],
            }
        ]
        service.heartbeat(
            "N3",
            device_version="node-1.0",
            capabilities=[
                {"action": "write", "mode": "MANAGED_WRITE"},
                {"type": "acceptanceCatalog", "checks": catalog},
            ],
            current_lease={},
            last_cursor="0",
            project_id="P9",
            harness="claude",
            capability_ref="K1",
        )
        nodes = service.list_nodes("P9")
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0]["availableActions"], ["write"])
        self.assertEqual(nodes[0]["acceptanceChecks"], catalog)
        # Nodes without the optional capability keep the legacy response shape.
        store2, service2, _ = self.make_service()
        service2.heartbeat(
            "N4",
            device_version="node-1.0",
            capabilities=[{"action": "write", "mode": "MANAGED_WRITE"}],
            current_lease={},
            last_cursor="0",
            project_id="P9",
            harness="claude",
            capability_ref="K1",
        )
        nodes2 = service2.list_nodes("P9")
        self.assertNotIn("acceptanceChecks", nodes2[0])

    def test_heartbeat_rejects_invalid_registration_fields(self):
        store, service, _ = self.make_service()
        for field in ("project_id", "harness", "capability_ref"):
            with self.subTest(field=field):
                kwargs = {field: ""}
                with self.assertRaises(ValidationError):
                    service.heartbeat(
                        "N9",
                        device_version="node-2.0",
                        capabilities=[],
                        current_lease={},
                        last_cursor="0",
                        **kwargs,
                    )
                with self.assertRaises(ValidationError):
                    service.heartbeat(
                        "N9",
                        device_version="node-2.0",
                        capabilities=[],
                        current_lease={},
                        last_cursor="0",
                        **{field: 7},
                    )
        self.assertIsNone(
            store.query_one("SELECT * FROM nodes WHERE node_id = 'N9'")
        )

    def test_pull_commands_is_targeted_and_cursor_based(self):
        store, service, _ = self.make_service()
        first = create_task(service)
        second = create_task(
            service,
            client_task_id="draft-N4",
            node_id="N4",
            idempotency_key="draft-N4",
        )
        page = service.pull_commands("N3", after_cursor="0")
        self.assertEqual(
            [command["commandId"] for command in page["commands"]],
            [first.command_id],
        )
        self.assertEqual(page["nextCursor"], "1")
        self.assertNotIn(
            second.command_id,
            [command["commandId"] for command in page["commands"]],
        )

        service.claim_command(
            first.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        after_claim = service.pull_commands("N3", after_cursor="0")
        self.assertEqual(after_claim["commands"], [])
        self.assertEqual(after_claim["nextCursor"], "0")

    def test_pull_commands_long_polls_until_command_arrives(self):
        store, service, _ = self.make_service()
        result = {}

        def poll():
            result["page"] = service.pull_commands(
                "N3",
                after_cursor="0",
                wait_seconds=1,
            )

        thread = threading.Thread(target=poll)
        thread.start()
        self.addCleanup(thread.join, 2)
        time.sleep(0.1)
        create_task(service)
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(
            [command["commandId"] for command in result["page"]["commands"]],
            ["cmd-1"],
        )

    def test_pull_commands_long_poll_times_out_empty(self):
        store, service, _ = self.make_service()
        started = time.monotonic()
        page = service.pull_commands(
            "N3",
            after_cursor="0",
            wait_seconds=1,
        )
        self.assertEqual(page["commands"], [])
        self.assertGreaterEqual(time.monotonic() - started, 0.8)

    def test_pairing_confirm_revoke_and_heartbeat_revocation_list(self):
        store, service, clock = self.make_service()
        created = create_task(service)
        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        pairing = service.create_pairing(
            project_id="P9",
            desktop_identity="desktop-U1",
            expires_in="10m",
            idempotency_key="pair-1",
        )
        self.assertEqual(pairing["pairingId"], "pairing-1")
        self.assertEqual(pairing["expiresAt"], "2026-12-22T09:10:00Z")
        replay = service.create_pairing(
            project_id="P9",
            desktop_identity="desktop-U1",
            expires_in="10m",
            idempotency_key="pair-1",
        )
        self.assertEqual(replay, pairing)
        with self.assertRaises(KeyReused):
            service.create_pairing(
                project_id="P9",
                desktop_identity="desktop-U1",
                expires_in="1h",
                idempotency_key="pair-1",
            )

        device = service.confirm_pairing(
            pairing["pairingId"],
            ticket=pairing["ticket"],
            mobile_identity="actor:U8",
            confirmation={"scope": {"projectId": "P9"}},
            idempotency_key="confirm-1",
        )
        self.assertEqual(device["deviceId"], "device-1")
        self.assertEqual(device["status"], "ACTIVE")
        self.assertEqual(device["bindingRev"], "1")
        self.assertEqual(device["scope"], {"projectId": "P9"})
        with self.assertRaises(Conflict):
            service.confirm_pairing(
                pairing["pairingId"],
                ticket=pairing["ticket"],
                mobile_identity="actor:U8",
                confirmation={"scope": {"projectId": "P9"}},
                idempotency_key="confirm-2",
            )
        with self.assertRaises(Forbidden):
            service.revoke_device(
                device["deviceId"],
                expected_device_rev="1",
                reason="not my device",
                actor="actor:U7",
                idempotency_key="revoke-wrong-owner",
            )
        with self.assertRaises(Conflict):
            service.revoke_device(
                device["deviceId"],
                expected_device_rev="2",
                reason="lost phone",
                actor="actor:U8",
                idempotency_key="revoke-wrong-rev",
            )
        revoked = service.revoke_device(
            device["deviceId"],
            expected_device_rev="1",
            reason="lost phone",
            actor="actor:U8",
            idempotency_key="revoke-1",
        )
        self.assertEqual(revoked["status"], "REVOKED")
        self.assertEqual(revoked["bindingRev"], "2")

        heartbeat = service.heartbeat(
            "N3",
            device_version="node-1.0",
            capabilities=[],
            current_lease={
                "taskId": created.task_id,
                "runId": claimed.run_id,
                "epoch": "1",
            },
            last_cursor="0",
        )
        self.assertEqual(heartbeat["revokedDevices"], ["device-1"])

    def test_pairing_expiry_and_validation(self):
        store, service, clock = self.make_service()
        pairing = service.create_pairing(
            project_id="P9",
            desktop_identity="desktop-U1",
            expires_in="1m",
            idempotency_key="pair-1",
        )
        clock.advance(61)
        with self.assertRaises(Expired):
            service.confirm_pairing(
                pairing["pairingId"],
                ticket=pairing["ticket"],
                mobile_identity="actor:U8",
                confirmation={},
                idempotency_key="confirm-1",
            )
        with self.assertRaises(ValidationError):
            service.create_pairing(
                project_id="P9",
                desktop_identity="desktop-U1",
                expires_in="soon",
                idempotency_key="pair-bad",
            )

    def test_device_scope_requires_active_binding_for_task_creation(self):
        store, service, _ = self.make_service(enforce_device_scope=True)
        with self.assertRaises(Forbidden):
            create_task(service)
        pairing = service.create_pairing(
            project_id="P9",
            desktop_identity="desktop-U1",
            expires_in="10m",
            idempotency_key="pair-scope",
        )
        service.confirm_pairing(
            pairing["pairingId"],
            ticket=pairing["ticket"],
            mobile_identity="actor:U7",
            confirmation={"scope": {"projectId": "P9"}},
            idempotency_key="confirm-scope",
        )
        created = create_task(service)
        self.assertEqual(created.task_id, "task-1")
        with self.assertRaises(Forbidden):
            create_task(
                service,
                creator="actor:U8",
                client_task_id="draft-U8",
                idempotency_key="draft-U8",
            )

    def test_device_revocation_revokes_pending_approval(self):
        store, service, clock = self.make_service()
        pairing = service.create_pairing(
            project_id="P9",
            desktop_identity="desktop-U1",
            expires_in="10m",
            idempotency_key="pair-revoke",
        )
        device = service.confirm_pairing(
            pairing["pairingId"],
            ticket=pairing["ticket"],
            mobile_identity="actor:U7",
            confirmation={"scope": {"projectId": "P9"}},
            idempotency_key="confirm-revoke",
        )
        created, _run_id, approval = self._open_correction_approval(service, clock)
        self.assertEqual(approval["state"], "PENDING")
        service.revoke_device(
            device["deviceId"],
            expected_device_rev="1",
            reason="phone lost",
            actor="actor:U7",
            idempotency_key="revoke-approval",
        )
        revoked = service.get_approval(approval["approvalId"])
        self.assertEqual(revoked["state"], "REVOKED")
        self.assertEqual(revoked["approvalRev"], "2")
        with self.assertRaises(Conflict):
            service.decide_approval(
                approval_id=approval["approvalId"],
                choice="CORRECT",
                expected_task_rev=5,
                expected_approval_rev=2,
                bound_digest=approval["boundDigest"],
                actor="actor:U7",
                idempotency_key="decision-after-revoke",
            )

    def test_pairing_confirmation_binds_to_authenticated_subject(self):
        store, service, _ = self.make_service(enforce_pairing_identity=True)
        pairing = service.create_pairing(
            project_id="P9",
            desktop_identity="desktop-U1",
            expires_in="10m",
            idempotency_key="pair-bind",
        )
        with self.assertRaises(ServiceError) as unauthenticated:
            service.confirm_pairing(
                pairing["pairingId"],
                ticket=pairing["ticket"],
                mobile_identity="actor:U8",
                confirmation={},
                idempotency_key="confirm-none",
            )
        self.assertEqual(unauthenticated.exception.status, 401)
        with self.assertRaises(Forbidden):
            service.confirm_pairing(
                pairing["pairingId"],
                ticket=pairing["ticket"],
                mobile_identity="actor:U8",
                confirmation={},
                idempotency_key="confirm-wrong-subject",
                authenticated_subject="actor:U7",
            )
        device = service.confirm_pairing(
            pairing["pairingId"],
            ticket=pairing["ticket"],
            mobile_identity="actor:U8",
            confirmation={},
            idempotency_key="confirm-right-subject",
            authenticated_subject="actor:U8",
        )
        self.assertEqual(device["owner"], "actor:U8")

    def test_task_reads_require_actor_or_assigned_node_when_scoped(self):
        store, service, clock = self.make_service(enforce_device_scope=True)
        pairing = service.create_pairing(
            project_id="P9",
            desktop_identity="desktop-U1",
            expires_in="10m",
            idempotency_key="pair-read",
        )
        service.confirm_pairing(
            pairing["pairingId"],
            ticket=pairing["ticket"],
            mobile_identity="actor:U7",
            confirmation={"scope": {"projectId": "P9"}},
            idempotency_key="confirm-read",
        )
        created = create_task(service)
        self.assertEqual(
            service.list_tasks(actor="actor:U7")["items"][0]["taskId"],
            "task-1",
        )
        with self.assertRaises(ServiceError):
            service.list_tasks()
        with self.assertRaises(Forbidden):
            service.list_tasks(
                actor="actor:U7",
                creator="actor:U8",
            )
        service.heartbeat(
            "N3",
            device_version="node-1.0",
            capabilities=[{"action": "write", "mode": "IMPLEMENT"}],
            current_lease={},
            last_cursor="0",
        )
        self.assertEqual(
            service.get_task(created.task_id, actor="actor:U7")["taskId"],
            "task-1",
        )
        self.assertEqual(
            service.get_task(created.task_id, node_id="N3")["taskId"],
            "task-1",
        )
        with self.assertRaises(ServiceError) as unauthenticated:
            service.get_task(created.task_id)
        self.assertEqual(unauthenticated.exception.status, 401)
        with self.assertRaises(Forbidden):
            service.get_task(created.task_id, actor="actor:U8")
        with self.assertRaises(Forbidden):
            service.get_task(created.task_id, node_id="N4")
        self.assertEqual(
            service.get_task_events(
                created.task_id,
                actor="actor:U7",
            )["items"][0]["taskId"],
            "task-1",
        )
        self.assertEqual(
            service.get_task_events(
                created.task_id,
                node_id="N3",
            )["items"][0]["taskId"],
            "task-1",
        )
        with self.assertRaises(ServiceError):
            service.get_task_events(created.task_id)

    def test_list_tasks_filters_and_paginates(self):
        store, service, _ = self.make_service()
        create_task(service)
        create_task(
            service,
            project_id="P10",
            node_id="N4",
            creator="actor:U8",
            client_task_id="draft-2",
            idempotency_key="task-2",
        )
        page = service.list_tasks(project_id="P9")
        self.assertEqual([item["taskId"] for item in page["items"]], ["task-1"])
        page = service.list_tasks(limit=1)
        self.assertEqual(len(page["items"]), 1)
        self.assertTrue(page["hasMore"])
        second = service.list_tasks(
            after_cursor=page["nextCursor"],
            limit=1,
        )
        self.assertEqual(len(second["items"]), 1)
        self.assertNotEqual(
            page["items"][0]["taskId"],
            second["items"][0]["taskId"],
        )

    def test_hold_task_is_authorized_and_idempotent(self):
        store, service, _ = self.make_service(enforce_device_scope=True)
        pairing = service.create_pairing(
            project_id="P9",
            desktop_identity="desktop-U1",
            expires_in="10m",
            idempotency_key="pair-hold",
        )
        service.confirm_pairing(
            pairing["pairingId"],
            ticket=pairing["ticket"],
            mobile_identity="actor:U7",
            confirmation={"scope": {"projectId": "P9"}},
            idempotency_key="confirm-hold",
        )
        created = create_task(service)
        service.heartbeat(
            "N3",
            device_version="node-1.0",
            capabilities=[{"action": "write", "mode": "IMPLEMENT"}],
            current_lease={},
            last_cursor="0",
        )
        self.service_claim_and_receipt(service, created)
        held = service.hold_task(
            created.task_id,
            expected_rev=3,
            reason="policy pause",
            node_id="N3",
            idempotency_key="hold-1",
        )
        self.assertEqual(held["phase"], "HOLDING")
        self.assertEqual(held["rev"], "4")
        replay = service.hold_task(
            created.task_id,
            expected_rev=3,
            reason="policy pause",
            node_id="N3",
            idempotency_key="hold-1",
        )
        self.assertEqual(replay, held)
        with self.assertRaises(KeyReused):
            service.hold_task(
                created.task_id,
                expected_rev=3,
                reason="different",
                node_id="N3",
                idempotency_key="hold-1",
            )
        with self.assertRaises(ServiceError) as unauthenticated:
            service.hold_task(
                created.task_id,
                expected_rev=4,
                idempotency_key="hold-no-auth",
            )
        self.assertEqual(unauthenticated.exception.status, 401)

    def running_task(self, service):
        created = create_task(service)
        self.service_claim_and_receipt(service, created)
        return created

    def test_request_command_stop_queues_command_and_records_degraded_receipt(self):
        store, service, _ = self.make_service()
        created = self.running_task(service)
        result = service.request_command(
            created.task_id,
            expected_task_rev=3,
            run_id="run-1",
            epoch=1,
            kind="REQUEST_STOP",
            reason="operator requested stop",
            actor="actor:U7",
            idempotency_key="p4-stop-1",
        )
        self.assertEqual(result["taskId"], "task-1")
        self.assertEqual(result["commandId"], "cmd-2")
        self.assertEqual(result["kind"], "REQUEST_STOP")
        self.assertEqual(result["status"], "PENDING")
        self.assertEqual(result["phase"], "STOPPING")
        self.assertEqual(result["taskRev"], "4")
        self.assertEqual(result["commandUrl"], "/v1/commands/cmd-2")

        task = service.get_task(created.task_id)
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "4")
        command = service.get_command("cmd-2")
        self.assertEqual(command["kind"], "REQUEST_STOP")
        self.assertEqual(command["status"], "PENDING")
        self.assertEqual(command["runId"], "run-1")
        self.assertEqual(command["epoch"], "1")
        self.assertEqual(command["expectedPhase"], "STOPPING")
        self.assertEqual(command["targetNodeId"], "N3")
        self.assertIsNone(command["claimedBy"])
        self.assertIsNone(command["nativeReceipt"])

        row = store.query_one("SELECT * FROM commands WHERE command_id = 'cmd-2'")
        self.assertEqual(row["capability_ref"], "K1")
        self.assertEqual(row["expected_phase"], "STOPPING")
        self.assertIsNone(row["approval_id"])
        run = store.query_one("SELECT * FROM runs WHERE run_id = 'run-1'")
        self.assertEqual(run["state"], "STOP_REQUESTED")
        events = [
            event["event_type"]
            for event in store.query_all(
                "SELECT event_type FROM outbox ORDER BY outbox_id"
            )
        ]
        self.assertEqual(
            events[-3:],
            ["CommandQueued", "RunStopRequested", "TaskPhaseChanged"],
        )

        replay = service.request_command(
            created.task_id,
            expected_task_rev=3,
            run_id="run-1",
            epoch=1,
            kind="REQUEST_STOP",
            reason="operator requested stop",
            actor="actor:U7",
            idempotency_key="p4-stop-1",
        )
        self.assertEqual(replay, result)
        with self.assertRaises(KeyReused):
            service.request_command(
                created.task_id,
                expected_task_rev=3,
                run_id="run-1",
                epoch=1,
                kind="REQUEST_STOP",
                reason="different reason",
                actor="actor:U7",
                idempotency_key="p4-stop-1",
            )
        with self.assertRaises(Conflict) as in_progress:
            service.request_command(
                created.task_id,
                expected_task_rev=4,
                run_id="run-1",
                epoch=1,
                kind="REQUEST_STOP",
                reason="second stop",
                actor="actor:U7",
                idempotency_key="p4-stop-2",
            )
        self.assertEqual(in_progress.exception.code, "CONTROL_IN_PROGRESS")

        claimed = service.claim_command(
            result["commandId"],
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        self.assertEqual(claimed.run_id, "run-1")
        self.assertEqual(claimed.epoch, 1)
        receipt = service.submit_receipt(
            result["commandId"],
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="UNKNOWN",
            reason="native turn cancellation is not supported",
        )
        self.assertEqual(receipt.task_phase, "STOPPING")
        self.assertEqual(receipt.command_status, "UNKNOWN")
        self.assertEqual(service.get_task(created.task_id)["phase"], "STOPPING")
        command = service.get_command(result["commandId"])
        self.assertEqual(command["status"], "UNKNOWN")
        self.assertEqual(
            command["nativeReceipt"]["reason"],
            "native turn cancellation is not supported",
        )
        run = store.query_one("SELECT * FROM runs WHERE run_id = 'run-1'")
        self.assertEqual(run["state"], "STOP_REQUESTED")

    def test_unconfirmed_control_receipts_never_claim_cancellation(self):
        for status in ("REJECTED", "UNKNOWN", "UNSUPPORTED"):
            with self.subTest(status=status):
                store, service, _ = self.make_service()
                created = self.running_task(service)
                result = service.request_command(
                    created.task_id,
                    expected_task_rev=3,
                    run_id="run-1",
                    epoch=1,
                    kind="CANCEL_RUN",
                    reason="cancel requested",
                    actor="actor:U7",
                    idempotency_key=f"cancel-{status}",
                )
                self.assertEqual(result["phase"], "STOPPING")
                service.claim_command(
                    result["commandId"],
                    node_id="N3",
                    capability_ref="K1",
                    expected_epoch=1,
                )
                receipt = service.submit_receipt(
                    result["commandId"],
                    run_id="run-1",
                    epoch=1,
                    receipt_seq="1",
                    status=status,
                    reason="native turn cancellation is not supported",
                )
                self.assertEqual(receipt.command_status, status)
                self.assertEqual(receipt.task_phase, "STOPPING")
                self.assertEqual(
                    service.get_task(created.task_id)["phase"],
                    "STOPPING",
                )
                run = store.query_one("SELECT * FROM runs WHERE run_id = 'run-1'")
                self.assertEqual(run["state"], "STOP_REQUESTED")

    def test_confirmed_stop_receipt_cancels_task_and_closes_run(self):
        for kind in ("REQUEST_STOP", "CANCEL_RUN"):
            with self.subTest(kind=kind):
                store, service, _ = self.make_service()
                created = self.running_task(service)
                result = service.request_command(
                    created.task_id,
                    expected_task_rev=3,
                    run_id="run-1",
                    epoch=1,
                    kind=kind,
                    reason="confirmed stop",
                    actor="actor:U7",
                    idempotency_key=f"stop-{kind}",
                )
                self.assertEqual(result["phase"], "STOPPING")
                claimed = service.claim_command(
                    result["commandId"],
                    node_id="N3",
                    capability_ref="K1",
                    expected_epoch=1,
                )
                receipt = service.submit_receipt(
                    result["commandId"],
                    run_id=claimed.run_id,
                    epoch=claimed.epoch,
                    receipt_seq="1",
                    status="APPLIED",
                    native_ref="native:stop-confirmed",
                )
                self.assertEqual(receipt.task_phase, "CANCELLED")
                self.assertEqual(receipt.task_rev, "5")
                self.assertEqual(receipt.command_status, "APPLIED")
                self.assertEqual(
                    service.get_task(created.task_id)["phase"],
                    "CANCELLED",
                )
                command = service.get_command(result["commandId"])
                self.assertEqual(command["status"], "APPLIED")
                self.assertEqual(
                    command["nativeReceipt"]["nativeRef"],
                    "native:stop-confirmed",
                )
                run = store.query_one("SELECT * FROM runs WHERE run_id = 'run-1'")
                self.assertEqual(run["state"], "CLOSED")

    def test_request_command_validates_without_side_effects(self):
        store, service, _ = self.make_service()
        created = self.running_task(service)
        commands_before = store.query_one(
            "SELECT COUNT(*) AS n FROM commands"
        )["n"]
        outbox_before = store.query_one(
            "SELECT COUNT(*) AS n FROM outbox"
        )["n"]
        cases = (
            (
                dict(
                    expected_task_rev=2,
                    run_id="run-1",
                    epoch=1,
                    kind="REQUEST_STOP",
                    reason="stale revision",
                ),
                Conflict,
                "REV_CONFLICT",
                409,
            ),
            (
                dict(
                    expected_task_rev=3,
                    run_id="run-999",
                    epoch=1,
                    kind="REQUEST_STOP",
                    reason="stale run",
                ),
                Conflict,
                "RUN_CONFLICT",
                409,
            ),
            (
                dict(
                    expected_task_rev=3,
                    run_id="run-1",
                    epoch=2,
                    kind="REQUEST_STOP",
                    reason="stale epoch",
                ),
                Conflict,
                "EPOCH_STALE",
                412,
            ),
            (
                dict(
                    expected_task_rev=3,
                    run_id="run-1",
                    epoch=1,
                    kind="HOLD_WORKFLOW",
                    reason="unsupported kind",
                ),
                Unsupported,
                "UNSUPPORTED",
                422,
            ),
            (
                dict(
                    expected_task_rev=3,
                    run_id="run-1",
                    epoch=1,
                    kind="START_RUN",
                    reason="must come from A3",
                ),
                Unsupported,
                "UNSUPPORTED",
                422,
            ),
            (
                dict(
                    expected_task_rev=3,
                    run_id="run-1",
                    epoch=1,
                    kind="REQUEST_STOP",
                    reason="",
                ),
                ValidationError,
                "INVALID_REQUEST",
                400,
            ),
        )
        for index, (kwargs, error_type, code, status) in enumerate(cases):
            with self.subTest(kind=kwargs["kind"], code=code):
                with self.assertRaises(error_type) as raised:
                    service.request_command(
                        created.task_id,
                        idempotency_key=f"invalid-{index}",
                        actor="actor:U7",
                        **kwargs,
                    )
                self.assertEqual(raised.exception.code, code)
                self.assertEqual(raised.exception.status, status)

        self.assertEqual(
            store.query_one("SELECT COUNT(*) AS n FROM commands")["n"],
            commands_before,
        )
        self.assertEqual(
            store.query_one("SELECT COUNT(*) AS n FROM outbox")["n"],
            outbox_before,
        )
        self.assertEqual(
            store.query_one(
                "SELECT COUNT(*) AS n FROM idempotency_keys "
                "WHERE scope = 'P4:request_command'"
            )["n"],
            0,
        )
        task = service.get_task(created.task_id)
        self.assertEqual(task["phase"], "RUNNING")
        self.assertEqual(task["rev"], "3")

        store2, service2, _ = self.make_service()
        queued = create_task(service2)
        with self.assertRaises(Conflict) as no_run:
            service2.request_command(
                queued.task_id,
                expected_task_rev=1,
                run_id="run-1",
                epoch=1,
                kind="REQUEST_STOP",
                reason="no run yet",
                actor="actor:U7",
                idempotency_key="queued-stop",
            )
        self.assertEqual(no_run.exception.code, "NO_ACTIVE_RUN")
        self.assertEqual(service2.get_task(queued.task_id)["phase"], "QUEUED")

    def test_request_replan_waits_for_decision_and_supersedes_approval(self):
        store, service, _ = self.make_service()
        created = self.running_task(service)
        with self.assertRaises(Conflict) as invalid:
            service.request_command(
                created.task_id,
                expected_task_rev=3,
                run_id="run-1",
                epoch=1,
                kind="REQUEST_REPLAN",
                reason="replan while running",
                actor="actor:U7",
                idempotency_key="replan-running",
            )
        self.assertEqual(invalid.exception.code, "INVALID_TASK_STATE")

        held = service.hold_task(
            created.task_id,
            expected_rev=3,
            reason="policy hold",
        )
        self.assertEqual(held["phase"], "HOLDING")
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
            idempotency_key="open-replan",
        )
        self.assertEqual(approval["state"], "PENDING")
        self.assertEqual(approval["taskRev"], "5")

        result = service.request_command(
            created.task_id,
            expected_task_rev=5,
            run_id="run-1",
            epoch=1,
            kind="REQUEST_REPLAN",
            reason="need a new plan",
            actor="actor:U7",
            idempotency_key="replan-1",
        )
        self.assertEqual(result["phase"], "WAITING_DECISION")
        self.assertEqual(result["taskRev"], "6")
        command = service.get_command(result["commandId"])
        self.assertEqual(command["kind"], "REQUEST_REPLAN")
        self.assertEqual(command["status"], "PENDING")
        self.assertEqual(command["runId"], "run-1")
        self.assertEqual(command["epoch"], "1")
        self.assertEqual(command["expectedPhase"], "WAITING_DECISION")
        self.assertEqual(command["targetNodeId"], "N3")
        superseded = service.get_approval(approval["approvalId"])
        self.assertEqual(superseded["state"], "SUPERSEDED")
        self.assertEqual(superseded["approvalRev"], "2")
        events = [
            event["event_type"]
            for event in store.query_all(
                "SELECT event_type FROM outbox ORDER BY outbox_id"
            )
        ]
        self.assertIn("ApprovalSuperseded", events)

        claimed = service.claim_command(
            result["commandId"],
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        receipt = service.submit_receipt(
            result["commandId"],
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
            native_ref="native:replan",
        )
        self.assertEqual(receipt.task_phase, "WAITING_DECISION")
        self.assertEqual(receipt.command_status, "APPLIED")
        task = service.get_task(created.task_id)
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["rev"], "6")
        run = store.query_one("SELECT * FROM runs WHERE run_id = 'run-1'")
        self.assertEqual(run["state"], "ACTIVE")

    def test_request_replan_from_holding_moves_to_waiting_decision(self):
        store, service, _ = self.make_service()
        created = self.running_task(service)
        held = service.hold_task(
            created.task_id,
            expected_rev=3,
            reason="policy hold",
        )
        self.assertEqual(held["phase"], "HOLDING")
        result = service.request_command(
            created.task_id,
            expected_task_rev=4,
            run_id="run-1",
            epoch=1,
            kind="REQUEST_REPLAN",
            reason="replan before approval",
            actor="actor:U7",
            idempotency_key="replan-hold",
        )
        self.assertEqual(result["phase"], "WAITING_DECISION")
        self.assertEqual(result["taskRev"], "5")
        self.assertEqual(
            service.get_task(created.task_id)["phase"],
            "WAITING_DECISION",
        )

    def test_request_command_authorization_matches_hold_and_read(self):
        store, service, _ = self.make_service(enforce_device_scope=True)
        pairing = service.create_pairing(
            project_id="P9",
            desktop_identity="desktop-U1",
            expires_in="10m",
            idempotency_key="pair-command",
        )
        service.confirm_pairing(
            pairing["pairingId"],
            ticket=pairing["ticket"],
            mobile_identity="actor:U7",
            confirmation={"scope": {"projectId": "P9"}},
            idempotency_key="confirm-command",
        )
        first = self.running_task(service)
        with self.assertRaises(ServiceError) as unauthenticated:
            service.request_command(
                first.task_id,
                expected_task_rev=3,
                run_id="run-1",
                epoch=1,
                kind="REQUEST_STOP",
                reason="no credentials",
                idempotency_key="p4-no-auth",
            )
        self.assertEqual(unauthenticated.exception.status, 401)
        with self.assertRaises(Forbidden):
            service.request_command(
                first.task_id,
                expected_task_rev=3,
                run_id="run-1",
                epoch=1,
                kind="REQUEST_STOP",
                reason="other actor",
                actor="actor:U8",
                idempotency_key="p4-other-actor",
            )
        with self.assertRaises(Forbidden):
            service.request_command(
                first.task_id,
                expected_task_rev=3,
                run_id="run-1",
                epoch=1,
                kind="REQUEST_STOP",
                reason="unassigned node",
                node_id="N4",
                idempotency_key="p4-other-node",
            )
        by_actor = service.request_command(
            first.task_id,
            expected_task_rev=3,
            run_id="run-1",
            epoch=1,
            kind="REQUEST_STOP",
            reason="creator actor stop",
            actor="actor:U7",
            idempotency_key="p4-creator",
        )
        self.assertEqual(by_actor["phase"], "STOPPING")

        second = create_task(
            service,
            client_task_id="draft-second",
            idempotency_key="second-task",
        )
        claimed = service.claim_command(
            second.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        service.submit_receipt(
            second.command_id,
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        by_node = service.request_command(
            second.task_id,
            expected_task_rev=3,
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            kind="REQUEST_STOP",
            reason="assigned node stop",
            node_id="N3",
            idempotency_key="p4-node",
        )
        self.assertEqual(by_node["phase"], "STOPPING")

    def test_project_claims_header_parser_contract(self):
        self.assertIsNone(parse_project_claims_header(None))
        self.assertEqual(parse_project_claims_header(""), frozenset())
        self.assertEqual(parse_project_claims_header("   "), frozenset())
        self.assertEqual(parse_project_claims_header("P9"), frozenset({"P9"}))
        self.assertEqual(
            parse_project_claims_header(" P9 , P10 , P9, "),
            frozenset({"P9", "P10"}),
        )
        self.assertEqual(
            parse_project_claims_header('["P9", "P10"]'),
            frozenset({"P9", "P10"}),
        )
        self.assertEqual(parse_project_claims_header("[]"), frozenset())
        for raw in ("*", "P9,*", '["P9", 7]', '["P9"', '{"P9": true}', "P9,\x01"):
            with self.subTest(raw=raw):
                with self.assertRaises(ServiceError) as error:
                    parse_project_claims_header(raw)
                self.assertEqual(error.exception.code, "INVALID_PROJECT_CLAIMS")
                self.assertEqual(error.exception.status, 400)

    def test_project_claims_authorize_task_hold_and_approval_without_device(self):
        store, service, clock = self.make_service(enforce_device_scope=True)
        principal = Principal("actor:U7", frozenset({"P9"}))
        created = create_task(service, principal=principal)
        self.assertEqual(created.task_id, "task-1")
        self.assertEqual(
            service.get_task(created.task_id, principal=principal)["creator"],
            "actor:U7",
        )

        self.assertEqual(
            [item["taskId"] for item in service.list_tasks(principal=principal)["items"]],
            ["task-1"],
        )
        self.assertEqual(
            service.get_task(created.task_id, principal=principal)["taskId"],
            "task-1",
        )
        self.assertEqual(
            service.get_task_events(created.task_id, principal=principal)["items"][0][
                "taskId"
            ],
            "task-1",
        )

        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        service.submit_receipt(
            created.command_id,
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        held = service.hold_task(
            created.task_id,
            expected_rev=3,
            reason="policy hold with project claims",
            principal=principal,
            idempotency_key="claims-hold",
        )
        self.assertEqual(held["phase"], "HOLDING")
        self.assertEqual(held["rev"], "4")

        expires_at = "2026-12-22T09:15:00Z"
        approval = service.open_approval(
            run_id=claimed.run_id,
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(
                claimed.run_id,
                expires_at=expires_at,
            ),
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key="claims-open",
        )
        decision = service.decide_approval(
            approval_id=approval["approvalId"],
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            reason="keep scope with project claims",
            principal=principal,
            idempotency_key="claims-decision",
        )
        self.assertEqual(decision["taskPhase"], "CORRECTING")
        self.assertEqual(decision["taskRev"], "6")
        self.assertEqual(decision["commandId"], "cmd-2")
        self.assertEqual(
            service.get_approval(approval["approvalId"])["actor"],
            "actor:U7",
        )

    def test_project_claims_authorize_p4_and_goal_revision_without_device(self):
        store, service, clock = self.make_service(enforce_device_scope=True)
        principal = Principal("actor:U7", frozenset({"P9"}))
        created = create_task(service, principal=principal)
        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        service.submit_receipt(
            created.command_id,
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        command = service.request_command(
            created.task_id,
            expected_task_rev=3,
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            kind="REQUEST_STOP",
            reason="stop with project claims",
            principal=principal,
            idempotency_key="claims-stop",
        )
        self.assertEqual(command["phase"], "STOPPING")
        self.assertEqual(command["taskRev"], "4")

        second = create_task(
            service,
            principal=principal,
            client_task_id="draft-goal",
            idempotency_key="draft-goal",
        )
        second_claim = service.claim_command(
            second.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        service.submit_receipt(
            second.command_id,
            run_id=second_claim.run_id,
            epoch=second_claim.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        held = service.hold_task(
            second.task_id,
            expected_rev=3,
            reason="hold before revision",
            principal=principal,
            idempotency_key="claims-hold-2",
        )
        self.assertEqual(held["phase"], "HOLDING")
        goal = p2_request()["goal"]
        goal["instructionRef"] = "user-message:T42:instruction-claims"
        revision = service.revise_goal(
            second.task_id,
            expected_task_rev=4,
            parent_goal_version="1",
            goal=goal,
            reason="revise with project claims",
            principal=principal,
            idempotency_key="claims-goal",
        )
        self.assertEqual(revision["phase"], "QUEUED")
        self.assertEqual(revision["goalVersion"], "2")
        self.assertEqual(revision["taskRev"], "5")

    def test_project_claims_deny_unlisted_projects_and_filter_lists_and_reads(self):
        store, service, clock = self.make_service(enforce_device_scope=True)
        all_claims = Principal("actor:U7", frozenset({"P9", "P10"}))
        p9_only = Principal("actor:U7", frozenset({"P9"}))
        first = create_task(service, principal=all_claims)
        second = create_task(
            service,
            principal=all_claims,
            project_id="P10",
            node_id="N4",
            client_task_id="draft-P10",
            idempotency_key="draft-P10",
        )

        self.assertEqual(
            [item["taskId"] for item in service.list_tasks(principal=p9_only)["items"]],
            ["task-1"],
        )
        self.assertEqual(
            [
                item["taskId"]
                for item in service.list_tasks(
                    principal=p9_only,
                    project_id="P9",
                )["items"]
            ],
            ["task-1"],
        )
        with self.assertRaises(Forbidden):
            service.list_tasks(principal=p9_only, project_id="P10")
        with self.assertRaises(Forbidden):
            service.get_task(second.task_id, principal=p9_only)
        with self.assertRaises(Forbidden):
            service.get_task_events(second.task_id, principal=p9_only)
        with self.assertRaises(Forbidden):
            create_task(
                service,
                principal=p9_only,
                project_id="P10",
                client_task_id="draft-P10b",
                idempotency_key="draft-P10b",
            )
        with self.assertRaises(Forbidden):
            service.hold_task(
                second.task_id,
                expected_rev=1,
                reason="unlisted project hold",
                principal=p9_only,
                idempotency_key="hold-unlisted",
            )
        with self.assertRaises(Forbidden):
            service.revise_goal(
                second.task_id,
                expected_task_rev=1,
                parent_goal_version="1",
                goal=goal_with_acceptance_refs("AC01"),
                reason="unlisted project revision",
                principal=p9_only,
                idempotency_key="goal-unlisted",
            )

        self.assertEqual(
            [
                item["taskId"]
                for item in service.list_tasks(principal=all_claims)["items"]
            ],
            ["task-2", "task-1"],
        )
        self.assertEqual(
            [
                item["taskId"]
                for item in service.list_tasks(
                    principal=all_claims,
                    project_id="P10",
                )["items"]
            ],
            ["task-2"],
        )
        self.assertEqual(
            service.get_task(second.task_id, principal=all_claims)["taskId"],
            "task-2",
        )
        self.assertEqual(
            service.get_task_events(second.task_id, principal=all_claims)["items"][0][
                "taskId"
            ],
            "task-2",
        )

        other_actor = Principal("actor:U8", frozenset({"P9"}))
        with self.assertRaises(Forbidden):
            service.get_task(first.task_id, principal=other_actor)
        self.assertEqual(service.list_tasks(principal=other_actor)["items"], [])

        # Claims are per-request context and never leak into later calls.
        with self.assertRaises(Forbidden):
            service.get_task(first.task_id, principal=Principal("actor:U7", None))
        with self.assertRaises(Forbidden):
            service.get_task(first.task_id, principal=Principal("actor:U7", frozenset()))
        self.assertEqual(
            service.list_tasks(principal=Principal("actor:U7", frozenset()))["items"],
            [],
        )
        with self.assertRaises(Forbidden):
            service.get_task(
                first.task_id,
                actor="actor:U8",
                principal=Principal("actor:U7", frozenset({"P9"})),
            )

    def test_no_project_claims_falls_back_to_active_device_binding(self):
        store, service, clock = self.make_service(enforce_device_scope=True)
        with self.assertRaises(Forbidden):
            create_task(service)

        pairing = service.create_pairing(
            project_id="P9",
            desktop_identity="desktop-U1",
            expires_in="10m",
            idempotency_key="pair-claims-fallback",
        )
        service.confirm_pairing(
            pairing["pairingId"],
            ticket=pairing["ticket"],
            mobile_identity="actor:U7",
            confirmation={"scope": {"projectId": "P9"}},
            idempotency_key="confirm-claims-fallback",
        )
        created = create_task(service)
        self.assertEqual(created.task_id, "task-1")
        self.assertEqual(
            service.list_tasks(actor="actor:U7")["items"][0]["taskId"],
            "task-1",
        )
        self.assertEqual(
            service.get_task(created.task_id, actor="actor:U7")["taskId"],
            "task-1",
        )
        self.assertEqual(
            service.get_task(
                created.task_id,
                actor="actor:U7",
                principal=Principal("actor:U7", None),
            )["taskId"],
            "task-1",
        )
        with self.assertRaises(Forbidden):
            service.list_tasks(actor="actor:U7", project_id="P10")

        # Claims are authoritative when present, even with an active device.
        with self.assertRaises(Forbidden):
            create_task(
                service,
                principal=Principal("actor:U7", frozenset({"P10"})),
                client_task_id="draft-claim-mismatch",
                idempotency_key="draft-claim-mismatch",
            )
        with self.assertRaises(Forbidden):
            create_task(
                service,
                principal=Principal("actor:U7", frozenset()),
                client_task_id="draft-claim-empty",
                idempotency_key="draft-claim-empty",
            )

        # A listed claim allows a project without a device binding, and
        # device-fallback list reads stay scoped to device-bound projects.
        other_project = create_task(
            service,
            principal=Principal("actor:U7", frozenset({"P10"})),
            project_id="P10",
            node_id="N4",
            client_task_id="draft-claim-p10",
            idempotency_key="draft-claim-p10",
        )
        self.assertEqual(other_project.task_id, "task-2")
        self.assertEqual(
            [
                item["taskId"]
                for item in service.list_tasks(
                    principal=Principal("actor:U7", frozenset({"P10"}))
                )["items"]
            ],
            ["task-2"],
        )
        self.assertEqual(
            [
                item["taskId"]
                for item in service.list_tasks(actor="actor:U7")["items"]
            ],
            ["task-1"],
        )

    def test_store_context_manifest_is_digest_stable_and_persisted(self):
        store, service, clock = self.make_service()
        created = create_task(service)
        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        manifest = context_manifest()
        result = service.store_context_manifest(
            "run-1",
            manifest=manifest,
            command_id="cmd-1",
            idempotency_key="manifest-1",
        )
        self.assertEqual(result["manifestId"], "manifest-1")
        self.assertEqual(result["taskId"], "task-1")
        self.assertEqual(result["runId"], "run-1")
        self.assertEqual(result["commandId"], "cmd-1")
        self.assertEqual(result["goalVersion"], "1")
        self.assertEqual(result["p0Digest"], manifest["p0Digest"])
        self.assertEqual(
            result["manifestDigest"],
            node_manifest_digest(manifest),
        )
        self.assertEqual(result["createdAt"], "2026-12-22T09:00:00Z")

        row = store.query_one(
            "SELECT * FROM context_manifests WHERE manifest_id = 'manifest-1'"
        )
        self.assertEqual(row["run_id"], "run-1")
        self.assertEqual(row["task_id"], "task-1")
        self.assertEqual(row["command_id"], "cmd-1")
        self.assertEqual(row["goal_version"], "1")
        self.assertEqual(row["p0_digest"], manifest["p0Digest"])
        self.assertEqual(row["manifest_digest"], node_manifest_digest(manifest))
        self.assertEqual(row["created_at"], "2026-12-22T09:00:00Z")
        self.assertEqual(json.loads(row["manifest_json"]), manifest)

        # Audit upload does not advance task/run state.
        task = service.get_task(created.task_id)
        self.assertEqual(task["phase"], "PREPARING")
        self.assertEqual(task["rev"], "2")
        run = store.query_one(
            "SELECT * FROM runs WHERE run_id = 'run-1'"
        )
        self.assertEqual(run["state"], "STARTING")

        # createdAt is excluded from the digest; a different key records a
        # separate audit row with the same digest.
        second = service.store_context_manifest(
            "run-1",
            manifest=context_manifest(created_at="2026-12-22T10:00:00Z"),
            command_id="cmd-1",
            idempotency_key="manifest-2",
        )
        self.assertNotEqual(second["manifestId"], result["manifestId"])
        self.assertEqual(second["manifestDigest"], result["manifestDigest"])
        self.assertEqual(second["createdAt"], "2026-12-22T09:00:00Z")
        self.assertEqual(
            store.query_one(
                "SELECT COUNT(*) AS n FROM context_manifests"
            )["n"],
            2,
        )

        third = service.store_context_manifest(
            "run-1",
            manifest=context_manifest(
                plan_ref="S1",
                p0_digest="sha256:p0-alt",
            ),
            idempotency_key="manifest-3",
        )
        self.assertIsNone(third["commandId"])
        row3 = store.query_one(
            "SELECT * FROM context_manifests WHERE manifest_id = ?",
            (third["manifestId"],),
        )
        self.assertIsNone(row3["command_id"])

    def test_store_context_manifest_validation_and_version_conflict(self):
        store, service, _ = self.make_service()
        created = create_task(service)
        service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        base = context_manifest()
        invalid_manifests = [
            (
                "missing p0Digest",
                {key: value for key, value in base.items() if key != "p0Digest"},
            ),
            ("empty p0Digest", {**base, "p0Digest": "   "}),
            ("missing includedEvidence", {
                key: value
                for key, value in base.items()
                if key != "includedEvidence"
            }),
            ("empty includedEvidence", {**base, "includedEvidence": []}),
            (
                "invalid included kind",
                {
                    **base,
                    "includedEvidence": [
                        {"kind": "UNKNOWN", "ref": "goal:1"}
                    ],
                },
            ),
            (
                "missing renderer",
                {key: value for key, value in base.items() if key != "renderer"},
            ),
            (
                "negative token estimate",
                {
                    **base,
                    "tokenEstimate": {"method": "m", "value": -1},
                },
            ),
            (
                "invalid omitted reason",
                {
                    **base,
                    "omittedEntries": [{"ref": "x", "reason": "OTHER"}],
                },
            ),
            ("unknown property", {**base, "extra": True}),
            ("invalid createdAt", {**base, "createdAt": "yesterday"}),
        ]
        for index, (label, manifest) in enumerate(invalid_manifests):
            with self.subTest(label=label):
                with self.assertRaises(ValidationError):
                    service.store_context_manifest(
                        "run-1",
                        manifest=manifest,
                        idempotency_key=f"invalid-{index}",
                    )
        with self.assertRaises(ValidationError):
            service.store_context_manifest(
                "run-1",
                manifest=["not", "an", "object"],  # type: ignore[arg-type]
                idempotency_key="invalid-type",
            )
        with self.assertRaises(ValidationError):
            service.store_context_manifest(
                "run-1",
                manifest=base,
                command_id="   ",
                idempotency_key="invalid-command",
            )
        with self.assertRaises(ValidationError):
            service.store_context_manifest(
                "",
                manifest=base,
                idempotency_key="invalid-run",
            )
        self.assertEqual(
            store.query_one(
                "SELECT COUNT(*) AS n FROM context_manifests"
            )["n"],
            0,
        )

        with self.assertRaises(Conflict) as mismatch:
            service.store_context_manifest(
                "run-1",
                manifest=context_manifest(goal_version="2"),
                idempotency_key="goal-mismatch",
            )
        self.assertEqual(mismatch.exception.code, "GOAL_VERSION_CONFLICT")
        self.assertEqual(mismatch.exception.status, 409)
        with self.assertRaises(NotFound):
            service.store_context_manifest(
                "run-999",
                manifest=base,
                idempotency_key="missing-run",
            )
        self.assertEqual(
            store.query_one(
                "SELECT COUNT(*) AS n FROM context_manifests"
            )["n"],
            0,
        )
        stored = service.store_context_manifest(
            "run-1",
            manifest=base,
            idempotency_key="after-invalid",
        )
        self.assertEqual(stored["manifestId"], "manifest-1")

    def test_store_context_manifest_is_idempotent_and_rejects_key_reuse(self):
        store, service, _ = self.make_service()
        created = create_task(service)
        service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        manifest = context_manifest()
        first = service.store_context_manifest(
            "run-1",
            manifest=manifest,
            command_id="cmd-1",
            idempotency_key="manifest-replay",
        )
        second = service.store_context_manifest(
            "run-1",
            manifest=manifest,
            command_id="cmd-1",
            idempotency_key="manifest-replay",
        )
        self.assertEqual(second, first)
        self.assertEqual(
            store.query_one(
                "SELECT COUNT(*) AS n FROM context_manifests"
            )["n"],
            1,
        )
        # Wall-clock manifest.createdAt is excluded from the idempotency
        # digest, so a rebuilt retry with the same semantic manifest replays.
        rebuilt = service.store_context_manifest(
            "run-1",
            manifest=context_manifest(created_at="2026-12-22T10:00:00Z"),
            command_id="cmd-1",
            idempotency_key="manifest-replay",
        )
        self.assertEqual(rebuilt, first)
        with self.assertRaises(KeyReused):
            service.store_context_manifest(
                "run-1",
                manifest=context_manifest(plan_ref="S2"),
                command_id="cmd-1",
                idempotency_key="manifest-replay",
            )
        with self.assertRaises(KeyReused):
            service.store_context_manifest(
                "run-1",
                manifest=manifest,
                command_id="cmd-2",
                idempotency_key="manifest-replay",
            )
        self.assertEqual(
            store.query_one(
                "SELECT COUNT(*) AS n FROM context_manifests"
            )["n"],
            1,
        )

    def test_list_context_manifests_orders_filters_and_paginates(self):
        store, service, _ = self.make_service()
        created = create_task(service)
        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        first = service.store_context_manifest(
            "run-1",
            manifest=context_manifest(plan_ref="S1"),
            command_id="cmd-1",
            idempotency_key="list-1",
        )
        second = service.store_context_manifest(
            "run-1",
            manifest=context_manifest(
                plan_ref="S1",
                p0_digest="sha256:p0-list-2",
            ),
            command_id="cmd-1",
            idempotency_key="list-2",
        )
        third = service.store_context_manifest(
            "run-1",
            manifest=context_manifest(
                plan_ref="S1",
                p0_digest="sha256:p0-list-3",
            ),
            idempotency_key="list-3",
        )
        other_task = create_task(
            service,
            client_task_id="draft-list-2",
            idempotency_key="task-list-2",
        )
        other_claim = service.claim_command(
            other_task.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        other = service.store_context_manifest(
            other_claim.run_id,
            manifest=context_manifest(),
            idempotency_key="list-4",
        )

        page = service.list_context_manifests(created.task_id, limit=2)
        self.assertEqual(
            [item["manifestId"] for item in page["items"]],
            [first["manifestId"], second["manifestId"]],
        )
        self.assertTrue(page["hasMore"])
        self.assertEqual(page["nextCursor"], "2")
        self.assertEqual(
            page["items"][0]["manifest"],
            context_manifest(plan_ref="S1"),
        )
        self.assertEqual(page["items"][0]["commandId"], "cmd-1")
        self.assertEqual(
            page["items"][0]["manifestDigest"],
            first["manifestDigest"],
        )
        next_page = service.list_context_manifests(
            created.task_id,
            after_cursor=page["nextCursor"],
            limit=2,
        )
        self.assertEqual(
            [item["manifestId"] for item in next_page["items"]],
            [third["manifestId"]],
        )
        self.assertFalse(next_page["hasMore"])
        empty_page = service.list_context_manifests(
            created.task_id,
            after_cursor=next_page["nextCursor"],
        )
        self.assertEqual(empty_page["items"], [])
        self.assertFalse(empty_page["hasMore"])

        filtered = service.list_context_manifests(
            created.task_id,
            run_id="run-1",
        )
        self.assertEqual(
            [item["manifestId"] for item in filtered["items"]],
            [
                first["manifestId"],
                second["manifestId"],
                third["manifestId"],
            ],
        )
        self.assertEqual(
            service.list_context_manifests(
                created.task_id,
                run_id=other_claim.run_id,
            )["items"],
            [],
        )
        self.assertEqual(
            [item["manifestId"] for item in service.list_context_manifests(
                other_task.task_id
            )["items"]],
            [other["manifestId"]],
        )
        with self.assertRaises(ValidationError):
            service.list_context_manifests(
                created.task_id,
                after_cursor="abc",
            )
        with self.assertRaises(ValidationError):
            service.list_context_manifests(created.task_id, limit=0)
        with self.assertRaises(ValidationError):
            service.list_context_manifests(created.task_id, limit=101)
        with self.assertRaises(ValidationError):
            service.list_context_manifests(created.task_id, run_id="")
        with self.assertRaises(NotFound):
            service.list_context_manifests("task-missing")

    def test_list_context_manifests_enforces_scope_claims_and_owner(self):
        store, service, _ = self.make_service(enforce_device_scope=True)
        principal = Principal("actor:U7", frozenset({"P9"}))
        created = create_task(service, principal=principal)
        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        stored = service.store_context_manifest(
            "run-1",
            manifest=context_manifest(),
            command_id="cmd-1",
            idempotency_key="auth-list-1",
        )
        page = service.list_context_manifests(
            created.task_id,
            principal=principal,
        )
        self.assertEqual(
            [item["manifestId"] for item in page["items"]],
            [stored["manifestId"]],
        )
        with self.assertRaises(Forbidden):
            service.list_context_manifests(
                created.task_id,
                principal=Principal("actor:U7", frozenset({"P10"})),
            )
        with self.assertRaises(ServiceError) as unauthenticated:
            service.list_context_manifests(created.task_id)
        self.assertEqual(unauthenticated.exception.status, 401)
        with self.assertRaises(Forbidden):
            service.list_context_manifests(
                created.task_id,
                principal=Principal("actor:U8", frozenset({"P9"})),
            )
        self.assertEqual(
            [
                item["manifestId"]
                for item in service.list_context_manifests(
                    created.task_id,
                    node_id="N3",
                )["items"]
            ],
            [stored["manifestId"]],
        )
        with self.assertRaises(Forbidden):
            service.list_context_manifests(created.task_id, node_id="N4")
        self.assertEqual(
            [
                item["manifestId"]
                for item in service.list_context_manifests(
                    created.task_id,
                    run_id=claimed.run_id,
                    principal=principal,
                )["items"]
            ],
            [stored["manifestId"]],
        )

        pairing = service.create_pairing(
            project_id="P9",
            desktop_identity="desktop-U1",
            expires_in="10m",
            idempotency_key="pair-manifest-list",
        )
        service.confirm_pairing(
            pairing["pairingId"],
            ticket=pairing["ticket"],
            mobile_identity="actor:U7",
            confirmation={"scope": {"projectId": "P9"}},
            idempotency_key="confirm-manifest-list",
        )
        fallback = service.list_context_manifests(
            created.task_id,
            actor="actor:U7",
        )
        self.assertEqual(
            [item["manifestId"] for item in fallback["items"]],
            [stored["manifestId"]],
        )

    def test_interrupted_start_run_receipts_during_stopping_record_only(self):
        for status in ("APPLIED", "REJECTED", "UNKNOWN"):
            with self.subTest(status=status):
                store, service, clock = self.make_service()
                created = create_task(service)
                claimed = service.claim_command(
                    created.command_id,
                    node_id="N3",
                    capability_ref="K1",
                )
                stop = service.request_command(
                    created.task_id,
                    expected_task_rev=2,
                    run_id=claimed.run_id,
                    epoch=claimed.epoch,
                    kind="REQUEST_STOP",
                    reason="operator stop while starting",
                    actor="actor:U7",
                    idempotency_key=f"interrupted-start-{status}",
                )
                task = service.get_task(created.task_id)
                self.assertEqual(task["phase"], "STOPPING")
                self.assertEqual(task["rev"], "3")
                self.assertEqual(task["currentRunEpoch"], "1")
                self.assertEqual(
                    task["latestControlCommand"]["commandId"],
                    stop["commandId"],
                )
                self.assertEqual(
                    task["latestControlCommand"]["status"],
                    "PENDING",
                )
                run_before = store.query_one(
                    "SELECT * FROM runs WHERE run_id = ?",
                    (claimed.run_id,),
                )
                self.assertEqual(run_before["state"], "STOP_REQUESTED")
                lease_before = store.query_one(
                    "SELECT * FROM leases WHERE task_id = ?",
                    (created.task_id,),
                )
                phase_events_before = store.query_one(
                    "SELECT COUNT(*) AS n FROM outbox "
                    "WHERE event_type = 'TaskPhaseChanged'"
                )["n"]

                receipt = service.submit_receipt(
                    created.command_id,
                    run_id=claimed.run_id,
                    epoch=claimed.epoch,
                    receipt_seq="1",
                    status=status,
                    native_ref="native:interrupted-start",
                    reason="turn interrupted while starting",
                )
                self.assertEqual(receipt.task_phase, "STOPPING")
                self.assertEqual(receipt.task_rev, "3")
                self.assertEqual(receipt.command_status, status)
                self.assertEqual(
                    store.query_one(
                        "SELECT COUNT(*) AS n FROM outbox "
                        "WHERE event_type = 'TaskPhaseChanged'"
                    )["n"],
                    phase_events_before,
                )
                task = service.get_task(created.task_id)
                self.assertEqual(task["phase"], "STOPPING")
                self.assertEqual(task["rev"], "3")
                self.assertEqual(task["currentRunId"], claimed.run_id)
                self.assertEqual(task["currentRunEpoch"], "1")
                self.assertEqual(
                    task["latestControlCommand"]["status"],
                    "PENDING",
                )
                command = service.get_command(created.command_id)
                self.assertEqual(command["status"], status)
                self.assertEqual(
                    command["nativeReceipt"]["nativeRef"],
                    "native:interrupted-start",
                )
                self.assertEqual(
                    command["nativeReceipt"]["reason"],
                    "turn interrupted while starting",
                )
                run_after = store.query_one(
                    "SELECT * FROM runs WHERE run_id = ?",
                    (claimed.run_id,),
                )
                self.assertEqual(run_after["state"], "STOP_REQUESTED")
                self.assertEqual(
                    dict(
                        store.query_one(
                            "SELECT * FROM leases WHERE task_id = ?",
                            (created.task_id,),
                        )
                    ),
                    dict(lease_before),
                )

                # Same-command replay is idempotent; a different terminal
                # status is rejected.
                replay = service.submit_receipt(
                    created.command_id,
                    run_id=claimed.run_id,
                    epoch=claimed.epoch,
                    receipt_seq="1",
                    status=status,
                    native_ref="native:interrupted-start",
                    reason="turn interrupted while starting",
                )
                self.assertEqual(replay, receipt)
                other_status = (
                    "REJECTED" if status != "REJECTED" else "UNKNOWN"
                )
                with self.assertRaises(Conflict) as final:
                    service.submit_receipt(
                        created.command_id,
                        run_id=claimed.run_id,
                        epoch=claimed.epoch,
                        receipt_seq="2",
                        status=other_status,
                    )
                self.assertEqual(final.exception.code, "COMMAND_FINAL")

                # The control command can still be claimed and confirmed.
                control_claim = service.claim_command(
                    stop["commandId"],
                    node_id="N3",
                    capability_ref="K1",
                    expected_epoch=1,
                )
                self.assertEqual(
                    (control_claim.run_id, control_claim.epoch),
                    (claimed.run_id, 1),
                )
                self.assertEqual(
                    service.get_task(created.task_id)["latestControlCommand"][
                        "status"
                    ],
                    "ACCEPTED",
                )
                control_receipt = service.submit_receipt(
                    stop["commandId"],
                    run_id=claimed.run_id,
                    epoch=1,
                    receipt_seq=f"{stop['commandId']}:1",
                    status="APPLIED",
                    reason="stop confirmed",
                )
                self.assertEqual(control_receipt.task_phase, "CANCELLED")
                self.assertEqual(control_receipt.task_rev, "4")
                self.assertEqual(control_receipt.command_status, "APPLIED")
                task = service.get_task(created.task_id)
                self.assertEqual(task["phase"], "CANCELLED")
                self.assertEqual(task["rev"], "4")
                self.assertEqual(
                    task["latestControlCommand"]["status"],
                    "APPLIED",
                )
                self.assertEqual(
                    task["latestControlCommand"]["nativeReceipt"]["reason"],
                    "stop confirmed",
                )
                run_final = store.query_one(
                    "SELECT * FROM runs WHERE run_id = ?",
                    (claimed.run_id,),
                )
                self.assertEqual(run_final["state"], "CLOSED")

                # A replay after cancellation returns the current phase.
                replay_after = service.submit_receipt(
                    created.command_id,
                    run_id=claimed.run_id,
                    epoch=claimed.epoch,
                    receipt_seq="1",
                    status=status,
                    native_ref="native:interrupted-start",
                    reason="turn interrupted while starting",
                )
                self.assertEqual(replay_after.task_phase, "CANCELLED")
                self.assertEqual(replay_after.task_rev, "4")
                self.assertEqual(replay_after.command_status, status)

    def test_interrupted_correct_receipts_during_stopping_record_only(self):
        for status in ("APPLIED", "REJECTED", "UNKNOWN"):
            with self.subTest(status=status):
                store, service, clock = self.make_service()
                created, run_id, approval = self._open_correction_approval(
                    service,
                    clock,
                )
                decision = service.decide_approval(
                    approval_id=approval["approvalId"],
                    choice="CORRECT",
                    expected_task_rev=5,
                    expected_approval_rev=1,
                    bound_digest=approval["boundDigest"],
                    actor="actor:U7",
                    idempotency_key="decision-correct",
                )
                command_id = decision["commandId"]
                service.claim_command(
                    command_id,
                    node_id="N3",
                    capability_ref="K1",
                    expected_epoch=1,
                )
                service.consume_command(
                    command_id,
                    run_id=run_id,
                    epoch=1,
                    observed_workspace_rev="W0",
                    bound_digest=approval["boundDigest"],
                    capability_ref="K1",
                    idempotency_key="consume-correct",
                )
                stop = service.request_command(
                    created.task_id,
                    expected_task_rev=6,
                    run_id=run_id,
                    epoch=1,
                    kind="CANCEL_RUN",
                    reason="cancel while correcting",
                    actor="actor:U7",
                    idempotency_key=f"interrupted-correct-{status}",
                )
                task = service.get_task(created.task_id)
                self.assertEqual(task["phase"], "STOPPING")
                self.assertEqual(task["rev"], "7")
                lease_before = store.query_one(
                    "SELECT * FROM leases WHERE task_id = ?",
                    (created.task_id,),
                )
                receipt = service.submit_receipt(
                    command_id,
                    run_id=run_id,
                    epoch=1,
                    receipt_seq="1",
                    status=status,
                    native_ref="native:interrupted-correct",
                    reason="correction turn interrupted",
                )
                self.assertEqual(receipt.task_phase, "STOPPING")
                self.assertEqual(receipt.task_rev, "7")
                self.assertEqual(receipt.command_status, status)
                task = service.get_task(created.task_id)
                self.assertEqual(task["phase"], "STOPPING")
                self.assertEqual(task["rev"], "7")
                run = store.query_one(
                    "SELECT * FROM runs WHERE run_id = ?",
                    (run_id,),
                )
                self.assertEqual(run["state"], "STOP_REQUESTED")
                self.assertEqual(
                    dict(
                        store.query_one(
                            "SELECT * FROM leases WHERE task_id = ?",
                            (created.task_id,),
                        )
                    ),
                    dict(lease_before),
                )
                self.assertEqual(
                    service.get_command(command_id)["status"],
                    status,
                )

                service.claim_command(
                    stop["commandId"],
                    node_id="N3",
                    capability_ref="K1",
                    expected_epoch=1,
                )
                control_receipt = service.submit_receipt(
                    stop["commandId"],
                    run_id=run_id,
                    epoch=1,
                    receipt_seq=f"{stop['commandId']}:1",
                    status="APPLIED",
                    reason="cancel confirmed",
                )
                self.assertEqual(control_receipt.task_phase, "CANCELLED")
                self.assertEqual(control_receipt.task_rev, "8")
                self.assertEqual(
                    store.query_one(
                        "SELECT state FROM runs WHERE run_id = ?",
                        (run_id,),
                    )["state"],
                    "CLOSED",
                )

    def test_interrupted_return_for_revision_receipts_during_stopping(self):
        for status in ("APPLIED", "REJECTED", "UNKNOWN"):
            with self.subTest(status=status):
                store, service, clock = self.make_service()
                created = create_task(service)
                claimed_start = service.claim_command(
                    created.command_id,
                    node_id="N3",
                    capability_ref="K1",
                )
                service.submit_receipt(
                    created.command_id,
                    run_id=claimed_start.run_id,
                    epoch=claimed_start.epoch,
                    receipt_seq="1",
                    status="APPLIED",
                )
                with store.transaction() as conn:
                    conn.execute(
                        "UPDATE tasks SET phase = 'AWAITING_ACCEPTANCE', "
                        "rev = 9 WHERE task_id = ?",
                        (created.task_id,),
                    )
                expires_at = "2026-12-22T09:15:00Z"
                approval = service.open_approval(
                    run_id=claimed_start.run_id,
                    kind="FINAL",
                    decision_ref="B1",
                    expected_task_rev=9,
                    bound_facts=final_bound_facts(
                        claimed_start.run_id,
                        expires_at=expires_at,
                    ),
                    choices=["ACCEPT", "RETURN"],
                    expires_at=expires_at,
                    idempotency_key="final-open-1",
                )
                decision = service.decide_approval(
                    approval_id=approval["approvalId"],
                    choice="RETURN",
                    expected_task_rev=9,
                    expected_approval_rev=1,
                    bound_digest=approval["boundDigest"],
                    actor="actor:U7",
                    idempotency_key="final-return-1",
                )
                self.assertEqual(decision["taskPhase"], "RUNNING")
                command_id = decision["commandId"]
                service.claim_command(
                    command_id,
                    node_id="N3",
                    capability_ref="K1",
                    expected_epoch=1,
                )
                service.consume_command(
                    command_id,
                    run_id=claimed_start.run_id,
                    epoch=1,
                    observed_workspace_rev="W1",
                    bound_digest=approval["boundDigest"],
                    capability_ref="K1",
                    idempotency_key="consume-return",
                )
                stop = service.request_command(
                    created.task_id,
                    expected_task_rev=10,
                    run_id=claimed_start.run_id,
                    epoch=1,
                    kind="REQUEST_STOP",
                    reason="stop while returning for revision",
                    actor="actor:U7",
                    idempotency_key=f"interrupted-return-{status}",
                )
                task = service.get_task(created.task_id)
                self.assertEqual(task["phase"], "STOPPING")
                self.assertEqual(task["rev"], "11")
                lease_before = store.query_one(
                    "SELECT * FROM leases WHERE task_id = ?",
                    (created.task_id,),
                )
                receipt = service.submit_receipt(
                    command_id,
                    run_id=claimed_start.run_id,
                    epoch=1,
                    receipt_seq="1",
                    status=status,
                    native_ref="native:interrupted-return",
                    reason="return-for-revision turn interrupted",
                )
                self.assertEqual(receipt.task_phase, "STOPPING")
                self.assertEqual(receipt.task_rev, "11")
                self.assertEqual(receipt.command_status, status)
                task = service.get_task(created.task_id)
                self.assertEqual(task["phase"], "STOPPING")
                self.assertEqual(task["rev"], "11")
                run = store.query_one(
                    "SELECT * FROM runs WHERE run_id = ?",
                    (claimed_start.run_id,),
                )
                self.assertEqual(run["state"], "STOP_REQUESTED")
                self.assertEqual(
                    dict(
                        store.query_one(
                            "SELECT * FROM leases WHERE task_id = ?",
                            (created.task_id,),
                        )
                    ),
                    dict(lease_before),
                )

                service.claim_command(
                    stop["commandId"],
                    node_id="N3",
                    capability_ref="K1",
                    expected_epoch=1,
                )
                control_receipt = service.submit_receipt(
                    stop["commandId"],
                    run_id=claimed_start.run_id,
                    epoch=1,
                    receipt_seq=f"{stop['commandId']}:1",
                    status="APPLIED",
                    reason="stop confirmed",
                )
                self.assertEqual(control_receipt.task_phase, "CANCELLED")
                self.assertEqual(control_receipt.task_rev, "12")
                self.assertEqual(
                    store.query_one(
                        "SELECT state FROM runs WHERE run_id = ?",
                        (claimed_start.run_id,),
                    )["state"],
                    "CLOSED",
                )

    def test_control_claim_and_cancel_races_with_interrupted_receipts(self):
        # Control claimed before the original turn receipt.
        store, service, clock = self.make_service()
        created = create_task(service)
        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        stop = service.request_command(
            created.task_id,
            expected_task_rev=2,
            run_id=claimed.run_id,
            epoch=1,
            kind="CANCEL_RUN",
            reason="cancel while start in flight",
            actor="actor:U7",
            idempotency_key="race-claim-first",
        )
        control_claim = service.claim_command(
            stop["commandId"],
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        self.assertEqual((control_claim.run_id, control_claim.epoch), ("run-1", 1))
        receipt = service.submit_receipt(
            created.command_id,
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="REJECTED",
            reason="interrupted after control claim",
        )
        self.assertEqual(receipt.task_phase, "STOPPING")
        self.assertEqual(receipt.task_rev, "3")
        self.assertEqual(receipt.command_status, "REJECTED")
        task = service.get_task(created.task_id)
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(
            task["latestControlCommand"]["status"],
            "ACCEPTED",
        )
        control_receipt = service.submit_receipt(
            stop["commandId"],
            run_id="run-1",
            epoch=1,
            receipt_seq=f"{stop['commandId']}:1",
            status="APPLIED",
            reason="cancel confirmed",
        )
        self.assertEqual(control_receipt.task_phase, "CANCELLED")
        self.assertEqual(control_receipt.task_rev, "4")
        self.assertEqual(
            store.query_one(
                "SELECT state FROM runs WHERE run_id = 'run-1'"
            )["state"],
            "CLOSED",
        )

        # Control APPLIED before the late original turn receipt.
        store2, service2, clock2 = self.make_service()
        created2 = create_task(service2)
        claimed2 = service2.claim_command(
            created2.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        stop2 = service2.request_command(
            created2.task_id,
            expected_task_rev=2,
            run_id=claimed2.run_id,
            epoch=1,
            kind="CANCEL_RUN",
            reason="cancel before original receipt",
            actor="actor:U7",
            idempotency_key="race-applied-first",
        )
        service2.claim_command(
            stop2["commandId"],
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        control2 = service2.submit_receipt(
            stop2["commandId"],
            run_id="run-1",
            epoch=1,
            receipt_seq=f"{stop2['commandId']}:1",
            status="APPLIED",
            reason="cancel confirmed",
        )
        self.assertEqual(control2.task_phase, "CANCELLED")
        self.assertEqual(control2.task_rev, "4")
        task_cancelled = service2.get_task(created2.task_id)
        self.assertEqual(task_cancelled["phase"], "CANCELLED")
        self.assertEqual(
            task_cancelled["latestControlCommand"]["status"],
            "APPLIED",
        )
        lease_before = store2.query_one(
            "SELECT * FROM leases WHERE task_id = ?",
            (created2.task_id,),
        )
        late = service2.submit_receipt(
            created2.command_id,
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
            native_ref="native:late-start-applied",
            reason="late interrupted turn receipt",
        )
        self.assertEqual(late.task_phase, "CANCELLED")
        self.assertEqual(late.task_rev, "4")
        self.assertEqual(late.command_status, "APPLIED")
        task_after = service2.get_task(created2.task_id)
        self.assertEqual(task_after["phase"], "CANCELLED")
        self.assertEqual(task_after["rev"], "4")
        self.assertEqual(
            task_after["latestControlCommand"]["status"],
            "APPLIED",
        )
        self.assertEqual(
            store2.query_one(
                "SELECT state FROM runs WHERE run_id = 'run-1'"
            )["state"],
            "CLOSED",
        )
        self.assertEqual(
            dict(
                store2.query_one(
                    "SELECT * FROM leases WHERE task_id = ?",
                    (created2.task_id,),
                )
            ),
            dict(lease_before),
        )
        self.assertEqual(
            service2.get_command(created2.command_id)["status"],
            "APPLIED",
        )

    def test_non_confirming_control_receipts_during_stopping_leave_stopping(self):
        for status in ("UNSUPPORTED", "REJECTED", "UNKNOWN"):
            with self.subTest(status=status):
                store, service, clock = self.make_service()
                created = create_task(service)
                claimed = service.claim_command(
                    created.command_id,
                    node_id="N3",
                    capability_ref="K1",
                )
                stop = service.request_command(
                    created.task_id,
                    expected_task_rev=2,
                    run_id=claimed.run_id,
                    epoch=1,
                    kind="REQUEST_STOP",
                    reason="stop in flight",
                    actor="actor:U7",
                    idempotency_key=f"unconfirmed-{status}",
                )
                service.submit_receipt(
                    created.command_id,
                    run_id="run-1",
                    epoch=1,
                    receipt_seq="1",
                    status="UNKNOWN",
                    reason="interrupted turn outcome unknown",
                )
                service.claim_command(
                    stop["commandId"],
                    node_id="N3",
                    capability_ref="K1",
                    expected_epoch=1,
                )
                lease_before = store.query_one(
                    "SELECT * FROM leases WHERE task_id = ?",
                    (created.task_id,),
                )
                control_receipt = service.submit_receipt(
                    stop["commandId"],
                    run_id="run-1",
                    epoch=1,
                    receipt_seq=f"{stop['commandId']}:1",
                    status=status,
                    reason="native turn cancellation is not supported",
                )
                self.assertEqual(control_receipt.task_phase, "STOPPING")
                self.assertEqual(control_receipt.task_rev, "3")
                self.assertEqual(control_receipt.command_status, status)
                task = service.get_task(created.task_id)
                self.assertEqual(task["phase"], "STOPPING")
                self.assertEqual(task["rev"], "3")
                self.assertEqual(
                    task["latestControlCommand"]["status"],
                    status,
                )
                self.assertEqual(
                    task["latestControlCommand"]["nativeReceipt"]["reason"],
                    "native turn cancellation is not supported",
                )
                self.assertEqual(
                    store.query_one(
                        "SELECT state FROM runs WHERE run_id = 'run-1'"
                    )["state"],
                    "STOP_REQUESTED",
                )
                self.assertEqual(
                    dict(
                        store.query_one(
                            "SELECT * FROM leases WHERE task_id = ?",
                            (created.task_id,),
                        )
                    ),
                    dict(lease_before),
                )

    def test_normal_non_stopping_turn_receipts_unchanged(self):
        # Normal CORRECT APPLIED still moves CORRECTING -> RUNNING.
        store, service, clock = self.make_service()
        created, run_id, approval = self._open_correction_approval(service, clock)
        decision = service.decide_approval(
            approval_id=approval["approvalId"],
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="decision-correct",
        )
        command_id = decision["commandId"]
        service.claim_command(
            command_id,
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        service.consume_command(
            command_id,
            run_id=run_id,
            epoch=1,
            observed_workspace_rev="W0",
            bound_digest=approval["boundDigest"],
            capability_ref="K1",
            idempotency_key="consume-normal-apply",
        )
        receipt = service.submit_receipt(
            command_id,
            run_id=run_id,
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
            native_ref="native:normal",
        )
        self.assertEqual(receipt.task_phase, "RUNNING")
        self.assertEqual(receipt.task_rev, "7")
        self.assertEqual(
            store.query_one(
                "SELECT state FROM runs WHERE run_id = ?",
                (run_id,),
            )["state"],
            "ACTIVE",
        )

        # Normal CORRECT REJECTED still blocks CORRECTING -> BLOCKED.
        store2, service2, clock2 = self.make_service()
        created2, run_id2, approval2 = self._open_correction_approval(
            service2,
            clock2,
        )
        decision2 = service2.decide_approval(
            approval_id=approval2["approvalId"],
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval2["boundDigest"],
            actor="actor:U7",
            idempotency_key="decision-correct",
        )
        command_id2 = decision2["commandId"]
        service2.claim_command(
            command_id2,
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        service2.consume_command(
            command_id2,
            run_id=run_id2,
            epoch=1,
            observed_workspace_rev="W0",
            bound_digest=approval2["boundDigest"],
            capability_ref="K1",
            idempotency_key="consume-normal-reject",
        )
        rejected = service2.submit_receipt(
            command_id2,
            run_id=run_id2,
            epoch=1,
            receipt_seq="1",
            status="REJECTED",
            reason="harness rejected normal turn",
        )
        self.assertEqual(rejected.task_phase, "BLOCKED")
        self.assertEqual(rejected.task_rev, "7")
        self.assertEqual(
            service2.get_task(created2.task_id)["phase"],
            "BLOCKED",
        )

    def test_idle_control_applied_from_waiting_decision_cancels(self):
        store, service, clock = self.make_service()
        created, run_id, approval = self._open_correction_approval(
            service,
            clock,
        )
        self.assertEqual(service.get_task(created.task_id)["phase"], "WAITING_DECISION")
        self.assertEqual(service.get_task(created.task_id)["rev"], "5")
        stop = service.request_command(
            created.task_id,
            expected_task_rev=5,
            run_id=run_id,
            epoch=1,
            kind="CANCEL_RUN",
            reason="idle cancel while waiting for decision",
            actor="actor:U7",
            idempotency_key="idle-cancel",
        )
        self.assertEqual(stop["phase"], "STOPPING")
        self.assertEqual(stop["taskRev"], "6")
        task = service.get_task(created.task_id)
        self.assertEqual(task["latestControlCommand"]["status"], "PENDING")
        self.assertEqual(
            service.get_approval(approval["approvalId"])["state"],
            "SUPERSEDED",
        )
        claimed = service.claim_command(
            stop["commandId"],
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        self.assertEqual((claimed.run_id, claimed.epoch), (run_id, 1))
        receipt = service.submit_receipt(
            stop["commandId"],
            run_id=run_id,
            epoch=1,
            receipt_seq=f"{stop['commandId']}:1",
            status="APPLIED",
            reason="idle cancel confirmed",
        )
        self.assertEqual(receipt.task_phase, "CANCELLED")
        self.assertEqual(receipt.task_rev, "7")
        self.assertEqual(
            store.query_one(
                "SELECT state FROM runs WHERE run_id = ?",
                (run_id,),
            )["state"],
            "CLOSED",
        )

    def test_retry_stop_from_stopping_after_degraded_control_receipt(self):
        cases = (
            ("UNSUPPORTED", "REQUEST_STOP"),
            ("REJECTED", "CANCEL_RUN"),
            ("UNKNOWN", "REQUEST_STOP"),
        )
        for receipt_status, kind in cases:
            with self.subTest(receipt_status=receipt_status, kind=kind):
                store, service, clock = self.make_service()
                created = create_task(service)
                claimed = service.claim_command(
                    created.command_id,
                    node_id="N3",
                    capability_ref="K1",
                )
                first = service.request_command(
                    created.task_id,
                    expected_task_rev=2,
                    run_id=claimed.run_id,
                    epoch=1,
                    kind="REQUEST_STOP",
                    reason="initial stop",
                    actor="actor:U7",
                    idempotency_key=f"first-{receipt_status}",
                )
                self.assertEqual(first["commandId"], "cmd-2")
                self.assertEqual(first["taskRev"], "3")
                service.claim_command(
                    first["commandId"],
                    node_id="N3",
                    capability_ref="K1",
                    expected_epoch=1,
                )
                degraded = service.submit_receipt(
                    first["commandId"],
                    run_id=claimed.run_id,
                    epoch=1,
                    receipt_seq="1",
                    status=receipt_status,
                    reason="native turn cancellation unavailable",
                )
                self.assertEqual(degraded.task_phase, "STOPPING")
                self.assertEqual(degraded.task_rev, "3")
                lease_before = dict(
                    store.query_one(
                        "SELECT * FROM leases WHERE task_id = ?",
                        (created.task_id,),
                    )
                )

                retry = service.request_command(
                    created.task_id,
                    expected_task_rev=3,
                    run_id=claimed.run_id,
                    epoch=1,
                    kind=kind,
                    reason="retry with native cancellation",
                    actor="actor:U7",
                    idempotency_key=f"retry-{receipt_status}",
                )
                self.assertEqual(retry["taskId"], created.task_id)
                self.assertEqual(retry["commandId"], "cmd-3")
                self.assertEqual(retry["kind"], kind)
                self.assertEqual(retry["status"], "PENDING")
                self.assertEqual(retry["phase"], "STOPPING")
                self.assertEqual(retry["taskRev"], "4")
                self.assertEqual(retry["commandUrl"], "/v1/commands/cmd-3")
                task = service.get_task(created.task_id)
                self.assertEqual(task["phase"], "STOPPING")
                self.assertEqual(task["rev"], "4")
                self.assertEqual(task["currentRunId"], claimed.run_id)
                self.assertEqual(task["currentRunEpoch"], "1")
                self.assertEqual(
                    task["latestControlCommand"]["commandId"],
                    "cmd-3",
                )
                self.assertEqual(
                    task["latestControlCommand"]["status"],
                    "PENDING",
                )
                self.assertEqual(task["latestControlCommand"]["kind"], kind)
                self.assertEqual(
                    task["latestControlCommand"]["expectedPhase"],
                    "STOPPING",
                )
                self.assertEqual(
                    task["latestControlCommand"]["targetNodeId"],
                    "N3",
                )
                self.assertIsNone(
                    task["latestControlCommand"]["nativeReceipt"]
                )
                self.assertEqual(
                    service.get_command(first["commandId"])["status"],
                    receipt_status,
                )
                row = store.query_one(
                    "SELECT * FROM commands WHERE command_id = 'cmd-3'"
                )
                self.assertEqual(row["run_id"], claimed.run_id)
                self.assertEqual(row["epoch"], 1)
                self.assertEqual(row["kind"], kind)
                self.assertEqual(row["expected_phase"], "STOPPING")
                self.assertEqual(row["target_node_id"], "N3")
                self.assertEqual(row["capability_ref"], "K1")
                self.assertEqual(row["status"], "PENDING")
                self.assertIsNone(row["approval_id"])
                self.assertEqual(
                    store.query_one(
                        "SELECT state FROM runs WHERE run_id = ?",
                        (claimed.run_id,),
                    )["state"],
                    "STOP_REQUESTED",
                )
                self.assertEqual(
                    dict(
                        store.query_one(
                            "SELECT * FROM leases WHERE task_id = ?",
                            (created.task_id,),
                        )
                    ),
                    lease_before,
                )

                retry_claim = service.claim_command(
                    retry["commandId"],
                    node_id="N3",
                    capability_ref="K1",
                    expected_epoch=1,
                )
                self.assertEqual(
                    (retry_claim.run_id, retry_claim.epoch),
                    (claimed.run_id, 1),
                )
                applied = service.submit_receipt(
                    retry["commandId"],
                    run_id=claimed.run_id,
                    epoch=1,
                    receipt_seq=f"{retry['commandId']}:1",
                    status="APPLIED",
                    reason="native cancel applied",
                )
                self.assertEqual(applied.task_phase, "CANCELLED")
                self.assertEqual(applied.task_rev, "5")
                self.assertEqual(applied.command_status, "APPLIED")
                task = service.get_task(created.task_id)
                self.assertEqual(task["phase"], "CANCELLED")
                self.assertEqual(task["rev"], "5")
                self.assertEqual(
                    task["latestControlCommand"]["commandId"],
                    "cmd-3",
                )
                self.assertEqual(
                    task["latestControlCommand"]["status"],
                    "APPLIED",
                )
                self.assertEqual(
                    store.query_one(
                        "SELECT state FROM runs WHERE run_id = ?",
                        (claimed.run_id,),
                    )["state"],
                    "CLOSED",
                )

                replay = service.request_command(
                    created.task_id,
                    expected_task_rev=3,
                    run_id=claimed.run_id,
                    epoch=1,
                    kind=kind,
                    reason="retry with native cancellation",
                    actor="actor:U7",
                    idempotency_key=f"retry-{receipt_status}",
                )
                self.assertEqual(replay, retry)
                with self.assertRaises(Conflict) as not_stopping:
                    service.request_command(
                        created.task_id,
                        expected_task_rev=5,
                        run_id=claimed.run_id,
                        epoch=1,
                        kind=kind,
                        reason="after cancel",
                        actor="actor:U7",
                        idempotency_key=f"after-cancel-{receipt_status}",
                    )
                self.assertEqual(
                    not_stopping.exception.code,
                    "INVALID_TASK_STATE",
                )

    def test_retry_stop_after_expired_control_and_without_controls(self):
        store, service, clock = self.make_service()
        created = create_task(service)
        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        first = service.request_command(
            created.task_id,
            expected_task_rev=2,
            run_id=claimed.run_id,
            epoch=1,
            kind="CANCEL_RUN",
            reason="initial cancel",
            actor="actor:U7",
            idempotency_key="expired-original",
        )
        with store.transaction() as conn:
            conn.execute(
                "UPDATE commands SET status = 'EXPIRED' WHERE command_id = ?",
                (first["commandId"],),
            )
        retry = service.request_command(
            created.task_id,
            expected_task_rev=3,
            run_id=claimed.run_id,
            epoch=1,
            kind="CANCEL_RUN",
            reason="retry expired control",
            actor="actor:U7",
            idempotency_key="expired-retry",
        )
        self.assertEqual(retry["commandId"], "cmd-3")
        self.assertEqual(retry["phase"], "STOPPING")
        self.assertEqual(retry["taskRev"], "4")
        service.claim_command(
            retry["commandId"],
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        applied = service.submit_receipt(
            retry["commandId"],
            run_id=claimed.run_id,
            epoch=1,
            receipt_seq=f"{retry['commandId']}:1",
            status="APPLIED",
            reason="retry confirmed",
        )
        self.assertEqual(applied.task_phase, "CANCELLED")
        self.assertEqual(applied.task_rev, "5")

        # STOPPING with no prior control command is retryable (legacy state).
        store2, service2, _ = self.make_service()
        created2 = create_task(service2)
        claimed2 = service2.claim_command(
            created2.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        service2.submit_receipt(
            created2.command_id,
            run_id=claimed2.run_id,
            epoch=claimed2.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        with store2.transaction() as conn:
            conn.execute(
                "UPDATE tasks SET phase = 'STOPPING', rev = 4 "
                "WHERE task_id = ?",
                (created2.task_id,),
            )
        retry2 = service2.request_command(
            created2.task_id,
            expected_task_rev=4,
            run_id=claimed2.run_id,
            epoch=1,
            kind="REQUEST_STOP",
            reason="stop legacy stopping task",
            actor="actor:U7",
            idempotency_key="no-control-retry",
        )
        self.assertEqual(retry2["commandId"], "cmd-2")
        self.assertEqual(retry2["phase"], "STOPPING")
        self.assertEqual(retry2["taskRev"], "5")
        service2.claim_command(
            retry2["commandId"],
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        applied2 = service2.submit_receipt(
            retry2["commandId"],
            run_id=claimed2.run_id,
            epoch=1,
            receipt_seq=f"{retry2['commandId']}:1",
            status="APPLIED",
            reason="legacy stop confirmed",
        )
        self.assertEqual(applied2.task_phase, "CANCELLED")
        self.assertEqual(applied2.task_rev, "6")

    def test_retry_conflicts_and_validation_while_stopping(self):
        store, service, clock = self.make_service()
        created = create_task(service)
        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        first = service.request_command(
            created.task_id,
            expected_task_rev=2,
            run_id=claimed.run_id,
            epoch=1,
            kind="REQUEST_STOP",
            reason="initial stop",
            actor="actor:U7",
            idempotency_key="conflict-original",
        )
        command_count = store.query_one(
            "SELECT COUNT(*) AS n FROM commands"
        )["n"]
        with self.assertRaises(Conflict) as pending:
            service.request_command(
                created.task_id,
                expected_task_rev=3,
                run_id=claimed.run_id,
                epoch=1,
                kind="REQUEST_STOP",
                reason="retry while pending",
                actor="actor:U7",
                idempotency_key="retry-while-pending",
            )
        self.assertEqual(pending.exception.code, "CONTROL_IN_PROGRESS")
        self.assertEqual(pending.exception.status, 409)
        self.assertIn(first["commandId"], pending.exception.message)
        with self.assertRaises(Conflict) as pending_cancel:
            service.request_command(
                created.task_id,
                expected_task_rev=3,
                run_id=claimed.run_id,
                epoch=1,
                kind="CANCEL_RUN",
                reason="cancel while pending",
                actor="actor:U7",
                idempotency_key="cancel-while-pending",
            )
        self.assertEqual(
            pending_cancel.exception.code,
            "CONTROL_IN_PROGRESS",
        )
        with self.assertRaises(Conflict) as replan:
            service.request_command(
                created.task_id,
                expected_task_rev=3,
                run_id=claimed.run_id,
                epoch=1,
                kind="REQUEST_REPLAN",
                reason="replan while stopping",
                actor="actor:U7",
                idempotency_key="replan-while-stopping",
            )
        self.assertEqual(replan.exception.code, "INVALID_TASK_STATE")
        with self.assertRaises(Conflict) as stale_rev:
            service.request_command(
                created.task_id,
                expected_task_rev=2,
                run_id=claimed.run_id,
                epoch=1,
                kind="REQUEST_STOP",
                reason="stale rev",
                actor="actor:U7",
                idempotency_key="stale-rev",
            )
        self.assertEqual(stale_rev.exception.code, "REV_CONFLICT")
        with self.assertRaises(Conflict) as stale_run:
            service.request_command(
                created.task_id,
                expected_task_rev=3,
                run_id="run-2",
                epoch=1,
                kind="REQUEST_STOP",
                reason="stale run",
                actor="actor:U7",
                idempotency_key="stale-run",
            )
        self.assertEqual(stale_run.exception.code, "RUN_CONFLICT")
        with self.assertRaises(Conflict) as stale_epoch:
            service.request_command(
                created.task_id,
                expected_task_rev=3,
                run_id=claimed.run_id,
                epoch=2,
                kind="REQUEST_STOP",
                reason="stale epoch",
                actor="actor:U7",
                idempotency_key="stale-epoch",
            )
        self.assertEqual(stale_epoch.exception.code, "EPOCH_STALE")
        self.assertEqual(stale_epoch.exception.status, 412)
        with self.assertRaises(ValidationError):
            service.request_command(
                created.task_id,
                expected_task_rev=3,
                run_id=claimed.run_id,
                epoch=1,
                kind="REQUEST_STOP",
                reason="",
                actor="actor:U7",
                idempotency_key="empty-reason",
            )
        with self.assertRaises(Unsupported):
            service.request_command(
                created.task_id,
                expected_task_rev=3,
                run_id=claimed.run_id,
                epoch=1,
                kind="HOLD_WORKFLOW",
                reason="unsupported kind",
                actor="actor:U7",
                idempotency_key="unsupported-kind",
            )
        self.assertEqual(
            store.query_one("SELECT COUNT(*) AS n FROM commands")["n"],
            command_count,
        )
        self.assertEqual(service.get_task(created.task_id)["rev"], "3")

        # A STOPPING task whose latest control is not degraded (e.g. a
        # corrupted/manual APPLIED state) is not retryable.
        with store.transaction() as conn:
            conn.execute(
                "UPDATE commands SET status = 'APPLIED' WHERE command_id = ?",
                (first["commandId"],),
            )
        with self.assertRaises(Conflict) as not_retryable:
            service.request_command(
                created.task_id,
                expected_task_rev=3,
                run_id=claimed.run_id,
                epoch=1,
                kind="REQUEST_STOP",
                reason="retry applied control",
                actor="actor:U7",
                idempotency_key="retry-applied",
            )
        self.assertEqual(
            not_retryable.exception.code,
            "CONTROL_NOT_RETRYABLE",
        )
        self.assertEqual(
            store.query_one("SELECT COUNT(*) AS n FROM commands")["n"],
            command_count,
        )

    def test_retry_stop_idempotency_and_replay(self):
        store, service, clock = self.make_service()
        created = create_task(service)
        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        first = service.request_command(
            created.task_id,
            expected_task_rev=2,
            run_id=claimed.run_id,
            epoch=1,
            kind="REQUEST_STOP",
            reason="initial stop",
            actor="actor:U7",
            idempotency_key="idem-original",
        )
        service.claim_command(
            first["commandId"],
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        service.submit_receipt(
            first["commandId"],
            run_id=claimed.run_id,
            epoch=1,
            receipt_seq="1",
            status="UNSUPPORTED",
            reason="no native cancel",
        )
        # Replaying the original request key still returns the original
        # command even though the task rev moved and the latest control ended.
        original_replay = service.request_command(
            created.task_id,
            expected_task_rev=2,
            run_id=claimed.run_id,
            epoch=1,
            kind="REQUEST_STOP",
            reason="initial stop",
            actor="actor:U7",
            idempotency_key="idem-original",
        )
        self.assertEqual(original_replay, first)

        retry = service.request_command(
            created.task_id,
            expected_task_rev=3,
            run_id=claimed.run_id,
            epoch=1,
            kind="REQUEST_STOP",
            reason="retry stop",
            actor="actor:U7",
            idempotency_key="idem-retry",
        )
        replay = service.request_command(
            created.task_id,
            expected_task_rev=3,
            run_id=claimed.run_id,
            epoch=1,
            kind="REQUEST_STOP",
            reason="retry stop",
            actor="actor:U7",
            idempotency_key="idem-retry",
        )
        self.assertEqual(replay, retry)
        self.assertEqual(
            store.query_one("SELECT COUNT(*) AS n FROM commands")["n"],
            3,
        )
        with self.assertRaises(KeyReused):
            service.request_command(
                created.task_id,
                expected_task_rev=3,
                run_id=claimed.run_id,
                epoch=1,
                kind="REQUEST_STOP",
                reason="different retry payload",
                actor="actor:U7",
                idempotency_key="idem-retry",
            )
        with self.assertRaises(Conflict) as pending:
            service.request_command(
                created.task_id,
                expected_task_rev=4,
                run_id=claimed.run_id,
                epoch=1,
                kind="CANCEL_RUN",
                reason="another retry",
                actor="actor:U7",
                idempotency_key="idem-retry-2",
            )
        self.assertEqual(pending.exception.code, "CONTROL_IN_PROGRESS")
        self.assertEqual(
            store.query_one("SELECT COUNT(*) AS n FROM commands")["n"],
            3,
        )

    def test_normal_p4_stop_and_replan_paths_unchanged(self):
        store, service, clock = self.make_service()
        created = create_task(service)
        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        service.submit_receipt(
            created.command_id,
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        stop = service.request_command(
            created.task_id,
            expected_task_rev=3,
            run_id=claimed.run_id,
            epoch=1,
            kind="CANCEL_RUN",
            reason="normal stop",
            actor="actor:U7",
            idempotency_key="normal-stop",
        )
        self.assertEqual(stop["phase"], "STOPPING")
        self.assertEqual(stop["taskRev"], "4")
        self.assertEqual(
            service.get_task(created.task_id)["latestControlCommand"][
                "status"
            ],
            "PENDING",
        )

        store2, service2, clock2 = self.make_service()
        replan_task, run_id, _approval = self._open_correction_approval(
            service2,
            clock2,
        )
        replan = service2.request_command(
            replan_task.task_id,
            expected_task_rev=5,
            run_id=run_id,
            epoch=1,
            kind="REQUEST_REPLAN",
            reason="normal replan",
            actor="actor:U7",
            idempotency_key="normal-replan",
        )
        self.assertEqual(replan["phase"], "WAITING_DECISION")
        self.assertEqual(replan["taskRev"], "6")
        self.assertEqual(
            service2.get_task(replan_task.task_id)["phase"],
            "WAITING_DECISION",
        )

    def test_retry_stop_with_expired_lease_claims_lease_less_and_cancels(self):
        store, service, clock = self.make_service()
        created = create_task(service)
        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        first = service.request_command(
            created.task_id,
            expected_task_rev=2,
            run_id=claimed.run_id,
            epoch=1,
            kind="REQUEST_STOP",
            reason="initial stop",
            actor="actor:U7",
            idempotency_key="expired-lease-original",
        )
        service.claim_command(
            first["commandId"],
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        service.submit_receipt(
            first["commandId"],
            run_id=claimed.run_id,
            epoch=1,
            receipt_seq="1",
            status="UNSUPPORTED",
            reason="no native cancel",
        )
        clock.advance(60)
        retry = service.request_command(
            created.task_id,
            expected_task_rev=3,
            run_id=claimed.run_id,
            epoch=1,
            kind="REQUEST_STOP",
            reason="retry with expired lease",
            actor="actor:U7",
            idempotency_key="expired-lease-retry",
        )
        self.assertEqual(retry["commandId"], "cmd-3")
        self.assertEqual(retry["phase"], "STOPPING")
        self.assertEqual(retry["taskRev"], "4")
        # A parked STOPPING task whose lease expired must still be manually
        # cancellable: the target node claims the control command lease-less
        # (no active turn/lease to protect) and the normal D4 receipt cancels.
        claim = service.claim_command(
            retry["commandId"],
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        self.assertTrue(claim.lease_less)
        wire = claim.to_wire()
        self.assertIsNone(wire["lease"])
        self.assertIsNone(wire["expiresAt"])
        task = service.get_task(created.task_id)
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "4")
        self.assertEqual(
            task["latestControlCommand"]["status"],
            "ACCEPTED",
        )
        receipt = service.submit_receipt(
            retry["commandId"],
            run_id=claimed.run_id,
            epoch=1,
            receipt_seq=f"{retry['commandId']}:1",
            status="APPLIED",
            native_ref="native-lease-less-cancel",
        )
        self.assertEqual(receipt.task_phase, "CANCELLED")
        self.assertEqual(receipt.task_rev, "5")
        self.assertEqual(service.get_task(created.task_id)["phase"], "CANCELLED")

    @staticmethod
    def service_claim_and_receipt(service, created):
        claimed = service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        service.submit_receipt(
            created.command_id,
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )


if __name__ == "__main__":
    unittest.main()
