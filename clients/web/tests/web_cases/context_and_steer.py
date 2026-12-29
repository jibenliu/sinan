"""Context and steer for WebClientTests."""

import json

from services.coordinator.tests.helpers import correction_bound_facts

from .fixtures import context_manifest_v1


class ContextAndSteerCases:
    def test_api_proxy_dev_q6_context_manifests_read_only(self):
        status, body = self.create_task_via_proxy()
        self.assertEqual(status, 201)
        created = json.loads(body)
        claimed = self.service.claim_command(
            created["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        self.assertEqual(claimed.run_id, "run-1")
        first = self.service.store_context_manifest(
            "run-1",
            manifest=context_manifest_v1(token_value=128),
            command_id="cmd-1",
            idempotency_key="e3:manifest-1",
        )
        second = self.service.store_context_manifest(
            "run-1",
            manifest=context_manifest_v1(
                p0_digest="sha256:p0-two",
                token_value=256,
                included=[{"kind": "GOAL", "ref": "goal:1"}],
                omitted=[],
                summary_sources=[],
                renderer=("context-renderer", "2.0.0"),
            ),
            command_id=None,
            idempotency_key="e3:manifest-2",
        )

        status, page = self.json_request(
            "GET",
            "/api/v1/tasks/task-1/context-manifests?limit=100",
        )
        self.assertEqual(status, 200)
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
            item["manifest"]["renderer"],
            {"name": "context-renderer", "version": "1.0.0"},
        )
        self.assertIsNone(page["items"][1]["commandId"])
        self.assertEqual(
            page["items"][1]["manifest"]["tokenEstimate"]["value"],
            256,
        )

        status, first_page = self.json_request(
            "GET",
            "/api/v1/tasks/task-1/context-manifests?limit=1",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(first_page["items"]), 1)
        self.assertTrue(first_page["hasMore"])
        self.assertTrue(first_page["nextCursor"])
        status, second_page = self.json_request(
            "GET",
            "/api/v1/tasks/task-1/context-manifests"
            f"?limit=1&afterCursor={first_page['nextCursor']}",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["manifestId"] for item in second_page["items"]],
            [second["manifestId"]],
        )
        self.assertFalse(second_page["hasMore"])

        status, filtered = self.json_request(
            "GET",
            "/api/v1/tasks/task-1/context-manifests?runId=run-1&limit=100",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(filtered["items"]), 2)
        status, empty = self.json_request(
            "GET",
            "/api/v1/tasks/task-1/context-manifests?runId=run-9&limit=100",
        )
        self.assertEqual(status, 200)
        self.assertEqual(empty["items"], [])

        status, body = self.json_request(
            "GET",
            "/api/v1/tasks/task-1/context-manifests?limit=0",
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "INVALID_REQUEST")
        status, body = self.json_request(
            "GET",
            "/api/v1/tasks/task-404/context-manifests",
        )
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "NOT_FOUND")

    def test_api_proxy_dev_a1_approval_preview_round_trip(self):
        status, body = self.create_task_via_proxy()
        self.assertEqual(status, 201)
        created = json.loads(body)
        claimed = self.service.claim_command(
            created["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        self.service.submit_receipt(
            created["commandId"],
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        status, body = self.hold_via_proxy()
        self.assertEqual(status, 200)
        self.assertEqual(body["phase"], "HOLDING")

        preview = {
            "schemaVersion": "1",
            "workspaceRev": "W0",
            "baselineDigest": "sha256:baseline",
            "generatedAt": "2026-12-22T09:05:00Z",
            "files": [
                {
                    "path": "web/index.html",
                    "status": "MODIFIED",
                    "additions": 3,
                    "deletions": 1,
                    "binary": False,
                    "protected": False,
                    "outsideAllow": False,
                    "truncated": False,
                    "diff": "@@ -1 +1 @@\n-old\n+<script>alert(1)</script>\n",
                },
                {
                    "path": "docs/new.md",
                    "status": "ADDED",
                    "additions": 5,
                    "deletions": 0,
                    "binary": False,
                    "protected": True,
                    "outsideAllow": True,
                },
            ],
            "fileCount": 2,
            "truncated": False,
            "redactions": 2,
        }
        expires_at = "2026-12-22T09:15:00Z"
        bound_facts = correction_bound_facts("run-1", expires_at=expires_at)
        bound_facts["preview"] = preview
        status, body = self.json_request(
            "POST",
            "/api/v1/runs/run-1/approvals",
            body={
                "kind": "CORRECTION",
                "decisionRef": "D1",
                "expectedTaskRev": "4",
                "boundFacts": bound_facts,
                "choices": ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
                "expiresAt": expires_at,
            },
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-approval-open:run-1:4:preview",
            },
        )
        self.assertEqual(status, 201)
        opened = body
        self.assertEqual(opened["kind"], "CORRECTION")
        approval_id = opened["approvalId"]

        status, approval = self.json_request(
            "GET",
            f"/api/v1/approvals/{approval_id}",
        )
        self.assertEqual(status, 200)
        self.assertEqual(approval["boundFacts"]["preview"], preview)
        self.assertEqual(approval["boundFacts"]["workspaceRev"], "W0")
        self.assertIn("boundDigest", approval)
        self.assertTrue(approval["boundDigest"].startswith("sha256:"))

        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(status, 200)
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["approvals"][0]["boundFacts"]["preview"], preview)

    def test_api_proxy_dev_p4_steer_run_flow(self):
        status, body = self.create_task_via_proxy()
        self.assertEqual(status, 201)
        created = json.loads(body)
        claimed = self.service.claim_command(
            created["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        self.assertEqual(claimed.run_id, "run-1")
        self.assertEqual(claimed.epoch, 1)

        # PREPARING is an active-turn phase: queueing STEER_RUN leaves phase,
        # rev, run and lease untouched.
        status, body = self.command_via_proxy(
            kind="STEER_RUN",
            expected_rev="2",
            instruction="  focus on the failing test  ",
            reason="web client: steer active turn",
            idempotency_key="ui-steer:task-1:2:run-1:1:focus",
        )
        self.assertEqual(status, 202)
        queued = body
        self.assertEqual(
            queued,
            {
                "taskId": "task-1",
                "commandId": "cmd-2",
                "kind": "STEER_RUN",
                "status": "PENDING",
                "phase": "PREPARING",
                "taskRev": "2",
                "commandUrl": "/v1/commands/cmd-2",
            },
        )
        task = self.json_request("GET", "/api/v1/tasks/task-1")[1]
        self.assertEqual(task["phase"], "PREPARING")
        self.assertEqual(task["rev"], "2")
        self.assertEqual(task["currentRunId"], "run-1")
        control = task["latestControlCommand"]
        self.assertEqual(control["commandId"], "cmd-2")
        self.assertEqual(control["kind"], "STEER_RUN")
        self.assertEqual(control["status"], "PENDING")
        self.assertEqual(control["instruction"], "focus on the failing test")
        self.assertEqual(control["createdAt"], "2026-12-22T09:00:00Z")
        self.assertIsNone(control["nativeReceipt"])
        self.assertEqual(task["approvals"], [])
        run_before = self.store.query_one(
            "SELECT state FROM runs WHERE run_id = ?",
            ("run-1",),
        )
        self.assertEqual(run_before["state"], "STARTING")
        lease_before = self.store.query_one(
            "SELECT holder, epoch FROM leases WHERE task_id = ?",
            ("task-1",),
        )
        self.assertEqual(lease_before["holder"], "N3")
        self.assertEqual(lease_before["epoch"], 1)

        # Same key/payload replays; changed instruction is KEY_REUSED; a new
        # key while the steer is in flight is STEER_IN_PROGRESS.
        status, body = self.command_via_proxy(
            kind="STEER_RUN",
            expected_rev="2",
            instruction="  focus on the failing test  ",
            reason="web client: steer active turn",
            idempotency_key="ui-steer:task-1:2:run-1:1:focus",
        )
        self.assertEqual(status, 202)
        self.assertEqual(body, queued)
        status, body = self.command_via_proxy(
            kind="STEER_RUN",
            expected_rev="2",
            instruction="different instruction",
            reason="web client: steer active turn",
            idempotency_key="ui-steer:task-1:2:run-1:1:focus",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "KEY_REUSED")
        status, body = self.command_via_proxy(
            kind="STEER_RUN",
            expected_rev="2",
            instruction="second steer",
            reason="web client: steer active turn",
            idempotency_key="ui-steer:task-1:2:run-1:1:second",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "STEER_IN_PROGRESS")
        self.assertIn("cmd-2", body["message"])

        status, command = self.json_request("GET", "/api/v1/commands/cmd-2")
        self.assertEqual(status, 200)
        self.assertEqual(command["kind"], "STEER_RUN")
        self.assertEqual(command["status"], "PENDING")
        self.assertEqual(command["instruction"], "focus on the failing test")
        self.assertEqual(command["createdAt"], "2026-12-22T09:00:00Z")

        # APPLIED receipt: record-only, no phase/rev/run/lease change.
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
            native_ref="turn-9",
            reason="steer delivered to active turn",
        )
        self.assertEqual(applied.task_phase, "PREPARING")
        self.assertEqual(applied.task_rev, "2")
        self.assertEqual(applied.command_status, "APPLIED")
        task = self.json_request("GET", "/api/v1/tasks/task-1")[1]
        self.assertEqual(task["phase"], "PREPARING")
        self.assertEqual(task["rev"], "2")
        control = task["latestControlCommand"]
        self.assertEqual(control["kind"], "STEER_RUN")
        self.assertEqual(control["status"], "APPLIED")
        self.assertEqual(control["instruction"], "focus on the failing test")
        self.assertEqual(control["nativeReceipt"]["status"], "APPLIED")
        self.assertEqual(
            control["nativeReceipt"]["reason"],
            "steer delivered to active turn",
        )
        self.assertEqual(control["nativeReceipt"]["nativeRef"], "turn-9")
        run_after = self.store.query_one(
            "SELECT state FROM runs WHERE run_id = ?",
            ("run-1",),
        )
        self.assertEqual(run_after["state"], "STARTING")

        # A new key after the prior steer terminal queues a new steer; node
        # REJECTED (F10 stale) is recorded verbatim without changing the task.
        status, body = self.command_via_proxy(
            kind="STEER_RUN",
            expected_rev="2",
            instruction="stale steer instruction",
            reason="web client: steer active turn",
            idempotency_key="ui-steer:task-1:2:run-1:1:stale",
        )
        self.assertEqual(status, 202)
        self.assertEqual(body["commandId"], "cmd-3")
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
            reason="stale steer: active turn ended/changed (F10)",
        )
        self.assertEqual(rejected.task_phase, "PREPARING")
        self.assertEqual(rejected.task_rev, "2")
        self.assertEqual(rejected.command_status, "REJECTED")
        task = self.json_request("GET", "/api/v1/tasks/task-1")[1]
        self.assertEqual(task["phase"], "PREPARING")
        self.assertEqual(task["rev"], "2")
        control = task["latestControlCommand"]
        self.assertEqual(control["commandId"], "cmd-3")
        self.assertEqual(control["status"], "REJECTED")
        self.assertEqual(
            control["nativeReceipt"]["reason"],
            "stale steer: active turn ended/changed (F10)",
        )

        # UNSUPPORTED receipt is also record-only and never claims delivery.
        status, body = self.command_via_proxy(
            kind="STEER_RUN",
            expected_rev="2",
            instruction="unsupported steer instruction",
            reason="web client: steer active turn",
            idempotency_key="ui-steer:task-1:2:run-1:1:unsupported",
        )
        self.assertEqual(status, 202)
        self.assertEqual(body["commandId"], "cmd-4")
        self.service.claim_command(
            "cmd-4",
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        unsupported = self.service.submit_receipt(
            "cmd-4",
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="UNSUPPORTED",
            reason="native steering not supported by harness",
        )
        self.assertEqual(unsupported.task_phase, "PREPARING")
        self.assertEqual(unsupported.task_rev, "2")
        task = self.json_request("GET", "/api/v1/tasks/task-1")[1]
        control = task["latestControlCommand"]
        self.assertEqual(control["commandId"], "cmd-4")
        self.assertEqual(control["status"], "UNSUPPORTED")
        self.assertEqual(
            control["nativeReceipt"]["reason"],
            "native steering not supported by harness",
        )

        # Move to RUNNING: steer remains available; validation and stale
        # rev/run/epoch errors are surfaced by the coordinator.
        self.service.submit_receipt(
            created["commandId"],
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
        )
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "RUNNING")
        self.assertEqual(task["rev"], "3")
        status, body = self.command_via_proxy(
            kind="STEER_RUN",
            expected_rev="3",
            instruction="run focused tests first",
            reason="web client: steer active turn",
            idempotency_key="ui-steer:task-1:3:run-1:1:running",
        )
        self.assertEqual(status, 202)
        self.assertEqual(body["commandId"], "cmd-5")
        self.assertEqual(body["phase"], "RUNNING")
        self.assertEqual(body["taskRev"], "3")
        for bad_instruction in ("   ", "x" * 4001, "ok\x00bad"):
            with self.subTest(instruction=bad_instruction[:10]):
                status, body = self.command_via_proxy(
                    kind="STEER_RUN",
                    expected_rev="3",
                    instruction=bad_instruction,
                    reason="web client: steer active turn",
                    idempotency_key=f"ui-steer:bad:{len(bad_instruction)}",
                )
                self.assertEqual(status, 400)
                self.assertEqual(body["code"], "INVALID_REQUEST")
        status, body = self.command_via_proxy(
            kind="CANCEL_RUN",
            expected_rev="3",
            instruction="not allowed for cancel",
            idempotency_key="ui-control:instruction-on-cancel",
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "INVALID_REQUEST")
        status, body = self.command_via_proxy(
            kind="STEER_RUN",
            expected_rev="2",
            instruction="stale rev",
            idempotency_key="ui-steer:stale-rev",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "REV_CONFLICT")
        status, body = self.command_via_proxy(
            kind="STEER_RUN",
            expected_rev="3",
            run_id="run-9",
            instruction="wrong run",
            idempotency_key="ui-steer:wrong-run",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "RUN_CONFLICT")
        status, body = self.command_via_proxy(
            kind="STEER_RUN",
            expected_rev="3",
            epoch="9",
            instruction="stale epoch",
            idempotency_key="ui-steer:stale-epoch",
        )
        self.assertEqual(status, 412)
        self.assertEqual(body["code"], "EPOCH_STALE")

        # STEER_RUN PENDING does not block CANCEL_RUN; steer stays PENDING and
        # its later receipt cannot change STOPPING/rev or the latest control.
        status, body = self.command_via_proxy(
            kind="CANCEL_RUN",
            expected_rev="3",
            reason="web client: cancel run",
            idempotency_key="ui-control:task-1:CANCEL_RUN:3:run-1:1",
        )
        self.assertEqual(status, 202)
        self.assertEqual(body["commandId"], "cmd-6")
        self.assertEqual(body["phase"], "STOPPING")
        self.assertEqual(body["taskRev"], "4")
        task = self.json_request("GET", "/api/v1/tasks/task-1")[1]
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "4")
        self.assertEqual(task["latestControlCommand"]["kind"], "CANCEL_RUN")
        self.assertEqual(task["latestControlCommand"]["commandId"], "cmd-6")
        self.assertEqual(task["latestControlCommand"]["status"], "PENDING")
        self.assertIsNone(task["latestControlCommand"]["instruction"])
        steer_still_pending = self.json_request(
            "GET",
            "/api/v1/commands/cmd-5",
        )[1]
        self.assertEqual(steer_still_pending["status"], "PENDING")
        self.assertEqual(
            steer_still_pending["instruction"],
            "run focused tests first",
        )
        steer_rejected = self.service.submit_receipt(
            "cmd-5",
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="REJECTED",
            reason="stale steer after stop requested (F10)",
        )
        self.assertEqual(steer_rejected.task_phase, "STOPPING")
        self.assertEqual(steer_rejected.task_rev, "4")
        task = self.json_request("GET", "/api/v1/tasks/task-1")[1]
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["rev"], "4")
        self.assertEqual(task["latestControlCommand"]["kind"], "CANCEL_RUN")
        self.assertEqual(task["latestControlCommand"]["status"], "PENDING")
        self.assertEqual(
            self.json_request("GET", "/api/v1/commands/cmd-5")[1]["status"],
            "REJECTED",
        )

        self.service.claim_command(
            "cmd-6",
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        cancelled = self.service.submit_receipt(
            "cmd-6",
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
            reason="native turn cancellation applied; lease released",
        )
        self.assertEqual(cancelled.task_phase, "CANCELLED")
        self.assertEqual(cancelled.task_rev, "5")
        task = self.json_request("GET", "/api/v1/tasks/task-1")[1]
        self.assertEqual(task["phase"], "CANCELLED")
        self.assertEqual(task["rev"], "5")
        self.assertEqual(task["latestControlCommand"]["kind"], "CANCEL_RUN")
        self.assertEqual(task["latestControlCommand"]["status"], "APPLIED")

        # STEER_RUN is rejected outside active turn phases.
        for phase_rev in ("5",):
            status, body = self.command_via_proxy(
                kind="STEER_RUN",
                expected_rev=phase_rev,
                instruction="late steer after cancel",
                reason="web client: steer active turn",
                idempotency_key="ui-steer:late-after-cancel",
            )
            self.assertEqual(status, 409)
            self.assertEqual(body["code"], "INVALID_TASK_STATE")
