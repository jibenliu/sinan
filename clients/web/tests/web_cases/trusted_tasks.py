"""Trusted tasks for TrustedIdentityIntegrationTests."""

import json

from services.coordinator.tests.helpers import p2_request

from .fixtures import http_request


class TrustedTaskCases:
    def test_trusted_identity_is_forwarded_to_coordinator_end_to_end(self):
        service, base_url = self._start_stack()
        status, headers, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks",
            body=p2_request(),
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-task:ui-task-1",
                "X-Authenticated-Subject": "actor:U7",
                "X-Actor": "actor:EVIL",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(headers["cache-control"], "no-store")
        created = json.loads(payload)
        self.assertEqual(created["taskId"], "task-1")
        self.assertEqual(service.get_task("task-1")["creator"], "actor:U7")

        # Missing trusted identity is blocked before reaching the coordinator.
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks",
            body=p2_request(),
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-task:no-identity",
                "X-Actor": "actor:U7",
            },
        )
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(payload)["code"], "UNAUTHENTICATED")

        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=10",
            headers={"X-Authenticated-Subject": "actor:U7"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["taskId"] for item in json.loads(payload)["items"]],
            ["task-1"],
        )

        # The same proxy and coordinator serve a different trusted subject.
        second_request = p2_request()
        second_request["clientTaskId"] = "ui-task-2"
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks",
            body=second_request,
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-task:ui-task-2",
                "X-Authenticated-Subject": "actor:U8",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(payload)["taskId"], "task-2")
        self.assertEqual(service.get_task("task-2")["creator"], "actor:U8")

        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?projectId=P9&creator=actor%3AU8&limit=10",
            headers={"X-Authenticated-Subject": "actor:U8"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["taskId"] for item in json.loads(payload)["items"]],
            ["task-2"],
        )

        status, _, payload = http_request(
            base_url,
            "GET",
            "/identity",
            headers={"X-Authenticated-Subject": "actor:U8"},
        )
        self.assertEqual(status, 200)
        identity = json.loads(payload)
        self.assertEqual(identity["actor"], "actor:U8")
        self.assertTrue(identity["authenticated"])

    def test_trusted_project_claims_authorize_without_device_binding(self):
        service, base_url = self._start_stack(enforce_device_scope=True)
        subject = "actor:U7"
        trusted_headers = {
            "X-Authenticated-Subject": subject,
            "X-Authenticated-Projects": "P9",
            "Content-Type": "application/json",
        }
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks",
            body=p2_request(),
            headers={
                **trusted_headers,
                "Idempotency-Key": "ui-task:claims-1",
                "X-Actor": "actor:EVIL",
            },
        )
        self.assertEqual(status, 201)
        created = json.loads(payload)
        self.assertEqual(created["taskId"], "task-1")
        row = service.store.query_one(
            "SELECT creator, project_id FROM tasks WHERE task_id = ?",
            ("task-1",),
        )
        self.assertEqual(row["creator"], subject)
        self.assertEqual(row["project_id"], "P9")

        # A listed project can list/read tasks and events without a device.
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=10",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["taskId"] for item in json.loads(payload)["items"]],
            ["task-1"],
        )
        for path in (
            "/api/v1/tasks/task-1",
            "/api/v1/tasks/task-1/events?limit=10",
        ):
            with self.subTest(path=path):
                status, _, _ = http_request(
                    base_url,
                    "GET",
                    path,
                    headers={
                        "X-Authenticated-Subject": subject,
                        "X-Authenticated-Projects": "P9",
                    },
                )
                self.assertEqual(status, 200)

        # An unlisted project is denied even though the subject is authenticated.
        status, _, _ = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?projectId=P10&creator=actor%3AU7&limit=10",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(status, 403)
        unlisted = p2_request()
        unlisted["projectId"] = "P10"
        unlisted["clientTaskId"] = "ui-task-p10"
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks",
            body=unlisted,
            headers={
                **trusted_headers,
                "Idempotency-Key": "ui-task:claims-p10",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")

        # Missing or empty claims fall back to device binding; no device exists.
        for extra_headers in ({}, {"X-Authenticated-Projects": "   "}):
            with self.subTest(extra_headers=extra_headers):
                status, _, _ = http_request(
                    base_url,
                    "GET",
                    "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=10",
                    headers={
                        "X-Authenticated-Subject": subject,
                        **extra_headers,
                    },
                )
                self.assertEqual(status, 403)

        # Multiple claims work and are surfaced on /identity.
        status, _, payload = http_request(
            base_url,
            "GET",
            "/identity",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9,P10",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["projects"], ["P9", "P10"])
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?projectId=P10&creator=actor%3AU7&limit=10",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9,P10",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["items"], [])

    def test_trusted_p3_goal_revision_with_project_claims(self):
        service, base_url = self._start_stack(enforce_device_scope=True)
        subject = "actor:U7"
        trusted = {
            "X-Authenticated-Subject": subject,
            "X-Authenticated-Projects": "P9",
            "Content-Type": "application/json",
        }
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks",
            body=p2_request(),
            headers={
                **trusted,
                "Idempotency-Key": "ui-task:trusted-p3",
                "X-Actor": "actor:EVIL",
            },
        )
        self.assertEqual(status, 201)
        created = json.loads(payload)
        claimed = service.claim_command(
            created["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        service.submit_receipt(
            created["commandId"],
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/hold",
            body={"expectedTaskRev": "3", "reason": "manual policy hold"},
            headers={**trusted, "Idempotency-Key": "ui-hold:trusted-p3"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["phase"], "HOLDING")

        revised_goal = p2_request()["goal"]
        revised_goal["instructionRef"] = "user-message:trusted-p3"
        status, headers, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/goals",
            body={
                "expectedTaskRev": "4",
                "parentGoalVersion": "1",
                "goal": revised_goal,
                "reason": "Trusted revision",
            },
            headers={
                **trusted,
                "Idempotency-Key": "ui-goal:trusted-p3",
                "X-Actor": "actor:EVIL",
            },
        )
        self.assertEqual(status, 202)
        self.assertEqual(headers["cache-control"], "no-store")
        revision = json.loads(payload)
        self.assertEqual(revision["taskId"], "task-1")
        self.assertEqual(revision["goalVersion"], "2")
        self.assertEqual(revision["previousGoalVersion"], "1")
        self.assertEqual(revision["taskRev"], "5")
        self.assertEqual(revision["phase"], "QUEUED")
        self.assertTrue(revision["commandId"])

        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-1",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(status, 200)
        task = json.loads(payload)
        self.assertEqual(task["phase"], "QUEUED")
        self.assertEqual(task["goalVersion"], "2")
        self.assertEqual(task["rev"], "5")
        self.assertIsNone(task["currentRunId"])
        self.assertEqual(
            task["goal"]["instructionRef"],
            "user-message:trusted-p3",
        )
        row = service.store.query_one(
            "SELECT creator FROM tasks WHERE task_id = ?",
            ("task-1",),
        )
        self.assertEqual(row["creator"], subject)

        # A subject whose project claim is not P9 cannot use P3 against P9.
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/goals",
            body={
                "expectedTaskRev": "5",
                "parentGoalVersion": "2",
                "goal": revised_goal,
                "reason": "Unauthorized project",
            },
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P10",
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-goal:trusted-p10",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")

    def test_trusted_p4_control_with_project_claims_and_spoofed_headers(self):
        service, base_url = self._start_stack(enforce_device_scope=True)
        subject = "actor:U7"
        trusted = {
            "X-Authenticated-Subject": subject,
            "X-Authenticated-Projects": "P9",
            "Content-Type": "application/json",
        }
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks",
            body=p2_request(),
            headers={
                **trusted,
                "Idempotency-Key": "ui-task:trusted-p4",
                "X-Actor": "actor:EVIL",
            },
        )
        self.assertEqual(status, 201)
        created = json.loads(payload)
        claimed = service.claim_command(
            created["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        self.assertEqual(claimed.run_id, "run-1")
        self.assertEqual(claimed.epoch, 1)

        status, headers, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/commands",
            body={
                "expectedTaskRev": "2",
                "runId": "run-1",
                "epoch": "1",
                "kind": "REQUEST_STOP",
                "reason": "web client: request stop",
            },
            headers={
                **trusted,
                "Idempotency-Key": "ui-control:task-1:REQUEST_STOP:2:run-1:1",
                "X-Actor": "actor:EVIL",
            },
        )
        self.assertEqual(status, 202)
        self.assertEqual(headers["cache-control"], "no-store")
        accepted = json.loads(payload)
        self.assertEqual(accepted["taskId"], "task-1")
        self.assertEqual(accepted["commandId"], "cmd-2")
        self.assertEqual(accepted["kind"], "REQUEST_STOP")
        self.assertEqual(accepted["status"], "PENDING")
        self.assertEqual(accepted["phase"], "STOPPING")
        self.assertEqual(accepted["taskRev"], "3")

        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-1",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(status, 200)
        task = json.loads(payload)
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
        self.assertIsNone(control["nativeReceipt"])
        row = service.store.query_one(
            "SELECT creator, phase FROM tasks WHERE task_id = ?",
            ("task-1",),
        )
        self.assertEqual(row["creator"], subject)
        self.assertEqual(row["phase"], "STOPPING")

        # Wrong project claim and another subject are both denied, even though
        # the request carries spoofed X-Actor headers.
        denied_body = {
            "expectedTaskRev": "3",
            "runId": "run-1",
            "epoch": "1",
            "kind": "CANCEL_RUN",
            "reason": "unauthorized",
        }
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/commands",
            body=denied_body,
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P10",
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-control:wrong-project",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/commands",
            body=denied_body,
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "P9",
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-control:other-subject",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")

        # GET command/node/run routes stay blocked in trusted mode.
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/commands/cmd-2",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")

        # Interrupted original turn receipt keeps STOPPING; control APPLIED
        # confirms CANCELLED.
        interrupted = service.submit_receipt(
            created["commandId"],
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
        )
        self.assertEqual(interrupted.task_phase, "STOPPING")
        self.assertEqual(interrupted.task_rev, "3")
        service.claim_command(
            "cmd-2",
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        cancelled = service.submit_receipt(
            "cmd-2",
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
            reason="native turn cancellation applied; lease released",
        )
        self.assertEqual(cancelled.task_phase, "CANCELLED")
        self.assertEqual(cancelled.task_rev, "4")

        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-1",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(status, 200)
        task = json.loads(payload)
        self.assertEqual(task["phase"], "CANCELLED")
        self.assertEqual(task["rev"], "4")
        self.assertEqual(task["latestControlCommand"]["commandId"], "cmd-2")
        self.assertEqual(task["latestControlCommand"]["status"], "APPLIED")
        self.assertEqual(
            task["latestControlCommand"]["nativeReceipt"]["reason"],
            "native turn cancellation applied; lease released",
        )

    def test_trusted_p4_retry_after_unsupported_with_project_claims(self):
        service, base_url = self._start_stack(enforce_device_scope=True)
        subject = "actor:U7"
        trusted = {
            "X-Authenticated-Subject": subject,
            "X-Authenticated-Projects": "P9",
            "Content-Type": "application/json",
        }
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks",
            body=p2_request(),
            headers={
                **trusted,
                "Idempotency-Key": "ui-task:trusted-retry",
                "X-Actor": "actor:EVIL",
            },
        )
        self.assertEqual(status, 201)
        created = json.loads(payload)
        claimed = service.claim_command(
            created["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        self.assertEqual(claimed.run_id, "run-1")
        self.assertEqual(claimed.epoch, 1)

        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/commands",
            body={
                "expectedTaskRev": "2",
                "runId": "run-1",
                "epoch": "1",
                "kind": "CANCEL_RUN",
                "reason": "web client: cancel run",
            },
            headers={
                **trusted,
                "Idempotency-Key": "ui-control:task-1:CANCEL_RUN:2:run-1:1",
                "X-Actor": "actor:EVIL",
            },
        )
        self.assertEqual(status, 202)
        accepted = json.loads(payload)
        self.assertEqual(accepted["commandId"], "cmd-2")
        self.assertEqual(accepted["phase"], "STOPPING")
        self.assertEqual(accepted["taskRev"], "3")

        service.claim_command(
            "cmd-2",
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        unsupported = service.submit_receipt(
            "cmd-2",
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="UNSUPPORTED",
            reason="native turn cancellation is not supported",
        )
        self.assertEqual(unsupported.task_phase, "STOPPING")
        self.assertEqual(unsupported.task_rev, "3")
        self.assertEqual(unsupported.command_status, "UNSUPPORTED")

        retry_body = {
            "expectedTaskRev": "3",
            "runId": "run-1",
            "epoch": "1",
            "kind": "CANCEL_RUN",
            "reason": "web client: retry cancel run after UNSUPPORTED",
        }
        retry_key = "ui-control-retry:task-1:CANCEL_RUN:3:run-1:1:cmd-2"
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/commands",
            body=retry_body,
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P10",
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-control-retry:wrong-project",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/commands",
            body=retry_body,
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "P9",
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-control-retry:other-subject",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")

        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/commands",
            body=retry_body,
            headers={
                **trusted,
                "Idempotency-Key": retry_key,
                "X-Actor": "actor:EVIL",
            },
        )
        self.assertEqual(status, 202)
        retried = json.loads(payload)
        self.assertEqual(retried["commandId"], "cmd-3")
        self.assertEqual(retried["kind"], "CANCEL_RUN")
        self.assertEqual(retried["status"], "PENDING")
        self.assertEqual(retried["phase"], "STOPPING")
        self.assertEqual(retried["taskRev"], "4")
        self.assertEqual(retried["commandUrl"], "/v1/commands/cmd-3")

        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-1",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(status, 200)
        task = json.loads(payload)
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "4")
        control = task["latestControlCommand"]
        self.assertEqual(control["commandId"], "cmd-3")
        self.assertEqual(control["kind"], "CANCEL_RUN")
        self.assertEqual(control["status"], "PENDING")
        self.assertEqual(control["expectedPhase"], "STOPPING")
        route_status, _, route_payload = http_request(
            base_url,
            "GET",
            "/api/v1/commands/cmd-3",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(route_status, 403)
        self.assertEqual(json.loads(route_payload)["code"], "FORBIDDEN")

        service.claim_command(
            "cmd-3",
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        cancelled = service.submit_receipt(
            "cmd-3",
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
            reason="native turn cancellation applied; lease released",
        )
        self.assertEqual(cancelled.task_phase, "CANCELLED")
        self.assertEqual(cancelled.task_rev, "5")
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-1",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(status, 200)
        task = json.loads(payload)
        self.assertEqual(task["phase"], "CANCELLED")
        self.assertEqual(task["rev"], "5")
        self.assertEqual(task["latestControlCommand"]["commandId"], "cmd-3")
        self.assertEqual(task["latestControlCommand"]["status"], "APPLIED")

        # Replaying the same retry key/payload under trusted claims still
        # returns the original 202 retry response.
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/commands",
            body=retry_body,
            headers={
                **trusted,
                "Idempotency-Key": retry_key,
                "X-Actor": "actor:EVIL",
            },
        )
        self.assertEqual(status, 202)
        self.assertEqual(json.loads(payload), retried)
