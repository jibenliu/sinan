"""Control for WebClientTests."""

import json

from services.coordinator.tests.helpers import p2_request


class ControlCases:
    def test_api_proxy_dev_p4_stop_stopping_to_cancelled(self):
        status, body = self.create_task_via_proxy()
        self.assertEqual(status, 201)
        created = json.loads(body)

        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        self.assertIsNone(task["currentRunId"])
        self.assertIsNone(task["currentRunEpoch"])
        self.assertIsNone(task["latestControlCommand"])

        # No active run yet: P4 cannot stop a QUEUED task.
        status, body = self.command_via_proxy(
            kind="REQUEST_STOP",
            expected_rev="1",
            idempotency_key="ui-control:queued",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "NO_ACTIVE_RUN")

        claimed = self.service.claim_command(
            created["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        self.assertEqual(claimed.run_id, "run-1")
        self.assertEqual(claimed.epoch, 1)
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "PREPARING")
        self.assertEqual(task["rev"], "2")
        self.assertEqual(task["currentRunId"], "run-1")
        self.assertEqual(task["currentRunEpoch"], "1")
        self.assertIsNone(task["latestControlCommand"])

        status, body = self.command_via_proxy(
            kind="REQUEST_STOP",
            expected_rev="2",
            reason="web client: request stop",
        )
        self.assertEqual(status, 202)
        accepted = body
        self.assertEqual(accepted["taskId"], "task-1")
        self.assertEqual(accepted["commandId"], "cmd-2")
        self.assertEqual(accepted["kind"], "REQUEST_STOP")
        self.assertEqual(accepted["status"], "PENDING")
        self.assertEqual(accepted["phase"], "STOPPING")
        self.assertEqual(accepted["taskRev"], "3")
        self.assertEqual(accepted["commandUrl"], "/v1/commands/cmd-2")
        self.assertNotEqual(accepted["phase"], "CANCELLED")

        # Idempotent replay, KEY_REUSED on a changed payload, and a second P4
        # while the control is still PENDING is CONTROL_IN_PROGRESS.
        status, body = self.command_via_proxy(
            kind="REQUEST_STOP",
            expected_rev="2",
            reason="web client: request stop",
        )
        self.assertEqual(status, 202)
        self.assertEqual(body, accepted)
        status, body = self.command_via_proxy(
            kind="REQUEST_STOP",
            expected_rev="2",
            reason="different reason",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "KEY_REUSED")
        status, body = self.command_via_proxy(
            kind="CANCEL_RUN",
            expected_rev="3",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "CONTROL_IN_PROGRESS")
        self.assertIn("cmd-2", body["message"])

        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "3")
        self.assertEqual(task["currentRunId"], "run-1")
        self.assertEqual(task["currentRunEpoch"], "1")
        control = task["latestControlCommand"]
        self.assertEqual(control["commandId"], "cmd-2")
        self.assertEqual(control["kind"], "REQUEST_STOP")
        self.assertEqual(control["status"], "PENDING")
        self.assertEqual(control["runId"], "run-1")
        self.assertEqual(control["epoch"], "1")
        self.assertEqual(control["expectedPhase"], "STOPPING")
        self.assertEqual(control["targetNodeId"], "N3")
        self.assertIsNone(control["claimedBy"])
        self.assertIsNone(control["nativeReceipt"])

        status, page = self.json_request(
            "GET",
            "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=10",
        )
        self.assertEqual(status, 200)
        self.assertEqual(page["items"][0]["phase"], "STOPPING")
        self.assertEqual(page["items"][0]["rev"], "3")

        # An interrupted turn receipt while STOPPING is recorded without
        # changing phase/rev or the pending control command.
        interrupted = self.service.submit_receipt(
            created["commandId"],
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
        )
        self.assertEqual(interrupted.task_phase, "STOPPING")
        self.assertEqual(interrupted.task_rev, "3")
        self.assertEqual(interrupted.command_status, "APPLIED")
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "3")
        self.assertEqual(task["latestControlCommand"]["commandId"], "cmd-2")
        self.assertEqual(task["latestControlCommand"]["status"], "PENDING")

        # Only the control command's APPLIED receipt confirms CANCELLED.
        self.service.claim_command(
            "cmd-2",
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        cancelled = self.service.submit_receipt(
            "cmd-2",
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
            reason="native turn cancellation applied; lease released",
        )
        self.assertEqual(cancelled.task_phase, "CANCELLED")
        self.assertEqual(cancelled.task_rev, "4")
        self.assertEqual(cancelled.command_status, "APPLIED")
        run = self.store.query_one(
            "SELECT state FROM runs WHERE run_id = ?",
            ("run-1",),
        )
        self.assertEqual(run["state"], "CLOSED")

        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "CANCELLED")
        self.assertEqual(task["rev"], "4")
        control = task["latestControlCommand"]
        self.assertEqual(control["commandId"], "cmd-2")
        self.assertEqual(control["status"], "APPLIED")
        self.assertEqual(control["claimedBy"], "N3")
        self.assertEqual(control["nativeReceipt"]["status"], "APPLIED")
        self.assertEqual(
            control["nativeReceipt"]["reason"],
            "native turn cancellation applied; lease released",
        )
        status, page = self.json_request(
            "GET",
            "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=10",
        )
        self.assertEqual(page["items"][0]["phase"], "CANCELLED")
        self.assertEqual(page["items"][0]["rev"], "4")

    def test_api_proxy_dev_p4_unsupported_then_retry_to_cancelled(self):
        status, body = self.create_task_via_proxy()
        self.assertEqual(status, 201)
        created = json.loads(body)
        self.claim_and_apply(created["commandId"])
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "RUNNING")
        self.assertEqual(task["rev"], "3")
        self.assertEqual(task["currentRunId"], "run-1")
        self.assertEqual(task["currentRunEpoch"], "1")

        status, body = self.command_via_proxy(
            kind="CANCEL_RUN",
            expected_rev="3",
            reason="web client: cancel run",
        )
        self.assertEqual(status, 202)
        self.assertEqual(body["commandId"], "cmd-2")
        self.assertEqual(body["phase"], "STOPPING")
        self.assertEqual(body["taskRev"], "4")

        self.service.claim_command(
            "cmd-2",
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        unsupported = self.service.submit_receipt(
            "cmd-2",
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="UNSUPPORTED",
            reason="native turn cancellation is not supported",
        )
        self.assertEqual(unsupported.task_phase, "STOPPING")
        self.assertEqual(unsupported.task_rev, "4")
        self.assertEqual(unsupported.command_status, "UNSUPPORTED")

        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "4")
        self.assertEqual(task["currentRunId"], "run-1")
        control = task["latestControlCommand"]
        self.assertEqual(control["commandId"], "cmd-2")
        self.assertEqual(control["kind"], "CANCEL_RUN")
        self.assertEqual(control["status"], "UNSUPPORTED")
        self.assertEqual(control["claimedBy"], "N3")
        self.assertEqual(control["nativeReceipt"]["status"], "UNSUPPORTED")
        self.assertEqual(
            control["nativeReceipt"]["reason"],
            "native turn cancellation is not supported",
        )
        run = self.store.query_one(
            "SELECT state FROM runs WHERE run_id = ?",
            ("run-1",),
        )
        self.assertEqual(run["state"], "STOP_REQUESTED")
        status, page = self.json_request(
            "GET",
            "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=10",
        )
        self.assertEqual(page["items"][0]["phase"], "STOPPING")

        # REQUEST_REPLAN remains invalid while STOPPING.
        status, body = self.command_via_proxy(
            kind="REQUEST_REPLAN",
            expected_rev="4",
            idempotency_key="ui-control:replan-while-stopping",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "INVALID_TASK_STATE")

        # Degraded control + no in-flight control -> retry is accepted, keeps
        # STOPPING, bumps taskRev, and returns a fresh command id.
        retry_key = "ui-control-retry:task-1:CANCEL_RUN:4:run-1:1:cmd-2"
        retry_reason = "web client: retry cancel run after UNSUPPORTED"
        status, body = self.command_via_proxy(
            kind="CANCEL_RUN",
            expected_rev="4",
            reason=retry_reason,
            idempotency_key=retry_key,
        )
        self.assertEqual(status, 202)
        retried = body
        self.assertEqual(retried["taskId"], "task-1")
        self.assertEqual(retried["commandId"], "cmd-3")
        self.assertEqual(retried["kind"], "CANCEL_RUN")
        self.assertEqual(retried["status"], "PENDING")
        self.assertEqual(retried["phase"], "STOPPING")
        self.assertEqual(retried["taskRev"], "5")
        self.assertEqual(retried["commandUrl"], "/v1/commands/cmd-3")
        self.assertNotEqual(retried["phase"], "CANCELLED")

        # Same retry key + payload replays; a changed payload is KEY_REUSED.
        status, body = self.command_via_proxy(
            kind="CANCEL_RUN",
            expected_rev="4",
            reason=retry_reason,
            idempotency_key=retry_key,
        )
        self.assertEqual(status, 202)
        self.assertEqual(body, retried)
        status, body = self.command_via_proxy(
            kind="CANCEL_RUN",
            expected_rev="4",
            reason="different retry reason",
            idempotency_key=retry_key,
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "KEY_REUSED")

        # A new key while the fresh control is PENDING is rejected.
        status, body = self.command_via_proxy(
            kind="CANCEL_RUN",
            expected_rev="5",
            idempotency_key="ui-control-retry:task-1:CANCEL_RUN:5:run-1:1:cmd-3",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "CONTROL_IN_PROGRESS")

        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "5")
        self.assertEqual(task["currentRunId"], "run-1")
        self.assertEqual(task["currentRunEpoch"], "1")
        control = task["latestControlCommand"]
        self.assertEqual(control["commandId"], "cmd-3")
        self.assertEqual(control["kind"], "CANCEL_RUN")
        self.assertEqual(control["status"], "PENDING")
        self.assertEqual(control["expectedPhase"], "STOPPING")
        self.assertIsNone(control["claimedBy"])
        self.assertIsNone(control["nativeReceipt"])
        # The degraded command remains terminal for audit.
        commands = self.store.query_all(
            "SELECT command_id, status FROM commands WHERE task_id = ? ORDER BY rowid",
            ("task-1",),
        )
        statuses = {row["command_id"]: row["status"] for row in commands}
        self.assertEqual(statuses["cmd-2"], "UNSUPPORTED")
        self.assertEqual(statuses["cmd-3"], "PENDING")
        status, page = self.json_request(
            "GET",
            "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=10",
        )
        self.assertEqual(page["items"][0]["phase"], "STOPPING")
        self.assertEqual(page["items"][0]["rev"], "5")

        # Node claims the fresh retry control and confirms with APPLIED.
        self.service.claim_command(
            "cmd-3",
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        cancelled = self.service.submit_receipt(
            "cmd-3",
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
            reason="native turn cancellation applied; lease released",
        )
        self.assertEqual(cancelled.task_phase, "CANCELLED")
        self.assertEqual(cancelled.task_rev, "6")
        self.assertEqual(cancelled.command_status, "APPLIED")
        run = self.store.query_one(
            "SELECT state FROM runs WHERE run_id = ?",
            ("run-1",),
        )
        self.assertEqual(run["state"], "CLOSED")
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "CANCELLED")
        self.assertEqual(task["rev"], "6")
        control = task["latestControlCommand"]
        self.assertEqual(control["commandId"], "cmd-3")
        self.assertEqual(control["status"], "APPLIED")
        self.assertEqual(control["claimedBy"], "N3")
        self.assertEqual(control["nativeReceipt"]["status"], "APPLIED")
        self.assertEqual(
            control["nativeReceipt"]["reason"],
            "native turn cancellation applied; lease released",
        )
        status, page = self.json_request(
            "GET",
            "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=10",
        )
        self.assertEqual(page["items"][0]["phase"], "CANCELLED")
        self.assertEqual(page["items"][0]["rev"], "6")

        # Same retry key/payload replays even after CANCELLED; a new retry key
        # after CANCELLED is invalid.
        status, body = self.command_via_proxy(
            kind="CANCEL_RUN",
            expected_rev="4",
            reason=retry_reason,
            idempotency_key=retry_key,
        )
        self.assertEqual(status, 202)
        self.assertEqual(body, retried)
        status, body = self.command_via_proxy(
            kind="CANCEL_RUN",
            expected_rev="6",
            idempotency_key="ui-control-retry:task-1:CANCEL_RUN:6:run-1:1:cmd-3",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "INVALID_TASK_STATE")

    def test_api_proxy_p4_stopping_retry_gating_and_errors(self):
        status, body = self.create_task_via_proxy()
        self.assertEqual(status, 201)
        created = json.loads(body)
        self.claim_and_apply(created["commandId"])
        status, body = self.command_via_proxy(
            kind="CANCEL_RUN",
            expected_rev="3",
        )
        self.assertEqual(status, 202)
        self.assertEqual(body["commandId"], "cmd-2")
        self.assertEqual(body["taskRev"], "4")

        # Retry while the initial control is PENDING is CONTROL_IN_PROGRESS.
        status, body = self.command_via_proxy(
            kind="CANCEL_RUN",
            expected_rev="4",
            idempotency_key="ui-control-retry:in-flight",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "CONTROL_IN_PROGRESS")

        # A STOPPING task whose latest control is APPLIED (non-degraded) is not
        # retryable.
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE commands SET status = 'APPLIED' WHERE command_id = ?",
                ("cmd-2",),
            )
        status, body = self.command_via_proxy(
            kind="CANCEL_RUN",
            expected_rev="4",
            idempotency_key="ui-control-retry:not-retryable",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "CONTROL_NOT_RETRYABLE")

        # Restore a terminal degraded status: retry input errors are reported
        # before a valid retry is accepted.
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE commands SET status = 'UNSUPPORTED' WHERE command_id = ?",
                ("cmd-2",),
            )
        status, body = self.command_via_proxy(
            kind="CANCEL_RUN",
            expected_rev="3",
            idempotency_key="ui-control-retry:stale-rev",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "REV_CONFLICT")
        status, body = self.command_via_proxy(
            kind="CANCEL_RUN",
            expected_rev="4",
            run_id="run-9",
            idempotency_key="ui-control-retry:wrong-run",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "RUN_CONFLICT")
        status, body = self.command_via_proxy(
            kind="CANCEL_RUN",
            expected_rev="4",
            epoch="9",
            idempotency_key="ui-control-retry:stale-epoch",
        )
        self.assertEqual(status, 412)
        self.assertEqual(body["code"], "EPOCH_STALE")
        status, body = self.command_via_proxy(
            kind="REQUEST_REPLAN",
            expected_rev="4",
            idempotency_key="ui-control-retry:replan",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "INVALID_TASK_STATE")

        status, body = self.command_via_proxy(
            kind="CANCEL_RUN",
            expected_rev="4",
            reason="web client: retry cancel run after UNSUPPORTED",
            idempotency_key="ui-control-retry:task-1:CANCEL_RUN:4:run-1:1:cmd-2",
        )
        self.assertEqual(status, 202)
        self.assertEqual(body["commandId"], "cmd-3")
        self.assertEqual(body["phase"], "STOPPING")
        self.assertEqual(body["taskRev"], "5")
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "5")
        self.assertEqual(task["latestControlCommand"]["commandId"], "cmd-3")
        self.assertEqual(task["latestControlCommand"]["status"], "PENDING")

        # Another degraded receipt makes the task retryable again; a new key
        # creates a new retry command while eligible.
        self.service.claim_command(
            "cmd-3",
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        rejected = self.service.submit_receipt(
            "cmd-3",
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="REJECTED",
            reason="native turn cancellation rejected",
        )
        self.assertEqual(rejected.task_phase, "STOPPING")
        self.assertEqual(rejected.task_rev, "5")
        self.assertEqual(rejected.command_status, "REJECTED")
        status, body = self.command_via_proxy(
            kind="CANCEL_RUN",
            expected_rev="5",
            reason="web client: retry cancel run after REJECTED",
            idempotency_key="ui-control-retry:task-1:CANCEL_RUN:5:run-1:1:cmd-3",
        )
        self.assertEqual(status, 202)
        self.assertEqual(body["commandId"], "cmd-4")
        self.assertEqual(body["phase"], "STOPPING")
        self.assertEqual(body["taskRev"], "6")
        self.assertNotEqual(body["phase"], "CANCELLED")
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "6")
        self.assertEqual(task["latestControlCommand"]["commandId"], "cmd-4")
        self.assertEqual(task["latestControlCommand"]["status"], "PENDING")

        # A degraded CANCEL_RUN can be retried as REQUEST_STOP (the UI lets the
        # user choose either intent) with a fresh key for the new state.
        self.service.claim_command(
            "cmd-4",
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        still_unsupported = self.service.submit_receipt(
            "cmd-4",
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="UNSUPPORTED",
            reason="native turn cancellation is not supported",
        )
        self.assertEqual(still_unsupported.task_phase, "STOPPING")
        self.assertEqual(still_unsupported.task_rev, "6")
        status, body = self.command_via_proxy(
            kind="REQUEST_STOP",
            expected_rev="6",
            reason="web client: retry request stop after UNSUPPORTED",
            idempotency_key="ui-control-retry:task-1:REQUEST_STOP:6:run-1:1:cmd-4",
        )
        self.assertEqual(status, 202)
        self.assertEqual(body["commandId"], "cmd-5")
        self.assertEqual(body["kind"], "REQUEST_STOP")
        self.assertEqual(body["phase"], "STOPPING")
        self.assertEqual(body["taskRev"], "7")
        self.assertNotEqual(body["phase"], "CANCELLED")
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "7")
        self.assertEqual(task["latestControlCommand"]["commandId"], "cmd-5")
        self.assertEqual(task["latestControlCommand"]["kind"], "REQUEST_STOP")
        self.assertEqual(task["latestControlCommand"]["status"], "PENDING")

    def test_api_proxy_dev_p4_replan_keeps_waiting_decision_and_allows_p3(self):
        status, body = self.create_task_via_proxy()
        self.assertEqual(status, 201)
        created = json.loads(body)
        claimed = self.claim_and_apply(created["commandId"])

        # Replan is only valid from HOLDING/WAITING_DECISION, not RUNNING.
        status, body = self.command_via_proxy(
            kind="REQUEST_REPLAN",
            expected_rev="3",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "INVALID_TASK_STATE")

        status, body = self.hold_via_proxy()
        self.assertEqual(status, 200)
        self.assertEqual(body["phase"], "HOLDING")
        status, approval = self.open_correction_via_proxy(claimed.run_id)
        self.assertEqual(status, 201)
        self.assertEqual(approval["taskRev"], "5")

        status, body = self.command_via_proxy(
            kind="REQUEST_REPLAN",
            expected_rev="5",
            reason="web client: replan",
        )
        self.assertEqual(status, 202)
        self.assertEqual(body["commandId"], "cmd-2")
        self.assertEqual(body["kind"], "REQUEST_REPLAN")
        self.assertEqual(body["status"], "PENDING")
        self.assertEqual(body["phase"], "WAITING_DECISION")
        self.assertEqual(body["taskRev"], "6")

        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["rev"], "6")
        self.assertEqual(task["approvals"][0]["state"], "SUPERSEDED")
        control = task["latestControlCommand"]
        self.assertEqual(control["commandId"], "cmd-2")
        self.assertEqual(control["kind"], "REQUEST_REPLAN")
        self.assertEqual(control["status"], "PENDING")
        self.assertEqual(control["expectedPhase"], "WAITING_DECISION")

        self.service.claim_command(
            "cmd-2",
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        applied = self.service.submit_receipt(
            "cmd-2",
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
            reason="replan command processed",
        )
        self.assertEqual(applied.task_phase, "WAITING_DECISION")
        self.assertEqual(applied.task_rev, "6")
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["rev"], "6")
        self.assertEqual(task["latestControlCommand"]["status"], "APPLIED")
        self.assertEqual(
            task["latestControlCommand"]["nativeReceipt"]["reason"],
            "replan command processed",
        )

        revised_goal = p2_request()["goal"]
        revised_goal["instructionRef"] = "user-message:after-p4-replan"
        status, body = self.json_request(
            "POST",
            "/api/v1/tasks/task-1/goals",
            body={
                "expectedTaskRev": "6",
                "parentGoalVersion": "1",
                "goal": revised_goal,
                "reason": "Replan requested",
            },
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-goal:after-p4-replan",
                "X-Actor": "actor:U7",
            },
        )
        self.assertEqual(status, 202)
        self.assertEqual(body["goalVersion"], "2")
        self.assertEqual(body["taskRev"], "7")
        self.assertEqual(body["phase"], "QUEUED")

    def test_api_proxy_p4_control_errors_and_phase_rules(self):
        status, body = self.create_task_via_proxy()
        self.assertEqual(status, 201)
        created = json.loads(body)

        status, body = self.command_via_proxy(
            kind="REQUEST_STOP",
            expected_rev="1",
            idempotency_key="ui-control:queued",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "NO_ACTIVE_RUN")

        self.service.claim_command(
            created["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        status, body = self.command_via_proxy(
            kind="REQUEST_STOP",
            expected_rev="1",
            idempotency_key="ui-control:stale-rev",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "REV_CONFLICT")

        status, body = self.command_via_proxy(
            kind="REQUEST_STOP",
            expected_rev="2",
            run_id="run-9",
            idempotency_key="ui-control:wrong-run",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "RUN_CONFLICT")

        status, body = self.command_via_proxy(
            kind="REQUEST_STOP",
            expected_rev="2",
            epoch="9",
            idempotency_key="ui-control:stale-epoch",
        )
        self.assertEqual(status, 412)
        self.assertEqual(body["code"], "EPOCH_STALE")

        status, body = self.command_via_proxy(
            kind="HOLD_WORKFLOW",
            expected_rev="2",
            idempotency_key="ui-control:bad-kind",
        )
        self.assertEqual(status, 422)
        self.assertEqual(body["code"], "UNSUPPORTED")

        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "PREPARING")
        self.assertEqual(task["rev"], "2")
        self.assertIsNone(task["latestControlCommand"])
