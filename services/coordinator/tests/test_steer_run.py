"""Tests for P4 STEER_RUN active-turn steer (1.1 / F10 coordinator side)."""

from __future__ import annotations

import json
import unittest

from services.coordinator.api import CoordinatorApp
from services.coordinator.service import (
    Conflict,
    KeyReused,
    NotFound,
    ServiceError,
    ValidationError,
)
from services.coordinator.tests.helpers import (
    assertion_result,
    correction_bound_facts,
    create_task,
    hold_for_decision,
    make_service,
    p2_request,
)


def _row(store, sql, params=()):
    row = store.query_one(sql, params)
    return None if row is None else dict(row)


def _rows(store, sql, params=()):
    return [dict(row) for row in store.query_all(sql, params)]


def start_claimed(service):
    created = create_task(service)
    claim = service.claim_command(
        created.command_id,
        node_id="N3",
        capability_ref="K1",
    )
    return created, claim


def running_task(service):
    created, claim = start_claimed(service)
    service.submit_receipt(
        created.command_id,
        run_id=claim.run_id,
        epoch=claim.epoch,
        receipt_seq="1",
        status="APPLIED",
    )
    return created, claim


def correcting_task(service):
    created, claim = running_task(service)
    service.hold_task(created.task_id, expected_rev=3)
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
        idempotency_key="steer-setup-approval",
    )
    service.decide_approval(
        approval_id=approval["approvalId"],
        choice="CORRECT",
        expected_task_rev=5,
        expected_approval_rev=1,
        bound_digest=approval["boundDigest"],
        actor="actor:U7",
        idempotency_key="steer-setup-decision",
    )
    return created, claim, approval


def request_steer(
    service,
    *,
    expected_task_rev=3,
    run_id="run-1",
    epoch=1,
    instruction="focus on tests",
    reason="web client: steer active turn",
    idempotency_key="steer-1",
    actor="actor:U7",
):
    return service.request_command(
        "task-1",
        expected_task_rev=expected_task_rev,
        run_id=run_id,
        epoch=epoch,
        kind="STEER_RUN",
        reason=reason,
        instruction=instruction,
        actor=actor,
        idempotency_key=idempotency_key,
    )


def request_stop(
    service,
    *,
    expected_task_rev=3,
    kind="REQUEST_STOP",
    idempotency_key="stop-1",
    reason="operator stop",
):
    return service.request_command(
        "task-1",
        expected_task_rev=expected_task_rev,
        run_id="run-1",
        epoch=1,
        kind=kind,
        reason=reason,
        actor="actor:U7",
        idempotency_key=idempotency_key,
    )


class SteerRunServiceTests(unittest.TestCase):
    def make_service(self):
        store, service, clock = make_service()
        self.addCleanup(store.close)
        return store, service, clock

    def test_migration_adds_command_instruction_column(self):
        store, service, _ = self.make_service()
        columns = {
            row["name"] for row in store.query_all("PRAGMA table_info(commands)")
        }
        self.assertIn("instruction", columns)
        self.assertEqual(
            _row(
                store,
                "SELECT version FROM schema_migrations WHERE version = 10",
            )["version"],
            10,
        )
        created = create_task(service)
        row = _row(
            store,
            "SELECT instruction FROM commands WHERE command_id = ?",
            (created.command_id,),
        )
        self.assertIsNone(row["instruction"])

    def _task_state(self, store):
        return {
            "task": _row(store, "SELECT * FROM tasks WHERE task_id = 'task-1'"),
            "run": _row(store, "SELECT * FROM runs WHERE run_id = 'run-1'"),
            "lease": _row(store, "SELECT * FROM leases WHERE task_id = 'task-1'"),
            "approvals": _rows(
                store, "SELECT * FROM approvals ORDER BY approval_id"
            ),
        }

    def test_steer_allowed_in_active_phases_without_side_effects(self):
        for phase, expected_rev in (
            ("PREPARING", 2),
            ("CORRECTING", 6),
            ("RUNNING", 3),
        ):
            with self.subTest(phase=phase):
                store, service, clock = self.make_service()
                if phase == "PREPARING":
                    start_claimed(service)
                elif phase == "CORRECTING":
                    correcting_task(service)
                else:
                    running_task(service)
                before = self._task_state(store)
                outbox_before = _rows(
                    store, "SELECT * FROM outbox ORDER BY outbox_id"
                )
                self.assertEqual(
                    self._task_state(store)["task"]["phase"],
                    phase,
                )
                self.assertEqual(
                    self._task_state(store)["task"]["rev"],
                    expected_rev,
                )
                result = request_steer(
                    service,
                    expected_task_rev=expected_rev,
                    instruction="  focus on parser tests  ",
                )
                self.assertEqual(
                    set(result),
                    {
                        "taskId",
                        "commandId",
                        "kind",
                        "status",
                        "phase",
                        "taskRev",
                        "commandUrl",
                    },
                )
                self.assertEqual(result["taskId"], "task-1")
                expected_command_id = (
                    "cmd-3" if phase == "CORRECTING" else "cmd-2"
                )
                self.assertEqual(result["commandId"], expected_command_id)
                self.assertEqual(result["kind"], "STEER_RUN")
                self.assertEqual(result["status"], "PENDING")
                self.assertEqual(result["phase"], phase)
                self.assertEqual(result["taskRev"], str(expected_rev))
                self.assertEqual(
                    result["commandUrl"],
                    f"/v1/commands/{expected_command_id}",
                )

                self.assertEqual(self._task_state(store), before)
                outbox_after = _rows(
                    store, "SELECT * FROM outbox ORDER BY outbox_id"
                )
                self.assertEqual(len(outbox_after), len(outbox_before) + 1)
                new_events = outbox_after[len(outbox_before):]
                self.assertEqual(
                    [event["event_type"] for event in new_events],
                    ["CommandQueued"],
                )
                queued = new_events[0]
                self.assertEqual(queued["event_type"], "CommandQueued")
                payload = json.loads(queued["payload_json"])
                self.assertEqual(payload["kind"], "STEER_RUN")
                self.assertEqual(payload["instruction"], "focus on parser tests")

                command_row = _row(
                    store,
                    "SELECT * FROM commands WHERE command_id = ?",
                    (expected_command_id,),
                )
                self.assertEqual(command_row["kind"], "STEER_RUN")
                self.assertEqual(
                    command_row["instruction"],
                    "focus on parser tests",
                )
                self.assertIsNone(command_row["approval_id"])
                self.assertEqual(command_row["expected_phase"], phase)
                self.assertEqual(command_row["target_node_id"], "N3")
                self.assertEqual(command_row["capability_ref"], "K1")
                self.assertEqual(command_row["status"], "PENDING")
                self.assertEqual(
                    command_row["created_at"],
                    "2026-12-22T09:00:00Z",
                )

                command = service.get_command(expected_command_id)
                self.assertEqual(command["instruction"], "focus on parser tests")
                self.assertEqual(command["createdAt"], "2026-12-22T09:00:00Z")
                self.assertEqual(command["expectedPhase"], phase)
                self.assertIsNone(command["nativeReceipt"])

                page = service.pull_commands("N3", after_cursor="0")
                pending = [
                    item
                    for item in page["commands"]
                    if item["commandId"] == expected_command_id
                ]
                self.assertEqual(len(pending), 1)
                self.assertEqual(
                    pending[0]["instruction"],
                    "focus on parser tests",
                )
                self.assertEqual(
                    pending[0]["createdAt"],
                    "2026-12-22T09:00:00Z",
                )
                self.assertEqual(pending[0]["expectedPhase"], phase)

                task = service.get_task("task-1")
                latest = task["latestControlCommand"]
                self.assertEqual(latest["commandId"], expected_command_id)
                self.assertEqual(latest["kind"], "STEER_RUN")
                self.assertEqual(latest["status"], "PENDING")
                self.assertEqual(latest["instruction"], "focus on parser tests")
                self.assertEqual(
                    latest["createdAt"],
                    "2026-12-22T09:00:00Z",
                )
                self.assertEqual(latest["expectedPhase"], phase)

    def test_steer_does_not_supersede_pending_approval(self):
        store, service, _ = self.make_service()
        running_task(service)
        service.hold_task("task-1", expected_rev=3)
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
            idempotency_key="pending-approval",
        )
        # Seed an active-turn phase while a pending approval exists to prove
        # STEER_RUN never supersedes approvals.
        with store.transaction() as conn:
            conn.execute(
                "UPDATE tasks SET phase = 'RUNNING' WHERE task_id = 'task-1'"
            )
        before = self._task_state(store)
        outbox_before = _rows(store, "SELECT * FROM outbox ORDER BY outbox_id")
        result = request_steer(
            service,
            expected_task_rev=5,
            instruction="keep going",
        )
        self.assertEqual(result["phase"], "RUNNING")
        self.assertEqual(result["taskRev"], "5")
        self.assertEqual(self._task_state(store), before)
        approval_after = service.get_approval(approval["approvalId"])
        self.assertEqual(approval_after["state"], "PENDING")
        self.assertEqual(approval_after["approvalRev"], "1")
        outbox_after = _rows(store, "SELECT * FROM outbox ORDER BY outbox_id")
        self.assertEqual(len(outbox_after), len(outbox_before) + 1)
        self.assertNotIn(
            "ApprovalSuperseded",
            [event["event_type"] for event in outbox_after],
        )
        # A steer receipt is record-only: the pending approval is untouched.
        recorded = service.submit_receipt(
            result["commandId"],
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
            native_ref="turn-1",
        )
        self.assertEqual(recorded.task_phase, "RUNNING")
        self.assertEqual(recorded.command_status, "APPLIED")
        self.assertEqual(self._task_state(store), before)
        approval_after_receipt = service.get_approval(approval["approvalId"])
        self.assertEqual(approval_after_receipt["state"], "PENDING")
        self.assertEqual(approval_after_receipt["approvalRev"], "1")

    def test_steer_instruction_validation_and_non_steer_rules(self):
        store, service, _ = self.make_service()
        running_task(service)
        before = self._task_state(store)
        commands_before = _row(
            store, "SELECT COUNT(*) AS n FROM commands"
        )["n"]
        outbox_before = _row(store, "SELECT COUNT(*) AS n FROM outbox")["n"]
        key_counter = 0
        invalid_instructions = [
            None,
            "",
            "   ",
            "\n\t ",
            123,
            ["steer"],
            "bad\x00instruction",
            "x" * 4001,
        ]
        for instruction in invalid_instructions:
            with self.subTest(kind="STEER_RUN", instruction=instruction):
                key_counter += 1
                with self.assertRaises(ValidationError) as raised:
                    request_steer(
                        service,
                        instruction=instruction,
                        idempotency_key=f"invalid-steer-{key_counter}",
                    )
                self.assertEqual(raised.exception.code, "INVALID_REQUEST")
                self.assertEqual(raised.exception.status, 400)
        for kind in ("REQUEST_STOP", "CANCEL_RUN", "REQUEST_REPLAN"):
            for instruction in ("do something", 5, "\x00x"):
                with self.subTest(kind=kind, instruction=instruction):
                    key_counter += 1
                    with self.assertRaises(ValidationError) as raised:
                        service.request_command(
                            "task-1",
                            expected_task_rev=3,
                            run_id="run-1",
                            epoch=1,
                            kind=kind,
                            reason="non-steer instruction",
                            instruction=instruction,
                            actor="actor:U7",
                            idempotency_key=f"invalid-nonsteer-{key_counter}",
                        )
                    self.assertEqual(raised.exception.code, "INVALID_REQUEST")
        self.assertEqual(self._task_state(store), before)
        self.assertEqual(
            _row(store, "SELECT COUNT(*) AS n FROM commands")["n"],
            commands_before,
        )
        self.assertEqual(
            _row(store, "SELECT COUNT(*) AS n FROM outbox")["n"],
            outbox_before,
        )
        self.assertEqual(
            _row(
                store,
                "SELECT COUNT(*) AS n FROM idempotency_keys "
                "WHERE scope = 'P4:request_command'",
            )["n"],
            0,
        )

        # Exactly 4000 chars after trimming is accepted; outer whitespace is
        # trimmed and internal newlines are preserved.
        for raw, expected in (
            ("x" * 4000, "x" * 4000),
            ("  " + "y" * 4000 + "  ", "y" * 4000),
            ("  line one\nline two  ", "line one\nline two"),
        ):
            with self.subTest(expected_length=len(expected)):
                inner_store, inner_service, _ = self.make_service()
                running_task(inner_service)
                request_steer(
                    inner_service,
                    instruction=raw,
                    idempotency_key="boundary-steer",
                )
                row = _row(
                    inner_store,
                    "SELECT * FROM commands WHERE command_id = 'cmd-2'",
                )
                self.assertEqual(row["instruction"], expected)
                self.assertEqual(len(row["instruction"]), len(expected))

        # Non-steer commands accept omitted/empty/whitespace instruction and
        # store NULL; normalized payload replays identically to no instruction.
        store2, service2, _ = self.make_service()
        running_task(service2)
        result = request_stop(
            service2,
            expected_task_rev=3,
            idempotency_key="stop-empty-instruction",
        )
        self.assertEqual(result["kind"], "REQUEST_STOP")
        replay = service2.request_command(
            "task-1",
            expected_task_rev=3,
            run_id="run-1",
            epoch=1,
            kind="REQUEST_STOP",
            reason="operator stop",
            instruction="   ",
            actor="actor:U7",
            idempotency_key="stop-empty-instruction",
        )
        self.assertEqual(replay, result)
        row = _row(store2, "SELECT * FROM commands WHERE command_id = 'cmd-2'")
        self.assertIsNone(row["instruction"])
        queued = [
            json.loads(event["payload_json"])
            for event in _rows(
                store2, "SELECT * FROM outbox ORDER BY outbox_id"
            )
            if event["event_type"] == "CommandQueued"
        ]
        self.assertNotIn("instruction", queued[-1])

    def test_steer_idempotency_replay_key_reuse_and_in_flight_limit(self):
        store, service, _ = self.make_service()
        running_task(service)
        first = request_steer(
            service,
            instruction="first instruction",
            idempotency_key="steer-idem",
        )
        replay = request_steer(
            service,
            instruction="  first instruction  ",
            idempotency_key="steer-idem",
        )
        self.assertEqual(replay, first)
        with self.assertRaises(KeyReused) as reused:
            request_steer(
                service,
                instruction="changed instruction",
                idempotency_key="steer-idem",
            )
        self.assertEqual(reused.exception.code, "KEY_REUSED")
        with self.assertRaises(KeyReused):
            request_steer(
                service,
                instruction="first instruction",
                reason="different reason",
                idempotency_key="steer-idem",
            )
        with self.assertRaises(KeyReused):
            request_steer(
                service,
                expected_task_rev=2,
                instruction="first instruction",
                idempotency_key="steer-idem",
            )

        first_row = _row(
            store, "SELECT * FROM commands WHERE command_id = 'cmd-2'"
        )
        with self.assertRaises(Conflict) as pending_limit:
            request_steer(
                service,
                instruction="second instruction",
                idempotency_key="steer-second",
            )
        self.assertEqual(pending_limit.exception.code, "STEER_IN_PROGRESS")
        self.assertEqual(pending_limit.exception.status, 409)
        self.assertIn("cmd-2", pending_limit.exception.message)
        self.assertEqual(
            _row(store, "SELECT COUNT(*) AS n FROM commands")["n"],
            2,
        )
        with store.transaction() as conn:
            conn.execute(
                "UPDATE commands SET status = 'DELIVERED' "
                "WHERE command_id = 'cmd-2'"
            )
        with self.assertRaises(Conflict) as delivered_limit:
            request_steer(
                service,
                instruction="while delivered",
                idempotency_key="steer-delivered",
            )
        self.assertEqual(delivered_limit.exception.code, "STEER_IN_PROGRESS")
        self.assertIn("DELIVERED", delivered_limit.exception.message)
        service.claim_command(
            "cmd-2",
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        with self.assertRaises(Conflict) as accepted_limit:
            request_steer(
                service,
                instruction="third instruction",
                idempotency_key="steer-third",
            )
        self.assertEqual(accepted_limit.exception.code, "STEER_IN_PROGRESS")
        self.assertIn("ACCEPTED", accepted_limit.exception.message)

        service.submit_receipt(
            "cmd-2",
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
            native_ref="turn-1",
        )
        # Same-key replay still returns the cached 202 after terminal state.
        self.assertEqual(
            request_steer(
                service,
                instruction="first instruction",
                idempotency_key="steer-idem",
            ),
            first,
        )
        with self.assertRaises(KeyReused):
            request_steer(
                service,
                instruction="changed after terminal",
                idempotency_key="steer-idem",
            )
        second = request_steer(
            service,
            instruction="second instruction",
            idempotency_key="steer-second",
        )
        self.assertEqual(second["commandId"], "cmd-3")
        second_row = _row(
            store, "SELECT * FROM commands WHERE command_id = 'cmd-3'"
        )
        self.assertNotEqual(
            first_row["payload_digest"],
            second_row["payload_digest"],
        )
        self.assertEqual(service.get_task("task-1")["phase"], "RUNNING")
        self.assertEqual(service.get_task("task-1")["rev"], "3")

    def test_steer_receipts_record_only_and_terminal_replay(self):
        store, service, _ = self.make_service()
        running_task(service)
        before = self._task_state(store)
        request_steer(service, instruction="apply only to active turn")
        with self.assertRaises(Conflict) as not_authorized:
            service.consume_command(
                "cmd-2",
                run_id="run-1",
                epoch=1,
                observed_workspace_rev="W1",
                bound_digest="sha256:" + "0" * 64,
                capability_ref="K1",
                idempotency_key="steer-consume-not-allowed",
            )
        self.assertEqual(
            not_authorized.exception.code,
            "COMMAND_NOT_AUTHORIZED",
        )
        service.claim_command(
            "cmd-2",
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        outbox_before = _row(
            store, "SELECT COUNT(*) AS n FROM outbox"
        )["n"]
        receipt = service.submit_receipt(
            "cmd-2",
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
            native_ref="turn-42",
            observed_at="2026-12-22T09:00:01Z",
            reason="delivered to active turn",
        )
        self.assertEqual(receipt.task_phase, "RUNNING")
        self.assertEqual(receipt.task_rev, "3")
        self.assertEqual(receipt.command_status, "APPLIED")
        self.assertEqual(self._task_state(store), before)
        command = service.get_command("cmd-2")
        self.assertEqual(command["status"], "APPLIED")
        self.assertEqual(command["nativeReceipt"]["nativeRef"], "turn-42")
        self.assertEqual(
            command["nativeReceipt"]["reason"],
            "delivered to active turn",
        )
        latest = service.get_task("task-1")["latestControlCommand"]
        self.assertEqual(latest["kind"], "STEER_RUN")
        self.assertEqual(latest["status"], "APPLIED")
        self.assertEqual(latest["nativeReceipt"]["nativeRef"], "turn-42")
        self.assertEqual(
            _row(store, "SELECT COUNT(*) AS n FROM outbox")["n"],
            outbox_before + 1,
        )
        outbox_after_receipt = _row(
            store, "SELECT COUNT(*) AS n FROM outbox"
        )["n"]

        # Same-status replay is idempotent and keeps the original receipt.
        replay = service.submit_receipt(
            "cmd-2",
            run_id="run-1",
            epoch=1,
            receipt_seq="2",
            status="APPLIED",
            native_ref="turn-other",
        )
        self.assertEqual(replay.task_phase, "RUNNING")
        self.assertEqual(replay.command_status, "APPLIED")
        self.assertEqual(
            service.get_command("cmd-2")["nativeReceipt"]["nativeRef"],
            "turn-42",
        )
        self.assertEqual(
            _row(store, "SELECT COUNT(*) AS n FROM outbox")["n"],
            outbox_after_receipt,
        )
        with self.assertRaises(Conflict) as final:
            service.submit_receipt(
                "cmd-2",
                run_id="run-1",
                epoch=1,
                receipt_seq="3",
                status="REJECTED",
                reason="different",
            )
        self.assertEqual(final.exception.code, "COMMAND_FINAL")

        # REJECTED/UNSUPPORTED/UNKNOWN are accepted record-only, including
        # before any claim, and each terminal steer allows a later steer.
        for index, (status, reason, steer_key) in enumerate(
            (
                ("REJECTED", "stale: active turn changed", "steer-rejected"),
                (
                    "UNSUPPORTED",
                    "harness does not support native steer",
                    "steer-unsupported",
                ),
                ("UNKNOWN", "steer delivery outcome uncertain", "steer-unknown"),
            ),
            start=1,
        ):
            with self.subTest(status=status):
                queued = request_steer(
                    service,
                    instruction=f"steer {status}",
                    idempotency_key=steer_key,
                )
                command_id = queued["commandId"]
                recorded = service.submit_receipt(
                    command_id,
                    run_id="run-1",
                    epoch=1,
                    receipt_seq=str(index),
                    status=status,
                    reason=reason,
                )
                self.assertEqual(recorded.task_phase, "RUNNING")
                self.assertEqual(recorded.task_rev, "3")
                self.assertEqual(recorded.command_status, status)
                self.assertEqual(self._task_state(store), before)
                command = service.get_command(command_id)
                self.assertEqual(command["status"], status)
                self.assertEqual(command["nativeReceipt"]["reason"], reason)

        # Receipt binding mismatch is rejected without recording a terminal
        # status.
        bound = request_steer(
            service,
            instruction="binding check",
            idempotency_key="steer-binding",
        )
        for run_id, epoch in (("run-other", 1), ("run-1", 2)):
            with self.subTest(run_id=run_id, epoch=epoch):
                with self.assertRaises(Conflict) as binding:
                    service.submit_receipt(
                        bound["commandId"],
                        run_id=run_id,
                        epoch=epoch,
                        receipt_seq="1",
                        status="REJECTED",
                    )
                self.assertEqual(binding.exception.code, "COMMAND_BINDING")
        self.assertEqual(
            service.get_command(bound["commandId"])["status"],
            "PENDING",
        )
        service.submit_receipt(
            bound["commandId"],
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="REJECTED",
            reason="stale",
        )
        with self.assertRaises(NotFound):
            service.submit_receipt(
                "cmd-missing",
                run_id="run-1",
                epoch=1,
                receipt_seq="1",
                status="REJECTED",
            )

    def test_steer_receipt_after_stopping_cancelled_and_other_ended_turns(self):
        # STOPPING: steer receipt does not confirm stop or change latest stop.
        store, service, _ = self.make_service()
        running_task(service)
        steer = request_steer(service)
        stop = request_stop(service)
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
            status="UNSUPPORTED",
            reason="no cancellation primitive",
        )
        stopping_before = self._task_state(store)
        recorded = service.submit_receipt(
            steer["commandId"],
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
            native_ref="turn-1",
        )
        self.assertEqual(recorded.task_phase, "STOPPING")
        self.assertEqual(recorded.task_rev, "4")
        self.assertEqual(self._task_state(store), stopping_before)
        task = service.get_task("task-1")
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "4")
        self.assertEqual(task["latestControlCommand"]["commandId"], stop["commandId"])
        self.assertEqual(task["latestControlCommand"]["kind"], "REQUEST_STOP")
        self.assertEqual(task["latestControlCommand"]["status"], "UNSUPPORTED")
        self.assertEqual(
            task["latestControlCommand"]["instruction"],
            None,
        )
        self.assertEqual(
            service.get_command(stop["commandId"])["status"],
            "UNSUPPORTED",
        )

        # CANCELLED: late steer receipt is record-only; stop remains confirmed.
        store2, service2, _ = self.make_service()
        running_task(service2)
        steer2 = request_steer(service2)
        stop2 = request_stop(service2)
        service2.claim_command(
            stop2["commandId"],
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        service2.submit_receipt(
            stop2["commandId"],
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
            reason="cancelled",
        )
        cancelled_before = self._task_state(store2)
        self.assertEqual(cancelled_before["task"]["phase"], "CANCELLED")
        self.assertEqual(cancelled_before["run"]["state"], "CLOSED")
        late = service2.submit_receipt(
            steer2["commandId"],
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="REJECTED",
            reason="stale steer after cancellation",
        )
        self.assertEqual(late.task_phase, "CANCELLED")
        self.assertEqual(late.task_rev, "5")
        self.assertEqual(self._task_state(store2), cancelled_before)
        task2 = service2.get_task("task-1")
        self.assertEqual(task2["phase"], "CANCELLED")
        self.assertEqual(task2["latestControlCommand"]["kind"], "REQUEST_STOP")
        self.assertEqual(task2["latestControlCommand"]["status"], "APPLIED")
        self.assertEqual(
            service2.get_command(steer2["commandId"])["status"],
            "REJECTED",
        )

        # HOLDING and WAITING_DECISION (turn ended in a soft hold path).
        for final_phase in ("HOLDING", "WAITING_DECISION"):
            with self.subTest(final_phase=final_phase):
                hold_store, hold_service, _ = self.make_service()
                running_task(hold_service)
                held_steer = request_steer(hold_service)
                hold_service.hold_task("task-1", expected_rev=3)
                if final_phase == "WAITING_DECISION":
                    expires_at = "2026-12-22T09:15:00Z"
                    hold_service.open_approval(
                        run_id="run-1",
                        kind="CORRECTION",
                        decision_ref="D1",
                        expected_task_rev=4,
                        bound_facts=correction_bound_facts(
                            "run-1",
                            expires_at=expires_at,
                        ),
                        choices=[
                            "CORRECT",
                            "REPLAN",
                            "REQUEST_REVISION",
                            "CANCEL",
                        ],
                        expires_at=expires_at,
                        idempotency_key="hold-approval",
                    )
                ended_before = self._task_state(hold_store)
                recorded = hold_service.submit_receipt(
                    held_steer["commandId"],
                    run_id="run-1",
                    epoch=1,
                    receipt_seq="1",
                    status="UNKNOWN",
                    reason="turn ended before steer delivery",
                )
                self.assertEqual(recorded.task_phase, final_phase)
                self.assertEqual(self._task_state(hold_store), ended_before)

        # VERIFYING (non-eligible evidence bundle ended the active turn).
        verify_store, verify_service, _ = self.make_service()
        running_task(verify_service)
        verify_steer = request_steer(verify_service)
        verify_service.submit_bundle(
            "run-1",
            workspace_rev="W1",
            goal_version="1",
            plan_ref="S1",
            bundle_ref="B1",
            assertion_results=[assertion_result("AC01", "FAIL")],
            artifact_ref="artifact:W1",
            idempotency_key="verify-bundle",
        )
        verifying_before = self._task_state(verify_store)
        recorded = verify_service.submit_receipt(
            verify_steer["commandId"],
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="UNSUPPORTED",
            reason="no native steer",
        )
        self.assertEqual(recorded.task_phase, "VERIFYING")
        self.assertEqual(self._task_state(verify_store), verifying_before)

    def test_stop_cancel_during_steer_and_steer_ignored_by_stop_retry(self):
        # STOP and CANCEL remain allowed while a steer is in flight.
        for stop_kind in ("REQUEST_STOP", "CANCEL_RUN"):
            with self.subTest(stop_kind=stop_kind):
                store, service, _ = self.make_service()
                running_task(service)
                steer = request_steer(service)
                stop = request_stop(
                    service,
                    kind=stop_kind,
                    idempotency_key=f"{stop_kind.lower()}-during-steer",
                )
                self.assertEqual(stop["phase"], "STOPPING")
                self.assertEqual(stop["taskRev"], "4")
                self.assertEqual(
                    service.get_task("task-1")["latestControlCommand"]["kind"],
                    stop_kind,
                )
                self.assertIsNone(
                    service.get_task("task-1")["latestControlCommand"][
                        "instruction"
                    ]
                )
                self.assertEqual(
                    service.get_command(steer["commandId"])["status"],
                    "PENDING",
                )
                self.assertEqual(
                    _row(store, "SELECT state FROM runs WHERE run_id = 'run-1'")[
                        "state"
                    ],
                    "STOP_REQUESTED",
                )

        # Stop retry ignores a pending steer for in-flight/latest checks.
        store, service, _ = self.make_service()
        running_task(service)
        steer = request_steer(service, instruction="still pending")
        stop = request_stop(service)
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
            status="UNSUPPORTED",
            reason="no native cancel",
        )
        self.assertEqual(
            service.get_command(steer["commandId"])["status"],
            "PENDING",
        )
        retry = request_stop(
            service,
            expected_task_rev=4,
            idempotency_key="stop-retry-with-steer",
        )
        self.assertEqual(retry["phase"], "STOPPING")
        self.assertEqual(retry["taskRev"], "5")
        self.assertEqual(retry["commandId"], "cmd-4")
        service.claim_command(
            retry["commandId"],
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        service.submit_receipt(
            retry["commandId"],
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
            reason="cancelled",
        )
        self.assertEqual(service.get_task("task-1")["phase"], "CANCELLED")
        self.assertEqual(service.get_task("task-1")["rev"], "6")
        # Late steer receipt after cancellation is still record-only.
        recorded = service.submit_receipt(
            steer["commandId"],
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="REJECTED",
            reason="stale steer",
        )
        self.assertEqual(recorded.task_phase, "CANCELLED")
        self.assertEqual(recorded.task_rev, "6")
        self.assertEqual(
            service.get_task("task-1")["latestControlCommand"]["commandId"],
            retry["commandId"],
        )
        self.assertEqual(
            service.get_task("task-1")["latestControlCommand"]["status"],
            "APPLIED",
        )

    def test_steer_rejected_in_non_active_phases_and_binding_errors(self):
        # QUEUED has no current run -> NO_ACTIVE_RUN.
        store, service, _ = self.make_service()
        create_task(service)
        with self.assertRaises(Conflict) as no_run:
            request_steer(service, expected_task_rev=1)
        self.assertEqual(no_run.exception.code, "NO_ACTIVE_RUN")

        # Active-phase binding errors.
        store, service, _ = self.make_service()
        running_task(service)
        for kwargs, code, status in (
            (dict(expected_task_rev=2), "REV_CONFLICT", 409),
            (dict(run_id="run-other"), "RUN_CONFLICT", 409),
            (dict(epoch=2), "EPOCH_STALE", 412),
        ):
            with self.subTest(code=code):
                with self.assertRaises(Conflict) as raised:
                    request_steer(
                        service,
                        idempotency_key=f"binding-{code}",
                        **kwargs,
                    )
                self.assertEqual(raised.exception.code, code)
                self.assertEqual(raised.exception.status, status)
        self.assertEqual(service.get_task("task-1")["phase"], "RUNNING")
        self.assertEqual(service.get_task("task-1")["rev"], "3")

        # HOLDING, WAITING_DECISION, STOPPING, CANCELLED, VERIFYING,
        # AWAITING_ACCEPTANCE and DONE all reject STEER_RUN with
        # INVALID_TASK_STATE.
        def assert_invalid_phase(service, phase, rev):
            self.assertEqual(service.get_task("task-1")["phase"], phase)
            self.assertEqual(service.get_task("task-1")["rev"], str(rev))
            with self.assertRaises(Conflict) as raised:
                request_steer(
                    service,
                    expected_task_rev=rev,
                    idempotency_key=f"phase-{phase.lower()}",
                )
            self.assertEqual(raised.exception.code, "INVALID_TASK_STATE")
            self.assertEqual(raised.exception.status, 409)
            self.assertEqual(service.get_task("task-1")["phase"], phase)
            self.assertEqual(service.get_task("task-1")["rev"], str(rev))

        store_hold, service_hold, _ = self.make_service()
        running_task(service_hold)
        service_hold.hold_task("task-1", expected_rev=3)
        assert_invalid_phase(service_hold, "HOLDING", 4)
        expires_at = "2026-12-22T09:15:00Z"
        service_hold.open_approval(
            run_id="run-1",
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts("run-1", expires_at=expires_at),
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key="waiting-approval",
        )
        assert_invalid_phase(service_hold, "WAITING_DECISION", 5)

        store_stop, service_stop, _ = self.make_service()
        running_task(service_stop)
        stop = request_stop(service_stop)
        assert_invalid_phase(service_stop, "STOPPING", 4)
        service_stop.claim_command(
            stop["commandId"],
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        service_stop.submit_receipt(
            stop["commandId"],
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
        )
        assert_invalid_phase(service_stop, "CANCELLED", 5)

        store_verify, service_verify, _ = self.make_service()
        running_task(service_verify)
        service_verify.submit_bundle(
            "run-1",
            workspace_rev="W1",
            goal_version="1",
            plan_ref="S1",
            bundle_ref="B1",
            assertion_results=[assertion_result("AC01", "FAIL")],
            artifact_ref="artifact:W1",
            idempotency_key="verify-invalid-phase",
        )
        assert_invalid_phase(service_verify, "VERIFYING", 4)

        store_aw, service_aw, _ = self.make_service()
        running_task(service_aw)
        bundle = service_aw.submit_bundle(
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
            idempotency_key="awaiting-bundle",
        )
        assert_invalid_phase(service_aw, "AWAITING_ACCEPTANCE", 5)
        decision = service_aw.decide_approval(
            approval_id=bundle["approvalId"],
            choice="ACCEPT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=service_aw.get_approval(bundle["approvalId"])[
                "boundDigest"
            ],
            actor="actor:U7",
            idempotency_key="done-decision",
        )
        self.assertEqual(decision["taskPhase"], "DONE")
        assert_invalid_phase(service_aw, "DONE", 6)


class SteerRunApiTests(unittest.TestCase):
    def setUp(self):
        store, self.service, self.clock = make_service()
        self.addCleanup(store.close)
        self.store = store
        self.app = CoordinatorApp(self.service)
        self.base_headers = {
            "Idempotency-Key": "steer-api-task",
            "X-Actor": "actor:U7",
        }

    def _post(self, path, payload, headers=None):
        return self.app.handle(
            "POST",
            path,
            headers if headers is not None else self.base_headers,
            json.dumps(payload).encode("utf-8"),
        )

    def _start_running(self):
        status, created = self._post("/v1/tasks", p2_request())
        self.assertEqual(status, 201)
        status, claim = self._post(
            f"/v1/commands/{created['commandId']}/claim",
            {"nodeId": "N3", "capabilityRef": "K1"},
            {"Idempotency-Key": "steer-api-claim"},
        )
        self.assertEqual(status, 200)
        status, receipt = self._post(
            f"/v1/commands/{created['commandId']}/receipts",
            {
                "runId": claim["runId"],
                "epoch": "1",
                "receiptSeq": "1",
                "status": "APPLIED",
            },
            {"Idempotency-Key": "steer-api-receipt"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(receipt["taskPhase"], "RUNNING")
        return created, claim

    def _steer_body(self, **overrides):
        body = {
            "expectedTaskRev": "3",
            "runId": "run-1",
            "epoch": "1",
            "kind": "STEER_RUN",
            "instruction": "focus on the failing test",
            "reason": "web client: steer active turn",
        }
        body.update(overrides)
        return body

    def test_api_steer_lifecycle_projection_and_receipts(self):
        self._start_running()
        status, task_before = self.app.handle("GET", "/v1/tasks/task-1", {}, b"")
        self.assertEqual(status, 200)
        self.assertIsNone(task_before["latestControlCommand"])
        before_state = {
            "task": _row(self.store, "SELECT * FROM tasks WHERE task_id='task-1'"),
            "run": _row(self.store, "SELECT * FROM runs WHERE run_id='run-1'"),
            "lease": _row(
                self.store, "SELECT * FROM leases WHERE task_id='task-1'"
            ),
        }
        status, result = self._post(
            "/v1/tasks/task-1/commands",
            self._steer_body(instruction="  focus on the failing test  "),
            {"Idempotency-Key": "steer-api-1", "X-Actor": "actor:U7"},
        )
        self.assertEqual(status, 202)
        self.assertEqual(
            result,
            {
                "taskId": "task-1",
                "commandId": "cmd-2",
                "kind": "STEER_RUN",
                "status": "PENDING",
                "phase": "RUNNING",
                "taskRev": "3",
                "commandUrl": "/v1/commands/cmd-2",
            },
        )
        after_state = {
            "task": _row(self.store, "SELECT * FROM tasks WHERE task_id='task-1'"),
            "run": _row(self.store, "SELECT * FROM runs WHERE run_id='run-1'"),
            "lease": _row(
                self.store, "SELECT * FROM leases WHERE task_id='task-1'"
            ),
        }
        self.assertEqual(after_state, before_state)

        status, task = self.app.handle("GET", "/v1/tasks/task-1", {}, b"")
        self.assertEqual(status, 200)
        self.assertEqual(task["phase"], "RUNNING")
        self.assertEqual(task["rev"], "3")
        latest = task["latestControlCommand"]
        self.assertEqual(latest["commandId"], "cmd-2")
        self.assertEqual(latest["kind"], "STEER_RUN")
        self.assertEqual(latest["status"], "PENDING")
        self.assertEqual(latest["instruction"], "focus on the failing test")
        self.assertEqual(latest["createdAt"], "2026-12-22T09:00:00Z")
        self.assertIsNone(latest["nativeReceipt"])
        self.assertEqual(task["approvals"], [])

        status, command = self.app.handle(
            "GET", "/v1/commands/cmd-2", {}, b""
        )
        self.assertEqual(status, 200)
        self.assertEqual(command["instruction"], "focus on the failing test")
        self.assertEqual(command["createdAt"], "2026-12-22T09:00:00Z")

        status, page = self.app.handle(
            "GET", "/v1/nodes/N3/commands?afterCursor=0&waitSeconds=0", {}, b""
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [
                (item["commandId"], item["kind"], item["instruction"])
                for item in page["commands"]
            ],
            [("cmd-2", "STEER_RUN", "focus on the failing test")],
        )
        self.assertEqual(
            page["commands"][0]["createdAt"],
            "2026-12-22T09:00:00Z",
        )

        status, second = self._post(
            "/v1/tasks/task-1/commands",
            self._steer_body(instruction="second steer"),
            {"Idempotency-Key": "steer-api-2", "X-Actor": "actor:U7"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(second["code"], "STEER_IN_PROGRESS")
        self.assertIn("cmd-2", second["message"])

        status, claimed = self._post(
            "/v1/commands/cmd-2/claim",
            {"nodeId": "N3", "capabilityRef": "K1", "expectedEpoch": "1"},
            {"Idempotency-Key": "steer-api-claim-steer"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(claimed["commandId"], "cmd-2")
        status, receipt = self._post(
            "/v1/commands/cmd-2/receipts",
            {
                "runId": "run-1",
                "epoch": "1",
                "receiptSeq": "1",
                "status": "APPLIED",
                "nativeRef": "turn-7",
                "observedAt": "2026-12-22T09:00:01Z",
                "reason": "delivered to active turn",
            },
            {"Idempotency-Key": "steer-api-receipt-steer"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(receipt["taskPhase"], "RUNNING")
        self.assertEqual(receipt["taskRev"], "3")
        self.assertEqual(receipt["commandStatus"], "APPLIED")
        status, task = self.app.handle("GET", "/v1/tasks/task-1", {}, b"")
        self.assertEqual(task["phase"], "RUNNING")
        self.assertEqual(task["rev"], "3")
        self.assertEqual(task["latestControlCommand"]["status"], "APPLIED")
        self.assertEqual(
            task["latestControlCommand"]["nativeReceipt"]["nativeRef"],
            "turn-7",
        )
        self.assertEqual(
            task["latestControlCommand"]["nativeReceipt"]["reason"],
            "delivered to active turn",
        )
        # Same-status receipt replay is idempotent; changed status rejects.
        status, replay = self._post(
            "/v1/commands/cmd-2/receipts",
            {
                "runId": "run-1",
                "epoch": "1",
                "receiptSeq": "2",
                "status": "APPLIED",
            },
            {"Idempotency-Key": "steer-api-receipt-replay"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(replay["commandStatus"], "APPLIED")
        status, changed = self._post(
            "/v1/commands/cmd-2/receipts",
            {
                "runId": "run-1",
                "epoch": "1",
                "receiptSeq": "3",
                "status": "REJECTED",
            },
            {"Idempotency-Key": "steer-api-receipt-changed"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(changed["code"], "COMMAND_FINAL")

    def test_api_steer_validation_errors_and_stop_during_steer(self):
        self._start_running()
        invalid_bodies = [
            ("missing-instruction", {k: v for k, v in self._steer_body().items() if k != "instruction"}),
            ("empty-instruction", self._steer_body(instruction="")),
            ("whitespace-instruction", self._steer_body(instruction="  \n\t ")),
            ("oversize-instruction", self._steer_body(instruction="x" * 4001)),
            ("nul-instruction", self._steer_body(instruction="bad\x00steer")),
            ("nonsteer-instruction", {**self._steer_body(), "kind": "REQUEST_STOP"}),
            ("stale-rev", self._steer_body(expectedTaskRev="2")),
            ("wrong-run", self._steer_body(runId="run-other")),
            ("wrong-epoch", self._steer_body(epoch="2")),
        ]
        for label, body in invalid_bodies:
            with self.subTest(label=label):
                status, error = self._post(
                    "/v1/tasks/task-1/commands",
                    body,
                    {
                        "Idempotency-Key": f"api-invalid-{label}",
                        "X-Actor": "actor:U7",
                    },
                )
                expected_status = 400
                expected_code = "INVALID_REQUEST"
                if label == "stale-rev":
                    expected_status, expected_code = 409, "REV_CONFLICT"
                elif label == "wrong-run":
                    expected_status, expected_code = 409, "RUN_CONFLICT"
                elif label == "wrong-epoch":
                    expected_status, expected_code = 412, "EPOCH_STALE"
                self.assertEqual(status, expected_status)
                self.assertEqual(error["code"], expected_code)
        self.assertEqual(
            _row(self.store, "SELECT COUNT(*) AS n FROM commands")["n"],
            1,
        )
        self.assertEqual(self.service.get_task("task-1")["phase"], "RUNNING")
        self.assertEqual(self.service.get_task("task-1")["rev"], "3")

        status, queued = self._post(
            "/v1/tasks/task-1/commands",
            self._steer_body(),
            {"Idempotency-Key": "steer-api-stop-flow", "X-Actor": "actor:U7"},
        )
        self.assertEqual(status, 202)
        status, stop = self._post(
            "/v1/tasks/task-1/commands",
            {
                "expectedTaskRev": "3",
                "runId": "run-1",
                "epoch": "1",
                "kind": "REQUEST_STOP",
                "reason": "operator stop during steer",
            },
            {"Idempotency-Key": "stop-api-during-steer", "X-Actor": "actor:U7"},
        )
        self.assertEqual(status, 202)
        self.assertEqual(stop["phase"], "STOPPING")
        self.assertEqual(stop["taskRev"], "4")
        status, task = self.app.handle("GET", "/v1/tasks/task-1", {}, b"")
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "4")
        self.assertEqual(task["latestControlCommand"]["kind"], "REQUEST_STOP")
        self.assertIsNone(task["latestControlCommand"]["instruction"])
        status, steer_view = self.app.handle(
            "GET", "/v1/commands/cmd-2", {}, b""
        )
        self.assertEqual(status, 200)
        self.assertEqual(steer_view["status"], "PENDING")
        status, steer_error = self._post(
            "/v1/tasks/task-1/commands",
            self._steer_body(expectedTaskRev="4"),
            {"Idempotency-Key": "steer-while-stopping", "X-Actor": "actor:U7"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(steer_error["code"], "INVALID_TASK_STATE")

        # Stop receipt APPLIED cancels the task; steer receipt afterwards is
        # record-only and never changes phase/rev or the stop outcome.
        status, claimed = self._post(
            "/v1/commands/cmd-3/claim",
            {"nodeId": "N3", "capabilityRef": "K1", "expectedEpoch": "1"},
            {"Idempotency-Key": "stop-api-claim"},
        )
        self.assertEqual(status, 200)
        status, stop_receipt = self._post(
            "/v1/commands/cmd-3/receipts",
            {
                "runId": "run-1",
                "epoch": "1",
                "receiptSeq": "1",
                "status": "APPLIED",
                "reason": "cancelled",
            },
            {"Idempotency-Key": "stop-api-receipt"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(stop_receipt["taskPhase"], "CANCELLED")
        self.assertEqual(stop_receipt["taskRev"], "5")
        status, late_steer = self._post(
            "/v1/commands/cmd-2/receipts",
            {
                "runId": "run-1",
                "epoch": "1",
                "receiptSeq": "1",
                "status": "REJECTED",
                "reason": "stale steer after cancellation",
            },
            {"Idempotency-Key": "steer-api-late-receipt"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(late_steer["taskPhase"], "CANCELLED")
        self.assertEqual(late_steer["taskRev"], "5")
        self.assertEqual(late_steer["commandStatus"], "REJECTED")
        status, task = self.app.handle("GET", "/v1/tasks/task-1", {}, b"")
        self.assertEqual(task["phase"], "CANCELLED")
        self.assertEqual(task["rev"], "5")
        self.assertEqual(task["latestControlCommand"]["kind"], "REQUEST_STOP")
        self.assertEqual(task["latestControlCommand"]["status"], "APPLIED")
        status, steer_view = self.app.handle(
            "GET", "/v1/commands/cmd-2", {}, b""
        )
        self.assertEqual(steer_view["status"], "REJECTED")
        self.assertEqual(
            steer_view["nativeReceipt"]["reason"],
            "stale steer after cancellation",
        )


if __name__ == "__main__":
    unittest.main()
