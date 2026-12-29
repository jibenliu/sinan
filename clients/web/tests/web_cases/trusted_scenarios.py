"""Trusted scenarios for TrustedIdentityIntegrationTests."""

import json

from services.coordinator.tests.helpers import correction_bound_facts, p2_request

from .fixtures import http_request


class TrustedScenarioCases:
    def test_trusted_scenario_packs_and_task_origin(self):
        service, base_url = self._start_stack(enforce_device_scope=True)
        subject = "actor:U7"
        trusted = {
            "X-Authenticated-Subject": subject,
            "X-Authenticated-Projects": "P9",
            "Content-Type": "application/json",
        }
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/scenario-packs",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
                "X-Actor": "actor:EVIL",
                "X-Node-Id": "N3",
                "X-Node-Token": "spoofed-node-token",
            },
        )
        self.assertEqual(status, 200)
        listing = json.loads(payload)
        packs = listing["packs"]
        self.assertEqual(
            [pack["id"] for pack in packs],
            [
                "controlled-fix",
                "dual-approval",
                "frontend-change",
                "read-only-query",
            ],
        )
        frontend = next(
            pack for pack in packs if pack["id"] == "frontend-change"
        )
        self.assertEqual(
            frontend["goalTemplate"]["instructionRef"],
            frontend["defaultInstruction"],
        )
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/scenario-packs/frontend-change",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload), frontend)
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/scenario-packs/unknown-pack",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(payload)["code"], "NOT_FOUND")
        # Missing identity and write/extra routes are blocked by the proxy.
        for method, path, body in (
            ("GET", "/api/v1/scenario-packs", None),
            ("GET", "/api/v1/scenario-packs/frontend-change", None),
        ):
            status, _, payload = http_request(
                base_url,
                method,
                path,
                headers={"X-Authenticated-Projects": "P9"},
            )
            self.assertEqual(status, 401, path)
            self.assertEqual(
                json.loads(payload)["code"],
                "UNAUTHENTICATED",
            )
        for method, path in (
            ("POST", "/api/v1/scenario-packs"),
            ("PUT", "/api/v1/scenario-packs"),
            ("DELETE", "/api/v1/scenario-packs"),
            ("POST", "/api/v1/scenario-packs/frontend-change"),
            ("PUT", "/api/v1/scenario-packs/frontend-change"),
            ("DELETE", "/api/v1/scenario-packs/frontend-change"),
            ("GET", "/api/v1/scenario-packs/frontend-change/extra"),
            ("POST", "/api/v1/scenario-packs/frontend-change/extra"),
            ("GET", "/api/v1/scenario-packs/frontend-change%2Fextra"),
            ("POST", "/api/v1/scenario-packs/frontend-change%2Fextra"),
            ("GET", "/api/v1/tasks/task-1/scenario-packs"),
            ("POST", "/api/v1/tasks/task-1/scenario-packs"),
        ):
            status, _, payload = http_request(
                base_url,
                method,
                path,
                headers=trusted,
                body={} if method in {"POST", "PUT"} else None,
            )
            if method == "DELETE":
                # The web handler does not implement DELETE; it is never proxied.
                self.assertIn(status, {403, 405, 501}, f"{method} {path}")
            else:
                self.assertEqual(status, 403, f"{method} {path}")
                self.assertEqual(json.loads(payload)["code"], "FORBIDDEN")

        # Create a task from a scenario pack with spoofed node headers stripped.
        request_body = p2_request()
        request_body["clientTaskId"] = "trusted-scenario-1"
        request_body["scenarioPackId"] = "frontend-change"
        request_body["scenarioPackVersion"] = frontend["version"]
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks",
            body=request_body,
            headers={
                **trusted,
                "Idempotency-Key": (
                    f"ui-task:trusted-scenario-1:frontend-change:{frontend['version']}"
                ),
                "X-Actor": "actor:EVIL",
                "X-Node-Id": "N3",
                "X-Node-Token": "spoofed-node-token",
            },
        )
        self.assertEqual(status, 201)
        created = json.loads(payload)
        self.assertEqual(created["taskId"], "task-1")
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
        self.assertEqual(
            task["scenarioPack"],
            {
                "id": "frontend-change",
                "version": frontend["version"],
                "name": frontend["name"],
                "riskLevel": "MEDIUM",
                "templateDigest": frontend["templateDigest"],
            },
        )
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
        item = json.loads(payload)["items"][0]
        self.assertEqual(item["scenarioPackId"], "frontend-change")
        self.assertEqual(item["scenarioPackVersion"], frontend["version"])

        # Origin validation errors do not create tasks.
        error_bodies = [
            (
                {**request_body, "clientTaskId": "trusted-unknown", "scenarioPackId": "unknown"},
                "ui-task:trusted-unknown",
                404,
                "NOT_FOUND",
            ),
            (
                {
                    **request_body,
                    "clientTaskId": "trusted-mismatch",
                    "scenarioPackVersion": "9.9.9",
                },
                "ui-task:trusted-mismatch",
                409,
                "SCENARIO_PACK_VERSION_MISMATCH",
            ),
            (
                {
                    **request_body,
                    "clientTaskId": "trusted-version-only",
                    "scenarioPackId": None,
                },
                "ui-task:trusted-version-only",
                400,
                "INVALID_REQUEST",
            ),
        ]
        for body, key, expected_status, expected_code in error_bodies:
            status, _, payload = http_request(
                base_url,
                "POST",
                "/api/v1/tasks",
                body=body,
                headers={**trusted, "Idempotency-Key": key},
            )
            self.assertEqual(status, expected_status)
            self.assertEqual(json.loads(payload)["code"], expected_code)
        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=50",
            headers={
                "X-Authenticated-Subject": subject,
                "X-Authenticated-Projects": "P9",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(payload)["items"]), 1)

    def test_trusted_proxy_approval_flow_uses_trusted_subject(self):
        service, base_url = self._start_stack()
        trusted_headers = {
            "Content-Type": "application/json",
            "X-Authenticated-Subject": "actor:U7",
            "X-Actor": "actor:EVIL",
        }
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks",
            body=p2_request(),
            headers={**trusted_headers, "Idempotency-Key": "ui-task:1"},
        )
        self.assertEqual(status, 201)
        created = json.loads(payload)
        self.assertEqual(created["taskId"], "task-1")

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
            headers={**trusted_headers, "Idempotency-Key": "ui-hold:task-1:3"},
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
            idempotency_key="approval-open-1",
        )
        approval_id = approval["approvalId"]

        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-1",
            headers={"X-Authenticated-Subject": "actor:U7"},
        )
        self.assertEqual(status, 200)
        task = json.loads(payload)
        self.assertEqual(task["phase"], "WAITING_DECISION")
        pending = task["approvals"][0]
        self.assertEqual(pending["approvalId"], approval_id)
        self.assertEqual(pending["kind"], "CORRECTION")
        self.assertEqual(pending["state"], "PENDING")
        self.assertTrue(pending["executable"])

        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks?projectId=P9&creator=actor%3AU7&limit=10",
            headers={"X-Authenticated-Subject": "actor:U7"},
        )
        self.assertEqual(status, 200)
        item = json.loads(payload)["items"][0]
        self.assertEqual(item["phase"], "WAITING_DECISION")

        status, _, payload = http_request(
            base_url,
            "GET",
            f"/api/v1/approvals/{approval_id}",
            headers={"X-Authenticated-Subject": "actor:U7"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["state"], "PENDING")

        status, _, payload = http_request(
            base_url,
            "POST",
            f"/api/v1/approvals/{approval_id}/decisions",
            body={
                "choice": "CORRECT",
                "expectedTaskRev": pending["taskRev"],
                "expectedApprovalRev": pending["approvalRev"],
                "boundDigest": pending["boundDigest"],
                "reason": "keep scope",
            },
            headers={
                **trusted_headers,
                "Idempotency-Key": "ui-decision:approval-1:CORRECT:1:5",
            },
        )
        self.assertEqual(status, 200)
        decision = json.loads(payload)
        self.assertEqual(decision["taskPhase"], "CORRECTING")
        self.assertEqual(decision["taskRev"], "6")

        status, _, payload = http_request(
            base_url,
            "GET",
            "/api/v1/tasks/task-1",
            headers={"X-Authenticated-Subject": "actor:U7"},
        )
        self.assertEqual(status, 200)
        task = json.loads(payload)
        self.assertEqual(task["phase"], "CORRECTING")
        self.assertEqual(
            [item for item in task["approvals"] if item["state"] == "PENDING"],
            [],
        )

    def test_custom_trusted_identity_header_end_to_end(self):
        service, base_url = self._start_stack(
            identity_header="X-Forwarded-User"
        )
        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks",
            body=p2_request(),
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-task:ui-task-1",
                "X-Forwarded-User": "actor:U9",
                "X-Actor": "actor:EVIL",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(service.get_task("task-1")["creator"], "actor:U9")

        status, _, payload = http_request(
            base_url,
            "GET",
            "/identity",
            headers={"X-Forwarded-User": "actor:U9"},
        )
        self.assertEqual(status, 200)
        identity = json.loads(payload)
        self.assertEqual(identity["actor"], "actor:U9")
        self.assertEqual(identity["identityHeader"], "X-Forwarded-User")

        status, _, payload = http_request(
            base_url,
            "POST",
            "/api/v1/tasks",
            body=p2_request(),
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "ui-task:denied",
                "X-Actor": "actor:U9",
            },
        )
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(payload)["code"], "UNAUTHENTICATED")
