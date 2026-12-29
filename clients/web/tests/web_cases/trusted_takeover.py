"""Trusted takeover for TrustedIdentityIntegrationTests."""

import base64
import hashlib
import json

from services.coordinator.service import Principal
from services.coordinator.tests.helpers import correction_bound_facts, p2_request

from .fixtures import http_request


class TrustedTakeoverCases:
    def test_trusted_p6_takeover_with_project_claims_and_handoff(self):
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
                "Idempotency-Key": "ui-task:trusted-takeover",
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

        def trusted_takeover(
            *,
            expected_rev,
            run_id="run-1",
            epoch="1",
            reason="trusted takeover",
            key="ui-takeover:trusted",
            extra_headers=None,
            headers_override=None,
        ):
            headers = {
                **trusted,
                "Idempotency-Key": key,
                **(extra_headers or {}),
            }
            if headers_override is not None:
                headers = headers_override
            return http_request(
                base_url,
                "POST",
                "/api/v1/tasks/task-1/takeover",
                body={
                    "expectedTaskRev": str(expected_rev),
                    "runId": run_id,
                    "epoch": str(epoch),
                    "reason": reason,
                },
                headers=headers,
            )

        # Active turn rejected before expectedTaskRev, even with a stale rev.
        status, _, payload = trusted_takeover(
            expected_rev="2",
            key="ui-takeover:trusted-active",
        )
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(payload)["code"], "INVALID_TASK_STATE")
        self.assertIn(
            "cancel/stop before takeover",
            json.loads(payload)["message"],
        )

        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/hold",
            body={"expectedTaskRev": "3", "reason": "manual policy hold"},
            headers={**trusted, "Idempotency-Key": "ui-hold:task-1:3"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["phase"], "HOLDING")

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
            idempotency_key="approval-open-takeover",
        )
        approval_id = approval["approvalId"]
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
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["rev"], "5")
        self.assertEqual(task["approvals"][0]["approvalId"], approval_id)
        self.assertEqual(task["approvals"][0]["state"], "PENDING")

        # POST-only allowlist: takeover GET/extra segments and run takeover
        # remain blocked; GET commands is still blocked.
        for method, path in (
            ("GET", "/api/v1/tasks/task-1/takeover"),
            ("PUT", "/api/v1/tasks/task-1/takeover"),
            ("GET", "/api/v1/tasks/task-1/takeover/extra"),
            ("POST", "/api/v1/tasks/task-1/takeover/extra"),
            ("GET", "/api/v1/tasks/task-1/takeover%2Fextra"),
            ("POST", "/api/v1/tasks/task-1/takeover%2Fextra"),
            ("POST", "/api/v1/runs/run-1/takeover"),
            ("GET", "/api/v1/commands/cmd-1"),
        ):
            status, _, payload = http_request(
                base_url,
                method,
                path,
                headers=trusted,
                body={} if method in {"POST", "PUT"} else None,
            )
            self.assertEqual(status, 403, f"{method} {path}")
            self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")

        # F25 authorization: creator only + project claims bound to creator.
        status, _, payload = trusted_takeover(
            expected_rev="5",
            key="ui-takeover:wrong-project",
            headers_override={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P10",
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-takeover:wrong-project",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")
        status, _, payload = trusted_takeover(
            expected_rev="5",
            key="ui-takeover:other-subject",
            headers_override={
                "X-Authenticated-Subject": "actor:U8",
                "X-Authenticated-Projects": "P9",
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-takeover:other-subject",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")
        status, _, payload = trusted_takeover(
            expected_rev="5",
            key="ui-takeover:no-subject",
            headers_override={
                "X-Authenticated-Projects": "P9",
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-takeover:no-subject",
            },
        )
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(payload)["code"], "UNAUTHENTICATED")
        status, _, payload = trusted_takeover(
            expected_rev="4",
            key="ui-takeover:stale-rev",
        )
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(payload)["code"], "REV_CONFLICT")
        status, _, payload = trusted_takeover(
            expected_rev="5",
            run_id="run-9",
            key="ui-takeover:wrong-run",
        )
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(payload)["code"], "RUN_CONFLICT")
        status, _, payload = trusted_takeover(
            expected_rev="5",
            epoch="9",
            key="ui-takeover:stale-epoch",
        )
        self.assertEqual(status, 412)
        self.assertEqual(json.loads(payload)["code"], "EPOCH_STALE")

        # Spoofed browser identity/node headers are stripped in trusted mode;
        # takeover succeeds as the trusted creator.
        takeover_key = "ui-takeover:trusted-1"
        status, response_headers, payload = trusted_takeover(
            expected_rev="5",
            reason="  trusted takeover  ",
            key=takeover_key,
            extra_headers={
                "X-Actor": "actor:EVIL",
                "X-Node-Id": "N3",
                "X-Node-Token": "spoofed-node-token",
            },
        )
        self.assertEqual(status, 202)
        self.assertEqual(response_headers["cache-control"], "no-store")
        queued = json.loads(payload)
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
                "reason": "trusted takeover",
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
        self.assertEqual(task["phase"], "QUEUED")
        self.assertEqual(task["rev"], "6")
        self.assertEqual(task["goalVersion"], "1")
        self.assertEqual(task["creator"], subject)
        self.assertIsNone(task["currentRunId"])
        self.assertIsNone(task["currentRunEpoch"])
        self.assertIsNone(task["latestHandoff"])
        self.assertEqual(task["approvals"][0]["approvalId"], approval_id)
        self.assertEqual(task["approvals"][0]["state"], "SUPERSEDED")
        self.assertEqual(task["approvals"][0]["approvalRev"], "2")
        queued_command = service.get_command("cmd-2")
        self.assertEqual(queued_command["kind"], "START_RUN")
        self.assertEqual(queued_command["status"], "PENDING")
        self.assertEqual(queued_command["takeoverFromRunId"], "run-1")
        self.assertEqual(queued_command["targetNodeId"], "N3")

        # Same-key replay and QUEUED-state errors.
        status, _, payload = trusted_takeover(
            expected_rev="5",
            reason="  trusted takeover  ",
            key=takeover_key,
        )
        self.assertEqual(status, 202)
        self.assertEqual(json.loads(payload), queued)
        status, _, payload = trusted_takeover(
            expected_rev="5",
            reason="changed with same key",
            key=takeover_key,
        )
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(payload)["code"], "KEY_REUSED")
        for stale_rev in ("5", "6"):
            status, _, payload = trusted_takeover(
                expected_rev=stale_rev,
                reason="repeat while queued",
                key=f"ui-takeover:trusted-queued-{stale_rev}",
            )
            self.assertEqual(status, 409)
            self.assertEqual(json.loads(payload)["code"], "INVALID_TASK_STATE")

        # New run claim exposes the handoff through Q1 for the trusted user.
        claimed2 = service.claim_command(
            "cmd-2",
            node_id="N3",
            capability_ref="K1",
        )
        self.assertEqual((claimed2.run_id, claimed2.epoch), ("run-2", 2))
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
        self.assertEqual(task["phase"], "PREPARING")
        self.assertEqual(task["rev"], "7")
        self.assertEqual(task["goalVersion"], "1")
        self.assertEqual(task["currentRunId"], "run-2")
        self.assertEqual(task["currentRunEpoch"], "2")
        handoff = task["latestHandoff"]
        self.assertIsNotNone(handoff)
        self.assertEqual(
            handoff,
            service.get_run_handoff(
                "run-2",
                principal=Principal(
                    subject=subject,
                    authorized_projects=frozenset({"P9"}),
                ),
            ),
        )
        self.assertEqual(handoff["fromRunId"], "run-1")
        self.assertEqual(handoff["fromEpoch"], "1")
        self.assertEqual(handoff["fromGoalVersion"], "1")
        self.assertEqual(handoff["toRunId"], "run-2")
        self.assertEqual(handoff["toEpoch"], "2")
        self.assertEqual(handoff["toGoalVersion"], "1")
        self.assertEqual(handoff["priorWorkspaceRev"], "W0")
        self.assertEqual(handoff["priorApprovalCount"], 1)
        self.assertEqual(
            handoff["priorApprovals"][0]["approvalId"],
            approval_id,
        )
        self.assertEqual(
            handoff["priorApprovals"][0]["state"],
            "SUPERSEDED",
        )
        self.assertFalse(handoff["truncated"])
        self.assertRegex(
            handoff["handoffDigest"],
            r"^sha256:[0-9a-f]{64}$",
        )
        self.assertEqual(
            service.get_command("cmd-2")["takeoverFromRunId"],
            "run-1",
        )

    def test_trusted_p6_cross_node_target_and_progress(self):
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
                "Idempotency-Key": "ui-task:trusted-cross",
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

        def heartbeat(node_id, *, project_id="P9", capability_ref="K2"):
            service.heartbeat(
                node_id,
                device_version=f"{node_id}-1.0",
                capabilities=[{"action": "write", "mode": "MANAGED_WRITE"}],
                current_lease={},
                last_cursor="0",
                project_id=project_id,
                harness="claude",
                capability_ref=capability_ref,
            )

        heartbeat("N4")
        heartbeat("N5", project_id="P10")
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks/task-1/hold",
            body={"expectedTaskRev": "3", "reason": "manual policy hold"},
            headers={**trusted, "Idempotency-Key": "ui-hold:task-1:3"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["phase"], "HOLDING")
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/projects/P9/nodes",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(status, 200)
        nodes = {
            node["nodeId"]: node for node in json.loads(payload)["nodes"]
        }
        self.assertTrue(nodes["N3"]["online"])
        self.assertTrue(nodes["N4"]["online"])
        self.assertNotIn("N5", nodes)

        def trusted_takeover(
            *,
            target_node_id=None,
            expected_rev="4",
            key="ui-takeover:trusted-cross",
            extra_headers=None,
        ):
            body = {
                "expectedTaskRev": expected_rev,
                "runId": "run-1",
                "epoch": "1",
                "reason": "trusted cross-node takeover",
            }
            if target_node_id is not None:
                body["targetNodeId"] = target_node_id
            return http_request(
                base_url,
                "POST",
                "/api/v1/tasks/task-1/takeover",
                body=body,
                headers={
                    **trusted,
                    "Idempotency-Key": key,
                    **(extra_headers or {}),
                },
            )

        # Foreign-project target is unavailable to a P9-scoped creator.
        status, _, payload = trusted_takeover(
            target_node_id="N5",
            key="ui-takeover:trusted-foreign-target",
        )
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(payload)["code"], "TARGET_NODE_UNAVAILABLE")
        status, _, payload = trusted_takeover(
            target_node_id="N4",
            key="ui-takeover:trusted-cross-wrong-project",
            extra_headers={"X-Authenticated-Projects": "P10"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")

        status, response_headers, payload = trusted_takeover(
            target_node_id="N4",
            key="ui-takeover:trusted-cross-1",
            extra_headers={
                "X-Actor": "actor:EVIL",
                "X-Node-Id": "N3",
                "X-Node-Token": "spoofed-node-token",
            },
        )
        self.assertEqual(status, 202)
        self.assertEqual(response_headers["cache-control"], "no-store")
        queued = json.loads(payload)
        self.assertEqual(queued["targetNodeId"], "N4")
        self.assertEqual(queued["commandId"], "cmd-2")
        self.assertEqual(queued["takeoverId"], "takeover-1")
        self.assertEqual(queued["state"], "EXPORT_PENDING")
        self.assertEqual(queued["taskRev"], "5")
        self.assertEqual(queued["goalVersion"], "1")
        self.assertEqual(queued["reason"], "trusted cross-node takeover")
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
        self.assertIsNone(task["currentRunNodeId"])
        self.assertEqual(task["latestTakeover"]["state"], "EXPORT_PENDING")
        self.assertEqual(task["latestTakeover"]["sourceNodeId"], "N3")
        self.assertEqual(task["latestTakeover"]["targetNodeId"], "N4")
        self.assertIsNone(task["latestHandoff"])

        service.claim_command(
            "cmd-2",
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        archive = b"trusted-cross-bundle"
        digest = "sha256:" + hashlib.sha256(archive).hexdigest()
        uploaded = service.upload_takeover_bundle(
            "takeover-1",
            format="tar.gz",
            digest=digest,
            size=len(archive),
            archive_base64=base64.b64encode(archive).decode("ascii"),
            node_id="N3",
        )
        self.assertEqual(uploaded["startCommandId"], "cmd-3")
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
        self.assertEqual(task["latestTakeover"]["state"], "READY")
        self.assertEqual(task["latestTakeover"]["bundleDigest"], digest)
        self.assertEqual(task["latestTakeover"]["bundleSize"], len(archive))

        claimed2 = service.claim_command(
            "cmd-3",
            node_id="N4",
            capability_ref="K2",
        )
        self.assertEqual((claimed2.run_id, claimed2.epoch), ("run-2", 2))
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
        self.assertEqual(task["phase"], "PREPARING")
        self.assertEqual(task["currentRunNodeId"], "N4")
        self.assertEqual(task["latestTakeover"]["state"], "CLAIMED")
        self.assertEqual(task["latestTakeover"]["toRunId"], "run-2")
        self.assertIsNotNone(task["latestHandoff"])
        self.assertEqual(task["latestHandoff"]["fromRunId"], "run-1")
        self.assertEqual(task["latestHandoff"]["toRunId"], "run-2")
