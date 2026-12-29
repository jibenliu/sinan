"""Web fixture for WebClientTests."""

import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request

from clients.web.server import create_web_server
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import (
    correction_bound_facts,
    make_service,
    p2_request,
)

from .fixtures import DIRECT_OPENER


class WebFixture(unittest.TestCase):
    def setUp(self):
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.coordinator = create_server(
            CoordinatorApp(self.service),
            host="127.0.0.1",
            port=0,
        )
        self.addCleanup(self.coordinator.server_close)
        self.addCleanup(self.coordinator.shutdown)
        coordinator_thread = threading.Thread(
            target=self.coordinator.serve_forever,
            daemon=True,
        )
        coordinator_thread.start()
        host, port = self.coordinator.server_address[:2]
        self.web = create_web_server(
            f"http://{host}:{port}",
            host="127.0.0.1",
            port=0,
        )
        self.addCleanup(self.web.server_close)
        self.addCleanup(self.web.shutdown)
        web_thread = threading.Thread(
            target=self.web.serve_forever,
            daemon=True,
        )
        web_thread.start()
        web_host, web_port = self.web.server_address[:2]
        self.base_url = f"http://{web_host}:{web_port}"

    def request(self, method, path, *, body=None, headers=None):
        request = Request(
            self.base_url + path,
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers=headers or {},
        )
        try:
            with DIRECT_OPENER.open(request, timeout=10) as response:
                return response.status, response.read()
        except HTTPError as error:
            try:
                return error.code, error.read()
            finally:
                error.close()

    def json_request(self, method, path, *, body=None, headers=None):
        status, payload = self.request(method, path, body=body, headers=headers)
        return status, json.loads(payload) if payload else {}

    def create_task_via_proxy(
        self,
        *,
        client_task_id="ui-task-1",
        idempotency_key=None,
    ):
        payload = p2_request()
        payload["clientTaskId"] = client_task_id
        headers = {
            "Content-Type": "application/json",
            "Idempotency-Key": idempotency_key or f"ui-task:{client_task_id}",
            "X-Actor": "actor:U7",
        }
        return self.request("POST", "/api/v1/tasks", body=payload, headers=headers)

    def claim_and_apply(self, command_id):
        claimed = self.service.claim_command(
            command_id,
            node_id="N3",
            capability_ref="K1",
        )
        self.service.submit_receipt(
            command_id,
            run_id=claimed.run_id,
            epoch=claimed.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        return claimed

    def hold_via_proxy(self, task_id="task-1", expected_rev="3"):
        return self.json_request(
            "POST",
            f"/api/v1/tasks/{task_id}/hold",
            body={
                "expectedTaskRev": str(expected_rev),
                "reason": "manual policy hold",
            },
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": f"ui-hold:{task_id}:{expected_rev}",
                "X-Actor": "actor:U7",
            },
        )

    def takeover_via_proxy(
        self,
        task_id="task-1",
        *,
        expected_rev,
        run_id="run-1",
        epoch="1",
        reason="start a fresh thread on the same node",
        target_node_id=None,
        idempotency_key=None,
        actor="actor:U7",
        extra_headers=None,
        body_override=None,
    ):
        if body_override is not None:
            body = body_override
        else:
            body = {
                "expectedTaskRev": str(expected_rev),
                "runId": run_id,
                "epoch": str(epoch),
                "reason": reason,
            }
            if target_node_id is not None:
                body["targetNodeId"] = target_node_id
        headers = {
            "Content-Type": "application/json",
            "Idempotency-Key": (
                idempotency_key
                or f"ui-takeover:{task_id}:{expected_rev}:{run_id}:{epoch}"
            ),
        }
        if actor is not None:
            headers["X-Actor"] = actor
        if extra_headers:
            headers.update(extra_headers)
        return self.json_request(
            "POST",
            f"/api/v1/tasks/{task_id}/takeover",
            body=body,
            headers=headers,
        )

    def compile_goal_via_proxy(
        self,
        *,
        requirement=None,
        base_goal=None,
        acceptance_refs=None,
        source_refs=None,
        idempotency_key=None,
        actor="actor:U7",
        extra_headers=None,
        body_override=None,
    ):
        if body_override is not None:
            body = body_override
        else:
            body = {"requirement": requirement}
            if base_goal is not None:
                body["baseGoal"] = base_goal
            if acceptance_refs is not None:
                body["acceptanceRefs"] = acceptance_refs
            if source_refs is not None:
                body["sourceRefs"] = source_refs
        headers = {"Content-Type": "application/json"}
        if actor is not None:
            headers["X-Actor"] = actor
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        if extra_headers:
            headers.update(extra_headers)
        return self.json_request(
            "POST",
            "/api/v1/goals/compile",
            body=body,
            headers=headers,
        )

    def open_correction_via_proxy(self, run_id, expected_rev=4):
        expires_at = "2026-12-22T09:15:00Z"
        return self.json_request(
            "POST",
            f"/api/v1/runs/{run_id}/approvals",
            body={
                "kind": "CORRECTION",
                "decisionRef": "D1",
                "expectedTaskRev": str(expected_rev),
                "boundFacts": correction_bound_facts(
                    run_id,
                    expires_at=expires_at,
                ),
                "choices": ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
                "expiresAt": expires_at,
            },
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": f"ui-approval-open:{run_id}:{expected_rev}",
            },
        )

    def decide_via_proxy(self, approval, choice, expected_rev):
        return self.json_request(
            "POST",
            f"/api/v1/approvals/{approval['approvalId']}/decisions",
            body={
                "choice": choice,
                "expectedTaskRev": str(expected_rev),
                "expectedApprovalRev": approval["approvalRev"],
                "boundDigest": approval["boundDigest"],
                "reason": f"{choice.lower()} via proxy test",
            },
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": (
                    f"ui-decision:{approval['approvalId']}:{choice}:"
                    f"{approval['approvalRev']}:{expected_rev}"
                ),
                "X-Actor": "actor:U7",
            },
        )

    def command_via_proxy(
        self,
        task_id="task-1",
        *,
        kind,
        expected_rev,
        run_id="run-1",
        epoch="1",
        reason=None,
        instruction=None,
        idempotency_key=None,
        headers_extra=None,
    ):
        headers = {
            "Content-Type": "application/json",
            "Idempotency-Key": idempotency_key
            or f"ui-control:{task_id}:{kind}:{expected_rev}:{run_id}:{epoch}",
            "X-Actor": "actor:U7",
        }
        if headers_extra:
            headers.update(headers_extra)
        body = {
            "expectedTaskRev": str(expected_rev),
            "runId": run_id,
            "epoch": str(epoch),
            "kind": kind,
            "reason": reason or f"web client: {kind.lower()}",
        }
        if instruction is not None:
            body["instruction"] = instruction
        return self.json_request(
            "POST",
            f"/api/v1/tasks/{task_id}/commands",
            body=body,
            headers=headers,
        )
