"""Takeover for WebClientTests."""

import base64
import hashlib
import json

from .fixtures import http_request


class TakeoverCases:
    def test_api_proxy_dev_p6_takeover_and_handoff(self):
        status, body = self.create_task_via_proxy()
        self.assertEqual(status, 201)
        created = json.loads(body)
        claimed = self.claim_and_apply(created["commandId"])
        self.assertEqual((claimed.run_id, claimed.epoch), ("run-1", 1))
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "RUNNING")
        self.assertEqual(task["rev"], "3")

        # Active-turn phases are rejected before expectedTaskRev is checked.
        for stale_rev in ("3", "2"):
            status, body = self.takeover_via_proxy(
                expected_rev=stale_rev,
                idempotency_key=f"ui-takeover:active-{stale_rev}",
            )
            self.assertEqual(status, 409)
            self.assertEqual(body["code"], "INVALID_TASK_STATE")
            self.assertIn("cancel/stop before takeover", body["message"])

        status, body = self.hold_via_proxy(expected_rev="3")
        self.assertEqual(status, 200)
        self.assertEqual(body["phase"], "HOLDING")
        status, approval = self.open_correction_via_proxy(
            "run-1",
            expected_rev=4,
        )
        self.assertEqual(status, 201)
        self.assertEqual(approval["taskRev"], "5")
        approval_id = approval["approvalId"]
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["rev"], "5")
        self.assertEqual(task["approvals"][0]["state"], "PENDING")

        # Safe phase: validation, ownership, and rev/run/epoch errors.
        status, body = self.takeover_via_proxy(
            expected_rev="5",
            body_override={
                "expectedTaskRev": "5",
                "runId": "run-1",
                "epoch": "1",
                "reason": "with unknown field",
                "nodeId": "N3",
            },
            idempotency_key="ui-takeover:unknown-field",
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "INVALID_REQUEST")
        for bad_reason in ("   ", "x" * 1001, "ok\x00bad"):
            with self.subTest(reason=bad_reason[:12]):
                status, body = self.takeover_via_proxy(
                    expected_rev="5",
                    reason=bad_reason,
                    idempotency_key=f"ui-takeover:bad-reason:{len(bad_reason)}",
                )
                self.assertEqual(status, 400)
                self.assertEqual(body["code"], "INVALID_REQUEST")
        status, body = self.json_request(
            "POST",
            "/api/v1/tasks/task-1/takeover",
            body={
                "expectedTaskRev": "5",
                "runId": "run-1",
                "epoch": "1",
                "reason": "missing idempotency key",
            },
            headers={
                "Content-Type": "application/json",
                "X-Actor": "actor:U7",
            },
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "INVALID_REQUEST")
        status, body = self.takeover_via_proxy(
            expected_rev="5",
            actor=None,
            idempotency_key="ui-takeover:no-actor",
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "UNAUTHENTICATED")
        status, body = self.takeover_via_proxy(
            expected_rev="5",
            actor="actor:U8",
            idempotency_key="ui-takeover:other-actor",
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["code"], "FORBIDDEN")
        status, body = self.takeover_via_proxy(
            expected_rev="4",
            idempotency_key="ui-takeover:stale-rev",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "REV_CONFLICT")
        status, body = self.takeover_via_proxy(
            expected_rev="5",
            run_id="run-9",
            idempotency_key="ui-takeover:wrong-run",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "RUN_CONFLICT")
        status, body = self.takeover_via_proxy(
            expected_rev="5",
            epoch="9",
            idempotency_key="ui-takeover:stale-epoch",
        )
        self.assertEqual(status, 412)
        self.assertEqual(body["code"], "EPOCH_STALE")

        # Direct coordinator calls with node markers are rejected; the web
        # proxy strips spoofed node headers so the browser remains user-only.
        coord_host, coord_port = self.coordinator.server_address[:2]
        coord_base = f"http://{coord_host}:{coord_port}"
        for marker in (
            {"X-Node-Id": "N3"},
            {"X-Node-Token": "spoofed-node-token"},
        ):
            status, _, payload = http_request(
                coord_base,
                "POST",
                "/v1/tasks/task-1/takeover",
                body={
                    "expectedTaskRev": "5",
                    "runId": "run-1",
                    "epoch": "1",
                    "reason": "node marker should fail",
                },
                headers={
                    "Content-Type": "application/json",
                    "Idempotency-Key": (
                        "ui-takeover:direct-node-marker:"
                        + ",".join(sorted(marker))
                    ),
                    "X-Actor": "actor:U7",
                    **marker,
                },
            )
            self.assertEqual(status, 403)
            self.assertEqual(json.loads(payload)["code"], "NODE_FORBIDDEN")
        status, body = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["rev"], "5")
        self.assertEqual(task["approvals"][0]["state"], "PENDING")

        # Successful takeover via dev proxy (spoofed node headers stripped).
        raw_reason = "  start a fresh thread on the same node  "
        takeover_key = "ui-takeover:task-1:5:run-1:1:fresh"
        status, queued = self.takeover_via_proxy(
            expected_rev="5",
            reason=raw_reason,
            target_node_id="N3",
            idempotency_key=takeover_key,
            extra_headers={
                "X-Node-Id": "N3",
                "X-Node-Token": "spoofed-node-token",
            },
        )
        self.assertEqual(status, 202)
        self.assertEqual(
            queued,
            {
                "taskId": "task-1",
                "fromRunId": "run-1",
                "targetNodeId": "N3",
                "commandId": "cmd-2",
                "phase": "QUEUED",
                "taskRev": "6",
                "goalVersion": "1",
                "reason": "start a fresh thread on the same node",
            },
        )

        # Task/run/lease/approval effects and the new START_RUN command.
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "QUEUED")
        self.assertEqual(task["rev"], "6")
        self.assertEqual(task["goalVersion"], "1")
        self.assertIsNone(task["currentRunId"])
        self.assertIsNone(task["currentRunEpoch"])
        self.assertIsNone(task["currentRunNodeId"])
        self.assertIsNone(task["latestTakeover"])
        self.assertIsNone(task["latestHandoff"])
        self.assertEqual(task["approvals"][0]["approvalId"], approval_id)
        self.assertEqual(task["approvals"][0]["state"], "SUPERSEDED")
        self.assertEqual(task["approvals"][0]["approvalRev"], "2")
        old_run = self.store.query_one(
            "SELECT state FROM runs WHERE run_id = ?",
            ("run-1",),
        )
        self.assertEqual(old_run["state"], "CLOSED")
        self.assertIsNone(
            self.store.query_one(
                "SELECT holder FROM leases WHERE task_id = ?",
                ("task-1",),
            )
        )
        old_command = self.service.get_command(created["commandId"])
        self.assertEqual(old_command["kind"], "START_RUN")
        self.assertIsNone(old_command["takeoverFromRunId"])
        new_command = self.service.get_command("cmd-2")
        self.assertEqual(new_command["kind"], "START_RUN")
        self.assertEqual(new_command["status"], "PENDING")
        self.assertEqual(new_command["takeoverFromRunId"], "run-1")
        self.assertEqual(new_command["targetNodeId"], "N3")
        self.assertEqual(new_command["expectedPhase"], "QUEUED")
        status, dev_command = self.json_request(
            "GET",
            "/api/v1/commands/cmd-2",
        )
        self.assertEqual(status, 200)
        self.assertEqual(dev_command["takeoverFromRunId"], "run-1")

        # Same key/payload replays the cached 202 even in QUEUED; changed
        # payload -> KEY_REUSED; new key in QUEUED -> INVALID_TASK_STATE even
        # with the old revision.
        status, replay = self.takeover_via_proxy(
            expected_rev="5",
            reason=raw_reason,
            target_node_id="N3",
            idempotency_key=takeover_key,
        )
        self.assertEqual(status, 202)
        self.assertEqual(replay, queued)
        status, body = self.takeover_via_proxy(
            expected_rev="5",
            reason="different reason with same key",
            idempotency_key=takeover_key,
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "KEY_REUSED")
        for stale_rev in ("5", "6"):
            status, body = self.takeover_via_proxy(
                expected_rev=stale_rev,
                reason="repeat takeover while queued",
                idempotency_key=f"ui-takeover:queued-{stale_rev}",
            )
            self.assertEqual(status, 409)
            self.assertEqual(body["code"], "INVALID_TASK_STATE")
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "QUEUED")
        self.assertEqual(task["rev"], "6")

        # New run claim builds the handoff from the closed run and exposes it
        # through Q1 latestHandoff (with takeoverFromRunId on the new command).
        claimed2 = self.service.claim_command(
            "cmd-2",
            node_id="N3",
            capability_ref="K1",
        )
        self.assertEqual((claimed2.run_id, claimed2.epoch), ("run-2", 2))
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "PREPARING")
        self.assertEqual(task["rev"], "7")
        self.assertEqual(task["goalVersion"], "1")
        self.assertEqual(task["currentRunId"], "run-2")
        self.assertEqual(task["currentRunEpoch"], "2")
        handoff = task["latestHandoff"]
        self.assertIsNotNone(handoff)
        self.assertEqual(handoff, self.service.get_run_handoff("run-2"))
        self.assertEqual(handoff["fromRunId"], "run-1")
        self.assertEqual(handoff["fromEpoch"], "1")
        self.assertEqual(handoff["fromGoalVersion"], "1")
        self.assertEqual(handoff["toRunId"], "run-2")
        self.assertEqual(handoff["toEpoch"], "2")
        self.assertEqual(handoff["toGoalVersion"], "1")
        self.assertEqual(handoff["priorWorkspaceRev"], "W0")
        self.assertEqual(handoff["priorApprovalCount"], 1)
        self.assertEqual(handoff["priorApprovals"][0]["approvalId"], approval_id)
        self.assertEqual(handoff["priorApprovals"][0]["kind"], "CORRECTION")
        self.assertEqual(handoff["priorApprovals"][0]["state"], "SUPERSEDED")
        self.assertIsNone(handoff["priorApprovals"][0]["choice"])
        self.assertEqual(handoff["priorManifestCount"], 0)
        self.assertEqual(handoff["priorManifestDigests"], [])
        self.assertFalse(handoff["truncated"])
        self.assertRegex(
            handoff["handoffDigest"],
            r"^sha256:[0-9a-f]{64}$",
        )
        new_lease = self.store.query_one(
            "SELECT holder, epoch FROM leases WHERE task_id = ?",
            ("task-1",),
        )
        self.assertEqual((new_lease["holder"], new_lease["epoch"]), ("N3", 2))
        claimed_command = self.service.get_command("cmd-2")
        self.assertEqual(claimed_command["status"], "ACCEPTED")
        self.assertEqual(claimed_command["takeoverFromRunId"], "run-1")

    def test_api_proxy_dev_p6_cross_node_takeover_progress(self):
        status, body = self.create_task_via_proxy()
        self.assertEqual(status, 201)
        created = json.loads(body)
        claimed = self.claim_and_apply(created["commandId"])
        self.assertEqual((claimed.run_id, claimed.epoch), ("run-1", 1))
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "RUNNING")
        self.assertEqual(task["currentRunNodeId"], "N3")
        self.assertIsNone(task["latestTakeover"])

        def register_node(
            node_id,
            *,
            project_id="P9",
            harness="claude",
            capability_ref="K2",
        ):
            self.service.heartbeat(
                node_id,
                device_version=f"{node_id}-1.0",
                capabilities=[{"action": "write", "mode": "MANAGED_WRITE"}],
                current_lease={},
                last_cursor="0",
                project_id=project_id,
                harness=harness,
                capability_ref=capability_ref,
            )

        register_node("N4")
        register_node("N5", project_id="P10")
        status, body = self.hold_via_proxy(expected_rev="3")
        self.assertEqual(status, 200)
        self.assertEqual(body["phase"], "HOLDING")
        status, nodes = self.json_request("GET", "/api/v1/projects/P9/nodes")
        self.assertEqual(status, 200)
        by_id = {node["nodeId"]: node for node in nodes["nodes"]}
        self.assertEqual(
            [(node_id, by_id[node_id]["online"]) for node_id in sorted(by_id)],
            [("N3", True), ("N4", True)],
        )

        # Target validation in the safe phase.
        for body_override in (
            {
                "expectedTaskRev": "4",
                "runId": "run-1",
                "epoch": "1",
                "reason": "empty target",
                "targetNodeId": "",
            },
            {
                "expectedTaskRev": "4",
                "runId": "run-1",
                "epoch": "1",
                "reason": "spaces target",
                "targetNodeId": "   ",
            },
            {
                "expectedTaskRev": "4",
                "runId": "run-1",
                "epoch": "1",
                "reason": "numeric target",
                "targetNodeId": 4,
            },
        ):
            status, body = self.takeover_via_proxy(
                expected_rev="4",
                body_override=body_override,
                idempotency_key=(
                    "ui-takeover:bad-target:"
                    + str(body_override["targetNodeId"])
                ),
            )
            self.assertEqual(status, 400)
            self.assertEqual(body["code"], "INVALID_REQUEST")
        for target, key in (
            ("N9", "ui-takeover:unknown-target"),
            ("N5", "ui-takeover:foreign-target"),
        ):
            status, body = self.takeover_via_proxy(
                expected_rev="4",
                target_node_id=target,
                idempotency_key=key,
            )
            self.assertEqual(status, 409)
            self.assertEqual(body["code"], "TARGET_NODE_UNAVAILABLE")
        status, body = self.takeover_via_proxy(
            expected_rev="4",
            target_node_id="N4",
            actor="actor:U8",
            idempotency_key="ui-takeover:other-actor-target",
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["code"], "FORBIDDEN")

        # Offline target -> TARGET_NODE_UNAVAILABLE; online list reflects the
        # coordinator freshness window; the source node remains the same.
        self.clock.advance(121)
        status, nodes = self.json_request("GET", "/api/v1/projects/P9/nodes")
        by_id = {node["nodeId"]: node for node in nodes["nodes"]}
        self.assertFalse(by_id["N3"]["online"])
        self.assertFalse(by_id["N4"]["online"])
        status, body = self.takeover_via_proxy(
            expected_rev="4",
            target_node_id="N4",
            idempotency_key="ui-takeover:offline-target",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "TARGET_NODE_UNAVAILABLE")
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "HOLDING")
        self.assertEqual(task["rev"], "4")
        register_node("N4")
        status, nodes = self.json_request("GET", "/api/v1/projects/P9/nodes")
        by_id = {node["nodeId"]: node for node in nodes["nodes"]}
        self.assertFalse(by_id["N3"]["online"])
        self.assertTrue(by_id["N4"]["online"])

        # Cross-node takeover: 202 carries takeoverId/state; task is QUEUED,
        # goal unchanged, old run closed and no handoff yet.
        cross_key = "ui-takeover:cross-1"
        status, queued = self.takeover_via_proxy(
            expected_rev="4",
            reason="  move to N4  ",
            target_node_id="N4",
            idempotency_key=cross_key,
            extra_headers={
                "X-Node-Id": "N3",
                "X-Node-Token": "spoofed-node-token",
            },
        )
        self.assertEqual(status, 202)
        self.assertEqual(
            queued,
            {
                "taskId": "task-1",
                "fromRunId": "run-1",
                "targetNodeId": "N4",
                "commandId": "cmd-2",
                "phase": "QUEUED",
                "taskRev": "5",
                "goalVersion": "1",
                "reason": "move to N4",
                "takeoverId": "takeover-1",
                "state": "EXPORT_PENDING",
            },
        )
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "QUEUED")
        self.assertEqual(task["rev"], "5")
        self.assertEqual(task["goalVersion"], "1")
        self.assertIsNone(task["currentRunId"])
        self.assertIsNone(task["currentRunEpoch"])
        self.assertIsNone(task["currentRunNodeId"])
        self.assertIsNone(task["latestHandoff"])
        progress = task["latestTakeover"]
        self.assertEqual(
            progress,
            self.service.get_task("task-1")["latestTakeover"],
        )
        self.assertEqual(progress["takeoverId"], "takeover-1")
        self.assertEqual(progress["taskId"], "task-1")
        self.assertEqual(progress["state"], "EXPORT_PENDING")
        self.assertEqual(progress["fromRunId"], "run-1")
        self.assertEqual(progress["fromEpoch"], "1")
        self.assertEqual(progress["fromGoalVersion"], "1")
        self.assertEqual(progress["sourceNodeId"], "N3")
        self.assertEqual(progress["targetNodeId"], "N4")
        self.assertEqual(progress["exportCommandId"], "cmd-2")
        self.assertIsNone(progress["startCommandId"])
        self.assertIsNone(progress["toRunId"])
        self.assertIsNone(progress["bundleDigest"])
        self.assertIsNone(progress["bundleSize"])
        self.assertIsNone(progress["error"])
        self.assertEqual(progress["reason"], "move to N4")
        self.assertTrue(progress["createdAt"])
        self.assertTrue(progress["updatedAt"])
        self.assertEqual(
            self.service.get_command("cmd-2")["kind"],
            "EXPORT_WORKSPACE",
        )
        self.assertEqual(
            self.service.get_command("cmd-2")["takeoverId"],
            "takeover-1",
        )
        self.assertIsNone(
            self.store.query_one(
                "SELECT holder FROM leases WHERE task_id = ?",
                ("task-1",),
            )
        )

        # Replay/target-key and QUEUED-state idempotency.
        status, replay = self.takeover_via_proxy(
            expected_rev="4",
            reason="  move to N4  ",
            target_node_id="N4",
            idempotency_key=cross_key,
        )
        self.assertEqual(status, 202)
        self.assertEqual(replay, queued)
        status, body = self.takeover_via_proxy(
            expected_rev="4",
            reason="  move to N4  ",
            target_node_id="N3",
            idempotency_key=cross_key,
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "KEY_REUSED")
        status, body = self.takeover_via_proxy(
            expected_rev="5",
            reason="repeat while queued",
            target_node_id="N4",
            idempotency_key="ui-takeover:cross-queued-repeat",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "INVALID_TASK_STATE")

        # Export claim (no lease), bundle upload -> READY + target START_RUN.
        export_claim = self.service.claim_command(
            "cmd-2",
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        self.assertIsNone(export_claim.to_wire()["lease"])
        self.assertIsNone(
            self.store.query_one(
                "SELECT holder FROM leases WHERE task_id = ?",
                ("task-1",),
            )
        )
        archive = b"workspace-bundle-from-N3-for-N4"
        digest = "sha256:" + hashlib.sha256(archive).hexdigest()
        uploaded = self.service.upload_takeover_bundle(
            "takeover-1",
            format="tar.gz",
            digest=digest,
            size=len(archive),
            archive_base64=base64.b64encode(archive).decode("ascii"),
            node_id="N3",
        )
        self.assertEqual(uploaded["state"], "READY")
        self.assertEqual(uploaded["targetNodeId"], "N4")
        self.assertEqual(uploaded["startCommandId"], "cmd-3")
        self.assertEqual(uploaded["bundleDigest"], digest)
        self.assertEqual(uploaded["bundleSize"], len(archive))
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "QUEUED")
        self.assertEqual(task["rev"], "5")
        self.assertIsNone(task["latestHandoff"])
        ready = task["latestTakeover"]
        self.assertEqual(ready["state"], "READY")
        self.assertEqual(ready["takeoverId"], "takeover-1")
        self.assertEqual(ready["startCommandId"], "cmd-3")
        self.assertEqual(ready["bundleDigest"], digest)
        self.assertEqual(ready["bundleSize"], len(archive))
        self.assertEqual(ready["sourceNodeId"], "N3")
        self.assertEqual(ready["targetNodeId"], "N4")
        self.assertEqual(self.service.get_command("cmd-3")["kind"], "START_RUN")
        self.assertEqual(
            self.service.get_command("cmd-3")["takeoverFromRunId"],
            "run-1",
        )

        # Target claims run-2: CLAIMED + handoff from run-1, current node N4.
        target_claim = self.service.claim_command(
            "cmd-3",
            node_id="N4",
            capability_ref="K2",
        )
        self.assertEqual((target_claim.run_id, target_claim.epoch), ("run-2", 2))
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "PREPARING")
        self.assertEqual(task["rev"], "6")
        self.assertEqual(task["goalVersion"], "1")
        self.assertEqual(task["currentRunId"], "run-2")
        self.assertEqual(task["currentRunEpoch"], "2")
        self.assertEqual(task["currentRunNodeId"], "N4")
        claimed_progress = task["latestTakeover"]
        self.assertEqual(claimed_progress["state"], "CLAIMED")
        self.assertEqual(claimed_progress["toRunId"], "run-2")
        self.assertEqual(claimed_progress["startCommandId"], "cmd-3")
        self.assertEqual(claimed_progress["bundleDigest"], digest)
        self.assertEqual(claimed_progress["bundleSize"], len(archive))
        handoff = task["latestHandoff"]
        self.assertIsNotNone(handoff)
        self.assertEqual(handoff, self.service.get_run_handoff("run-2"))
        self.assertEqual(handoff["fromRunId"], "run-1")
        self.assertEqual(handoff["toRunId"], "run-2")
        self.assertEqual(handoff["fromEpoch"], "1")
        self.assertEqual(handoff["toEpoch"], "2")
        self.assertEqual(handoff["fromGoalVersion"], "1")
        self.assertEqual(handoff["toGoalVersion"], "1")
        self.assertIsNone(handoff["priorWorkspaceRev"])
        self.assertEqual(handoff["priorApprovalCount"], 0)
        self.assertEqual(handoff["priorManifestCount"], 0)
        self.assertFalse(handoff["truncated"])
        self.assertRegex(
            handoff["handoffDigest"],
            r"^sha256:[0-9a-f]{64}$",
        )
        lease = self.store.query_one(
            "SELECT holder, run_id, epoch FROM leases WHERE task_id = ?",
            ("task-1",),
        )
        self.assertEqual(
            (lease["holder"], lease["run_id"], lease["epoch"]),
            ("N4", "run-2", 2),
        )

        # Target APPLIED -> RUNNING; bundle bytes cleared, metadata retained.
        applied = self.service.submit_receipt(
            "cmd-3",
            run_id="run-2",
            epoch=2,
            receipt_seq="1",
            status="APPLIED",
            native_ref="turn-cross",
        )
        self.assertEqual(applied.task_phase, "RUNNING")
        self.assertEqual(applied.task_rev, "7")
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "RUNNING")
        self.assertEqual(task["currentRunNodeId"], "N4")
        self.assertEqual(task["latestTakeover"]["state"], "CLAIMED")
        self.assertEqual(task["latestTakeover"]["bundleDigest"], digest)
        self.assertEqual(task["latestTakeover"]["bundleSize"], len(archive))
        self.assertEqual(task["latestHandoff"], handoff)
        bundle_row = self.store.query_one(
            "SELECT archive, digest, size FROM takeover_bundles WHERE takeover_id = ?",
            ("takeover-1",),
        )
        self.assertIsNone(bundle_row["archive"])
        self.assertEqual(bundle_row["digest"], digest)
        self.assertEqual(bundle_row["size"], len(archive))

        # Second cross-node takeover whose source export fails -> FAILED +
        # BLOCKED (fail-closed), exposed through Q1 latestTakeover.
        register_node("N6", capability_ref="K3")
        status, body = self.hold_via_proxy(expected_rev="7")
        self.assertEqual(status, 200)
        self.assertEqual(body["phase"], "HOLDING")
        status, failed_queued = self.takeover_via_proxy(
            expected_rev="8",
            run_id="run-2",
            epoch="2",
            reason="export failure path",
            target_node_id="N6",
            idempotency_key="ui-takeover:cross-export-fail",
        )
        self.assertEqual(status, 202)
        self.assertEqual(failed_queued["commandId"], "cmd-4")
        self.assertEqual(failed_queued["takeoverId"], "takeover-2")
        self.assertEqual(failed_queued["state"], "EXPORT_PENDING")
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "QUEUED")
        self.assertEqual(task["rev"], "9")
        self.assertEqual(task["latestTakeover"]["sourceNodeId"], "N4")
        self.assertEqual(task["latestTakeover"]["targetNodeId"], "N6")
        self.service.claim_command(
            "cmd-4",
            node_id="N4",
            capability_ref="K2",
            expected_epoch=2,
        )
        export_failed = self.service.submit_receipt(
            "cmd-4",
            run_id="run-2",
            epoch=2,
            receipt_seq="1",
            status="REJECTED",
            reason="source export failed: disk error",
        )
        self.assertEqual(export_failed.task_phase, "BLOCKED")
        self.assertEqual(export_failed.task_rev, "10")
        status, task = self.json_request("GET", "/api/v1/tasks/task-1")
        self.assertEqual(task["phase"], "BLOCKED")
        self.assertEqual(task["rev"], "10")
        self.assertIsNone(task["currentRunId"])
        self.assertIsNone(task["currentRunNodeId"])
        self.assertIsNone(task["latestHandoff"])
        failed_progress = task["latestTakeover"]
        self.assertEqual(failed_progress["takeoverId"], "takeover-2")
        self.assertEqual(failed_progress["state"], "FAILED")
        self.assertEqual(failed_progress["sourceNodeId"], "N4")
        self.assertEqual(failed_progress["targetNodeId"], "N6")
        self.assertEqual(failed_progress["exportCommandId"], "cmd-4")
        self.assertIsNone(failed_progress["startCommandId"])
        self.assertIsNone(failed_progress["bundleDigest"])
        self.assertIn("source export failed: disk error", failed_progress["error"])
        self.assertEqual(
            self.service.get_command("cmd-4")["status"],
            "REJECTED",
        )
