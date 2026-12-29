"""Trusted context for TrustedIdentityIntegrationTests."""

import json

from services.coordinator.tests.helpers import p2_request

from .fixtures import context_manifest_v1, http_request


class TrustedContextCases:
    def test_trusted_q6_context_manifests_read_only_with_project_claims(self):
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
                "Idempotency-Key": "ui-task:trusted-q6",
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
        first = service.store_context_manifest(
            "run-1",
            manifest=context_manifest_v1(token_value=128),
            command_id="cmd-1",
            idempotency_key="e3:trusted-1",
        )
        second = service.store_context_manifest(
            "run-1",
            manifest=context_manifest_v1(
                p0_digest="sha256:p0-two",
                token_value=256,
                included=[{"kind": "GOAL", "ref": "goal:1"}],
                omitted=[],
                summary_sources=[],
            ),
            command_id="cmd-1",
            idempotency_key="e3:trusted-2",
        )

        # Q6 is readable through the trusted proxy with its query parameters;
        # spoofed actor/node headers do not change the trusted identity.
        status, headers, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-1/context-manifests?limit=100&runId=run-1",
            headers={
                **trusted,
                "X-Actor": "actor:EVIL",
                "X-Node-Id": "N3",
                "X-Node-Token": "spoofed-token",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-store")
        page = json.loads(payload)
        self.assertEqual(
            [item["manifestId"] for item in page["items"]],
            [first["manifestId"], second["manifestId"]],
        )
        self.assertFalse(page["hasMore"])
        item = page["items"][0]
        self.assertEqual(item["taskId"], "task-1")
        self.assertEqual(item["runId"], "run-1")
        self.assertEqual(item["commandId"], "cmd-1")
        self.assertEqual(item["goalVersion"], "1")
        self.assertEqual(item["p0Digest"], "sha256:p0-one")
        self.assertEqual(item["manifestDigest"], first["manifestDigest"])
        self.assertEqual(item["createdAt"], first["createdAt"])
        self.assertEqual(
            item["manifest"]["tokenEstimate"],
            {"method": "heuristic", "value": 128},
        )
        self.assertEqual(
            item["manifest"]["includedEvidence"][0],
            {"kind": "GOAL", "ref": "goal:0"},
        )

        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-1/context-manifests?limit=1",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(status, 200)
        first_page = json.loads(payload)
        self.assertEqual(len(first_page["items"]), 1)
        self.assertTrue(first_page["hasMore"])
        self.assertTrue(first_page["nextCursor"])
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-1/context-manifests"
            f"?limit=1&afterCursor={first_page['nextCursor']}",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(status, 200)
        second_page = json.loads(payload)
        self.assertEqual(
            [item["manifestId"] for item in second_page["items"]],
            [second["manifestId"]],
        )
        self.assertFalse(second_page["hasMore"])

        # Task read authorization applies: wrong project claim, another
        # subject, and missing trusted identity are denied.
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-1/context-manifests",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P10",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-1/context-manifests",
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-1/context-manifests",
            headers={"X-Authenticated-Projects": "P9"},
        )
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(payload)["code"], "UNAUTHENTICATED")

        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-404/context-manifests",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(payload)["code"], "NOT_FOUND")

        # Q6 is GET-only and read-only: E3 uploads and extra/unsafe segments
        # remain blocked by the trusted proxy.
        blocked = [
            ("POST", "/api/v1/tasks/task-1/context-manifests"),
            ("PUT", "/api/v1/tasks/task-1/context-manifests"),
            ("GET", "/api/v1/tasks/task-1/context-manifests/extra"),
            ("GET", "/api/v1/tasks/task-1/context-manifests%2Fextra"),
            ("GET", "/api/v1/runs/run-1/context-manifests"),
            ("POST", "/api/v1/runs/run-1/context-manifests"),
        ]
        for method, path in blocked:
            with self.subTest(method=method, path=path):
                status, _, payload = http_request(
                    base_url,
                    method,
                    path,
                    headers=trusted,
                    body={} if method in {"POST", "PUT"} else None,
                )
                self.assertEqual(status, 403)
                self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")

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
        self.assertEqual(json.loads(payload)["creator"], subject)

    def test_trusted_p4_steer_run_with_project_claims(self):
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
                "Idempotency-Key": "ui-task:trusted-steer",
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
        steer_body = {
            "expectedTaskRev": "3",
            "runId": "run-1",
            "epoch": "1",
            "kind": "STEER_RUN",
            "instruction": "  trusted steer  ",
            "reason": "web client: steer active turn",
        }
        status, response_headers, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/commands",
            body=steer_body,
            headers={
                **trusted,
                "Idempotency-Key": "ui-steer:trusted-1",
                "X-Actor": "actor:EVIL",
                "X-Node-Id": "N3",
                "X-Node-Token": "spoofed-token",
            },
        )
        self.assertEqual(status, 202)
        self.assertEqual(response_headers["cache-control"], "no-store")
        queued = json.loads(payload)
        self.assertEqual(
            queued,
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
        self.assertEqual(task["phase"], "RUNNING")
        self.assertEqual(task["rev"], "3")
        self.assertEqual(task["creator"], subject)
        control = task["latestControlCommand"]
        self.assertEqual(control["commandId"], "cmd-2")
        self.assertEqual(control["kind"], "STEER_RUN")
        self.assertEqual(control["status"], "PENDING")
        self.assertEqual(control["instruction"], "trusted steer")
        self.assertEqual(control["createdAt"], "2026-12-22T09:00:00Z")
        self.assertEqual(task["approvals"], [])

        # Q6-style allowlist: GET commands stays blocked; authorization uses
        # trusted claims (wrong project / other subject / missing subject).
        for headers in (
            {"X-Authenticated-Subject": subject, "X-Authenticated-Projects": "P9"},
        ):
            status, _, payload = http_request(
                base_url,
                "GET",
                "/api/v1/commands/cmd-2",
                headers=headers,
            )
            self.assertEqual(status, 403)
            self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/commands",
            body={**steer_body, "instruction": "wrong project"},
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P10",
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-steer:wrong-project",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/commands",
            body={**steer_body, "instruction": "other subject"},
            headers={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "P9",
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-steer:other-subject",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/commands",
            body={**steer_body, "instruction": "no subject"},
            headers={
                "X-Authenticated-Projects": "P9",
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-steer:no-subject",
            },
        )
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(payload)["code"], "UNAUTHENTICATED")

        service.claim_command(
            "cmd-2",
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        applied = service.submit_receipt(
            "cmd-2",
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
            native_ref="turn-9",
            reason="steer delivered to active turn",
        )
        self.assertEqual(applied.task_phase, "RUNNING")
        self.assertEqual(applied.task_rev, "3")
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-1",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        task = json.loads(payload)
        self.assertEqual(task["phase"], "RUNNING")
        self.assertEqual(task["rev"], "3")
        self.assertEqual(task["latestControlCommand"]["status"], "APPLIED")
        self.assertEqual(task["latestControlCommand"]["instruction"], "trusted steer")
        self.assertEqual(
            task["latestControlCommand"]["nativeReceipt"]["reason"],
            "steer delivered to active turn",
        )

        # A second steer remains PENDING while CANCEL_RUN is queued; the late
        # steer receipt is record-only and cannot alter STOPPING/CANCELLED.
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/commands",
            body={
                "expectedTaskRev": "3",
                "runId": "run-1",
                "epoch": "1",
                "kind": "STEER_RUN",
                "instruction": "second trusted steer",
                "reason": "web client: steer active turn",
            },
            headers={**trusted, "Idempotency-Key": "ui-steer:trusted-2"},
        )
        self.assertEqual(status, 202)
        self.assertEqual(json.loads(payload)["commandId"], "cmd-3")
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/commands",
            body={
                "expectedTaskRev": "3",
                "runId": "run-1",
                "epoch": "1",
                "kind": "CANCEL_RUN",
                "reason": "web client: cancel run",
            },
            headers={
                **trusted,
                "Idempotency-Key": "ui-control:task-1:CANCEL_RUN:3:run-1:1",
                "X-Actor": "actor:EVIL",
            },
        )
        self.assertEqual(status, 202)
        cancelled_queued = json.loads(payload)
        self.assertEqual(cancelled_queued["commandId"], "cmd-4")
        self.assertEqual(cancelled_queued["phase"], "STOPPING")
        self.assertEqual(cancelled_queued["taskRev"], "4")
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-1",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        task = json.loads(payload)
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "4")
        self.assertEqual(task["latestControlCommand"]["kind"], "CANCEL_RUN")
        self.assertEqual(task["latestControlCommand"]["status"], "PENDING")
        self.assertIsNone(task["latestControlCommand"]["instruction"])

        late = service.submit_receipt(
            "cmd-3",
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="REJECTED",
            reason="stale steer after stop requested (F10)",
        )
        self.assertEqual(late.task_phase, "STOPPING")
        self.assertEqual(late.task_rev, "4")
        steer_command = service.get_command("cmd-3")
        self.assertEqual(steer_command["instruction"], "second trusted steer")
        self.assertEqual(steer_command["status"], "REJECTED")
        self.assertEqual(
            steer_command["nativeReceipt"]["reason"],
            "stale steer after stop requested (F10)",
        )
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-1",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        task = json.loads(payload)
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "4")
        self.assertEqual(task["latestControlCommand"]["kind"], "CANCEL_RUN")

        service.claim_command(
            "cmd-4",
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        cancelled = service.submit_receipt(
            "cmd-4",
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
        task = json.loads(payload)
        self.assertEqual(task["phase"], "CANCELLED")
        self.assertEqual(task["rev"], "5")
        self.assertEqual(task["latestControlCommand"]["kind"], "CANCEL_RUN")
        self.assertEqual(task["latestControlCommand"]["status"], "APPLIED")
        self.assertEqual(service.get_command("cmd-3")["status"], "REJECTED")

        # Trusted-mode local/coordinator validation for instruction and phase.
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/commands",
            body={
                "expectedTaskRev": "5",
                "runId": "run-1",
                "epoch": "1",
                "kind": "STEER_RUN",
                "instruction": "late steer",
                "reason": "web client: steer active turn",
            },
            headers={**trusted, "Idempotency-Key": "ui-steer:late"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(payload)["code"], "INVALID_TASK_STATE")
