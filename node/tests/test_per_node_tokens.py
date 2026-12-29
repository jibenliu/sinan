"""Node-side per-node token identity tests (coordinator task-47).

Uses a real per-node-token-protected CoordinatorApp: this node's own token is
accepted on node-facing calls, foreign/missing/shared-only/mismatched tokens
are rejected without side effects, and user methods never carry node headers.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from node.adapters.sync import CoordinatorHttpClient
from node.adapters.sync.http import CoordinatorHttpError
from node.core.application.verifier import AssertionSpec
from node.runner import NodeRunner
from node.storage.sqlite.store import LocalNodeStore
from node.tests.test_node_token_auth import (
    RecordingCoordinatorApp,
    _route_matches,
    _SHARED_NODE_ROUTES,
    _STRICT_NODE_ROUTES,
)
from node.tests.test_runner import FakeHarness
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import (
    create_task,
    goal_with_acceptance_refs,
    make_service,
    p2_request,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
N3_TOKEN = "per-node-n3-token"
N4_OLD_TOKEN = "per-node-n4-old-token"
N4_TOKEN = "per-node-n4-new-token"
SHARED_TOKEN = "shared-legacy-token"
NO_PROXY_OPENER = build_opener(ProxyHandler({}))
PER_NODE_STRICT_ROUTES = _STRICT_NODE_ROUTES + (
    ("POST", re.compile(r"^/v1/runs/[^/]+/context-manifests$")),
)


class PerNodeTokenTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        (self.repo / "web").mkdir(parents=True)
        (self.repo / "web" / "index.html").write_text(
            "baseline page",
            encoding="utf-8",
        )
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.local_store = LocalNodeStore(":memory:")
        self.addCleanup(self.local_store.close)
        self.base_app = CoordinatorApp(
            self.service,
            node_token_map={
                "N3": N3_TOKEN,
                "N4": [N4_OLD_TOKEN, N4_TOKEN],
            },
            node_token=SHARED_TOKEN,
        )
        self.recorder = RecordingCoordinatorApp(self.base_app)
        self.base_url = self._start_server(self.recorder)
        self.user = CoordinatorHttpClient(self.base_url)

    def _start_server(self, app) -> str:
        server = create_server(app, host="127.0.0.1", port=0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.05),
            daemon=True,
        ).start()
        host, port = server.server_address[:2]
        return f"http://{host}:{port}"

    def _node(self, node_id: str, token: str | None) -> CoordinatorHttpClient:
        return CoordinatorHttpClient(
            self.base_url,
            node_id=node_id,
            node_token=token,
        )

    def _node_heartbeat(
        self,
        client: CoordinatorHttpClient,
        node_id: str,
        *,
        project_id: str = "P9",
    ) -> dict:
        return client.heartbeat(
            node_id,
            device_version="per-node-test",
            capabilities=[],
            current_lease={},
            last_cursor="0",
            project_id=project_id,
            harness="codex",
            capability_ref="K1",
        )

    def _create_task_via_api(
        self,
        node_id: str,
        key: str,
    ) -> tuple[dict, dict]:
        payload = p2_request()
        payload["goal"] = goal_with_acceptance_refs("AC01")
        payload["nodeId"] = node_id
        payload["clientTaskId"] = f"client-{key}"
        created = self.user.create_task(
            payload,
            actor="actor:U7",
            idempotency_key=f"create-{key}",
        )
        return payload, created

    def _start_run(
        self,
        node_id: str,
        token: str,
        created: dict,
    ) -> tuple[CoordinatorHttpClient, dict]:
        client = self._node(node_id, token)
        self._node_heartbeat(client, node_id)
        lease = client.claim_command(
            created["commandId"],
            node_id=node_id,
            capability_ref="K1",
        )
        client.submit_receipt(
            created["commandId"],
            run_id=lease["runId"],
            epoch=int(lease["epoch"]),
            receipt_seq="1",
            status="APPLIED",
        )
        return client, lease

    def _hold_and_open(
        self,
        client: CoordinatorHttpClient,
        *,
        node_id: str,
        task_id: str,
        run_id: str,
        epoch: int,
        key: str,
    ) -> tuple[dict, dict]:
        task = self.service.get_task(task_id)
        client.hold_task(
            task_id,
            expected_task_rev=int(task["rev"]),
            reason="per-node test hold",
            actor="actor:U7",
            idempotency_key=f"{key}-hold",
        )
        held = self.service.get_task(task_id)
        expires = "2026-12-22T09:15:00Z"
        bound_facts = {
            "taskId": task_id,
            "runId": run_id,
            "nodeId": node_id,
            "epoch": str(epoch),
            "goalVersion": held["goalVersion"],
            "planRef": "S1",
            "workspaceRev": "W0",
            "decisionRef": "D1",
            "originalActionDigest": "sha256:original",
            "replacementPlanDigest": "sha256:replacement",
            "capabilityRef": "K1",
            "allowedChoiceSet": [
                "CORRECT",
                "REPLAN",
                "REQUEST_REVISION",
                "CANCEL",
            ],
            "expiresAt": expires,
        }
        approval = client.open_approval(
            run_id=run_id,
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=int(held["rev"]),
            bound_facts=bound_facts,
            choices=[
                "CORRECT",
                "REPLAN",
                "REQUEST_REVISION",
                "CANCEL",
            ],
            expires_at=expires,
            idempotency_key=f"{key}-approval",
        )
        return approval, self.service.get_task(task_id)

    def _raw_get(
        self,
        path: str,
        *,
        token: str | None = None,
        node_id: str | None = None,
        actor: str | None = None,
    ) -> tuple[int, dict]:
        headers: dict[str, str] = {}
        if token is not None:
            headers["X-Node-Token"] = token
        if node_id is not None:
            headers["X-Node-Id"] = node_id
        if actor is not None:
            headers["X-Actor"] = actor
        request = Request(self.base_url + path, headers=headers, method="GET")
        try:
            with NO_PROXY_OPENER.open(request, timeout=5) as response:
                return int(response.status), json.loads(
                    response.read() or b"{}"
                )
        except HTTPError as error:
            try:
                raw = error.read()
            finally:
                error.close()
            return int(error.code), json.loads(raw or b"{}")

    # ------------------------------------------------------------------
    # runner + full node flow with its own per-node token
    # ------------------------------------------------------------------
    def test_runner_full_flow_with_per_node_token(self) -> None:
        user = CoordinatorHttpClient(self.base_url)
        payload = p2_request()
        payload["goal"] = goal_with_acceptance_refs("AC01")
        created = user.create_task(
            payload,
            actor="actor:U7",
            idempotency_key="per-node-run-create",
        )
        node3 = self._node("N3", N3_TOKEN)
        harness = FakeHarness()
        runner = NodeRunner(
            coordinator=node3,
            node_id="N3",
            capability_ref="K1",
            workspace_source=str(self.repo),
            workspace_root=str(self.root / "workspaces"),
            store=self.local_store,
            harness=harness,
            assertion_specs=[
                AssertionSpec("AC01", "file_exists", path="web/index.html")
            ],
            clock=self.clock.now,
            poll_seconds=0,
            project_id="P9",
            harness_name="codex",
        )
        self.addCleanup(runner.close)

        first = runner.step()
        self.assertEqual(first["tick"]["executed"], ["cmd-1"])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        correction = task["approvals"][0]
        user.decide_approval(
            approval_id=correction["approvalId"],
            choice="CORRECT",
            expected_task_rev=int(correction["taskRev"]),
            expected_approval_rev=int(correction["approvalRev"]),
            bound_digest=correction["boundDigest"],
            actor="actor:U7",
            idempotency_key="per-node-correct",
        )
        second = runner.step()
        self.assertEqual(second["tick"]["executed"], ["cmd-2"])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "AWAITING_ACCEPTANCE")
        final = next(
            approval
            for approval in task["approvals"]
            if approval["kind"] == "FINAL"
        )
        user.decide_approval(
            approval_id=final["approvalId"],
            choice="ACCEPT",
            expected_task_rev=int(final["taskRev"]),
            expected_approval_rev=int(final["approvalRev"]),
            bound_digest=final["boundDigest"],
            actor="actor:U7",
            idempotency_key="per-node-accept",
        )
        self.assertEqual(self.service.get_task("task-1")["phase"], "DONE")
        runner.step()
        self.assertEqual(self.local_store.get_current_lease(), {})
        self.assertEqual(harness.kinds, ["START_RUN", "CORRECT"])
        manifests = self.service.list_context_manifests("task-1")["items"]
        self.assertEqual(len(manifests), 2)
        self.assertEqual(len(self._events("ExecutionGuardPassed")), 2)
        self.assertEqual(self._events("ContextManifestPublishFailed"), [])

        # Every strict/shared node call carried this node's token and id.
        strict_or_shared = [
            request
            for request in self.recorder.requests
            if _route_matches(
                request["method"], request["path"], PER_NODE_STRICT_ROUTES
            )
            or _route_matches(
                request["method"], request["path"], _SHARED_NODE_ROUTES
            )
        ]
        self.assertTrue(strict_or_shared)
        paths_seen = {request["path"] for request in strict_or_shared}
        self.assertIn("/v1/nodes/N3/heartbeat", paths_seen)
        self.assertIn("/v1/nodes/N3/commands", paths_seen)
        self.assertIn("/v1/runs/run-1/context-manifests", paths_seen)
        self.assertIn("/v1/runs/run-1/events", paths_seen)
        self.assertIn("/v1/runs/run-1/bundles", paths_seen)
        self.assertIn("/v1/tasks/task-1/hold", paths_seen)
        self.assertTrue(
            any(path.startswith("/v1/runs/run-1/approvals") for path in paths_seen)
        )
        for request in strict_or_shared:
            self.assertEqual(
                request["headers"].get("x-node-token"),
                N3_TOKEN,
                request,
            )
            self.assertEqual(
                request["headers"].get("x-node-id"),
                "N3",
                request,
            )

        # Explicit reads with the node token (and token-only derivation).
        self.assertEqual(node3.get_task("task-1")["taskId"], "task-1")
        self.assertEqual(
            node3.get_command("cmd-1")["commandId"],
            "cmd-1",
        )
        self.assertEqual(
            len(node3.list_context_manifests("task-1")["items"]),
            2,
        )
        self.assertEqual(
            node3.get_approval(correction["approvalId"])["approvalId"],
            correction["approvalId"],
        )
        token_only = CoordinatorHttpClient(
            self.base_url,
            node_token=N3_TOKEN,
        )
        self.assertEqual(token_only.get_task("task-1")["taskId"], "task-1")
        self.assertEqual(
            token_only.get_command("cmd-1")["commandId"],
            "cmd-1",
        )
        self.assertEqual(
            token_only.get_approval(correction["approvalId"])["approvalId"],
            correction["approvalId"],
        )
        self.assertEqual(
            len(token_only.list_context_manifests("task-1")["items"]),
            2,
        )
        status, events = self._raw_get(
            "/v1/tasks/task-1/events",
            token=N3_TOKEN,
        )
        self.assertEqual(status, 200)
        self.assertIn("items", events)
        status, events = self._raw_get(
            "/v1/tasks/task-1/events",
            token=N3_TOKEN,
            node_id="N3",
        )
        self.assertEqual(status, 200)
        self.assertIn("items", events)

        # User methods never sent node headers; user endpoints were unaffected.
        user_requests = [
            request
            for request in self.recorder.requests
            if request["path"] == "/v1/tasks"
            or request["path"].endswith("/decisions")
        ]
        self.assertEqual(len(user_requests), 3)
        for request in user_requests:
            self.assertNotIn("x-node-token", request["headers"])
            self.assertNotIn("x-node-id", request["headers"])

    def _events(self, event_type: str) -> list[dict]:
        return [
            event
            for event in self.local_store.events()
            if event["eventType"] == event_type
        ]

    # ------------------------------------------------------------------
    # user methods / user P4 carry no node headers
    # ------------------------------------------------------------------
    def test_user_methods_and_user_p4_send_no_node_headers(self) -> None:
        node3 = self._node("N3", N3_TOKEN)
        node3.health()
        created = node3.create_task(
            p2_request(),
            actor="actor:U7",
            idempotency_key="per-node-user-create",
        )
        node3.list_tasks(project_id="P9", creator="actor:U7")
        node3.list_nodes("P9")
        user_paths = {
            "/v1/health",
            "/v1/tasks",
            "/v1/projects/P9/nodes",
        }
        user_requests = [
            request
            for request in self.recorder.requests
            if request["path"] in user_paths
        ]
        self.assertGreaterEqual(len(user_requests), 4)
        for request in user_requests:
            self.assertNotIn("x-node-token", request["headers"], request)
            self.assertNotIn("x-node-id", request["headers"], request)

        # Start the run with the node token, then exercise user P4 without
        # node headers: it must be accepted as a user endpoint.
        lease = node3.claim_command(
            created["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        node3.submit_receipt(
            created["commandId"],
            run_id=lease["runId"],
            epoch=int(lease["epoch"]),
            receipt_seq="1",
            status="APPLIED",
        )
        task = self.service.get_task(created["taskId"])
        self.assertEqual(task["phase"], "RUNNING")
        stop = self.user.request_command(
            created["taskId"],
            expected_task_rev=int(task["rev"]),
            run_id=lease["runId"],
            epoch=int(lease["epoch"]),
            kind="REQUEST_STOP",
            reason="user p4 per-node",
            actor="actor:U7",
            idempotency_key="per-node-user-p4",
        )
        self.assertEqual(stop["phase"], "STOPPING")
        p4_requests = [
            request
            for request in self.recorder.requests
            if request["path"] == f"/v1/tasks/{created['taskId']}/commands"
        ]
        self.assertEqual(len(p4_requests), 1)
        self.assertNotIn("x-node-token", p4_requests[0]["headers"])
        self.assertNotIn("x-node-id", p4_requests[0]["headers"])
        self.assertEqual(
            self.service.get_task(created["taskId"])["phase"],
            "STOPPING",
        )

    # ------------------------------------------------------------------
    # missing / foreign / shared-only / mismatched tokens
    # ------------------------------------------------------------------
    def test_missing_foreign_shared_and_header_mismatch_rejected(self) -> None:
        cases = [
            ("missing", self._node("N3", None), 401, "NODE_UNAUTHENTICATED"),
            ("wrong", self._node("N3", "not-a-token"), 403, "NODE_FORBIDDEN"),
            ("foreign", self._node("N3", N4_TOKEN), 403, "NODE_FORBIDDEN"),
            ("shared-only", self._node("N3", SHARED_TOKEN), 403, "NODE_FORBIDDEN"),
            (
                "header-mismatch",
                self._node("N4", N3_TOKEN),
                403,
                "NODE_FORBIDDEN",
            ),
            (
                "token-mismatch",
                self._node("N3", N4_TOKEN),
                403,
                "NODE_FORBIDDEN",
            ),
        ]
        for label, client, status, code in cases:
            with self.subTest(case=label):
                with self.assertRaises(CoordinatorHttpError) as caught:
                    self._node_heartbeat(client, "N3")
                self.assertEqual(caught.exception.status, status)
                self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.service.list_nodes("P9"), [])

        # Pull/receipts/reads with missing/foreign tokens are rejected too.
        with self.assertRaises(CoordinatorHttpError) as caught:
            self._node("N3", None).pull_commands("N3")
        self.assertEqual(caught.exception.status, 401)
        with self.assertRaises(CoordinatorHttpError) as caught:
            self._node("N3", N4_TOKEN).pull_commands("N3")
        self.assertEqual(caught.exception.status, 403)

        # Token-only clients authenticate via token-derived node identity.
        token_only_n3 = CoordinatorHttpClient(
            self.base_url,
            node_token=N3_TOKEN,
        )
        self._node_heartbeat(token_only_n3, "N3")
        token_only_n4 = CoordinatorHttpClient(
            self.base_url,
            node_token=N4_TOKEN,
        )
        self._node_heartbeat(token_only_n4, "N4")
        self.assertEqual(
            sorted(node["nodeId"] for node in self.service.list_nodes("P9")),
            ["N3", "N4"],
        )
        with self.assertRaises(CoordinatorHttpError) as caught:
            self._node("N3", N3_TOKEN).heartbeat(
                "N4",
                device_version="v",
                capabilities=[],
                current_lease={},
                last_cursor="0",
                project_id="P9",
                harness="codex",
                capability_ref="K1",
            )
        self.assertEqual(caught.exception.status, 403)

    def test_per_node_rotation_tokens_both_accepted(self) -> None:
        for token in (N4_OLD_TOKEN, N4_TOKEN):
            client = self._node("N4", token)
            heartbeat = self._node_heartbeat(client, "N4")
            self.assertIn("serverTime", heartbeat)
        with self.assertRaises(CoordinatorHttpError) as caught:
            self._node_heartbeat(self._node("N4", N3_TOKEN), "N4")
        self.assertEqual(caught.exception.status, 403)

    # ------------------------------------------------------------------
    # cross-node isolation
    # ------------------------------------------------------------------
    def test_cross_node_resource_access_rejected_without_side_effects(self) -> None:
        _, created4 = self._create_task_via_api("N4", "cross-n4")
        client4, lease4 = self._start_run("N4", N4_TOKEN, created4)
        approval4, task4 = self._hold_and_open(
            client4,
            node_id="N4",
            task_id=created4["taskId"],
            run_id=lease4["runId"],
            epoch=int(lease4["epoch"]),
            key="cross-n4",
        )
        decision4 = self.user.decide_approval(
            approval_id=approval4["approvalId"],
            choice="CORRECT",
            expected_task_rev=int(approval4["taskRev"]),
            expected_approval_rev=int(approval4["approvalRev"]),
            bound_digest=approval4["boundDigest"],
            actor="actor:U7",
            idempotency_key="cross-n4-correct",
        )
        correct_cmd = decision4["commandId"]
        task4_after = self.service.get_task(created4["taskId"])
        self.assertEqual(task4_after["phase"], "CORRECTING")
        self.assertEqual(len(task4_after["approvals"]), 1)

        node3 = self._node("N3", N3_TOKEN)
        token_only_n3 = CoordinatorHttpClient(
            self.base_url,
            node_token=N3_TOKEN,
        )
        node4 = self._node("N4", N4_TOKEN)
        token_only_n4 = CoordinatorHttpClient(
            self.base_url,
            node_token=N4_TOKEN,
        )
        mismatch_n4_token = self._node("N4", N3_TOKEN)
        mismatch_n3_token = self._node("N3", N4_TOKEN)
        run4 = lease4["runId"]
        epoch4 = int(lease4["epoch"])

        checks = [
            ("heartbeat", node3, lambda c: self._node_heartbeat(c, "N4")),
            ("pull", node3, lambda c: c.pull_commands("N4")),
            (
                "claim-n3-body",
                node3,
                lambda c: c.claim_command(
                    correct_cmd,
                    node_id="N3",
                    capability_ref="K1",
                ),
            ),
            (
                "claim-n4-body",
                node3,
                lambda c: c.claim_command(
                    correct_cmd,
                    node_id="N4",
                    capability_ref="K1",
                ),
            ),
            (
                "claim-n3-token",
                token_only_n3,
                lambda c: c.claim_command(
                    correct_cmd,
                    node_id="N3",
                    capability_ref="K1",
                ),
            ),
            (
                "consume",
                node3,
                lambda c: c.consume_command(
                    correct_cmd,
                    run_id=run4,
                    epoch=epoch4,
                    observed_workspace_rev="W0",
                    bound_digest=approval4["boundDigest"],
                    capability_ref="K1",
                    idempotency_key="cross-consume",
                ),
            ),
            (
                "receipt",
                node3,
                lambda c: c.submit_receipt(
                    correct_cmd,
                    run_id=run4,
                    epoch=epoch4,
                    receipt_seq="1",
                    status="REJECTED",
                ),
            ),
            (
                "open-approval",
                node3,
                lambda c: c.open_approval(
                    run_id=run4,
                    kind="CORRECTION",
                    decision_ref="D1",
                    expected_task_rev=int(task4_after["rev"]),
                    bound_facts={"taskId": created4["taskId"]},
                    choices=["CORRECT"],
                    expires_at="2026-12-22T09:15:00Z",
                    idempotency_key="cross-open",
                ),
            ),
            (
                "ingest-events",
                node3,
                lambda c: c.ingest_events(
                    run4,
                    epoch=str(epoch4),
                    stream_id="cross",
                    events=[],
                    idempotency_key="cross-events",
                ),
            ),
            (
                "submit-bundle",
                node3,
                lambda c: c.submit_bundle(
                    run4,
                    workspace_rev="W0",
                    goal_version=task4_after["goalVersion"],
                    plan_ref="S1",
                    bundle_ref="B-cross",
                    assertion_results=[],
                    artifact_ref="artifact-cross",
                    idempotency_key="cross-bundle",
                ),
            ),
            (
                "store-manifest",
                node3,
                lambda c: c.store_context_manifest(
                    run4,
                    manifest={
                        "goalVersion": task4_after["goalVersion"],
                    },
                    command_id=correct_cmd,
                    idempotency_key="cross-manifest",
                ),
            ),
            ("get-task", node3, lambda c: c.get_task(created4["taskId"])),
            ("get-command", node3, lambda c: c.get_command(correct_cmd)),
            (
                "get-approval",
                node3,
                lambda c: c.get_approval(approval4["approvalId"]),
            ),
            (
                "list-manifests",
                node3,
                lambda c: c.list_context_manifests(created4["taskId"]),
            ),
            (
                "hold",
                node3,
                lambda c: c.hold_task(
                    created4["taskId"],
                    expected_task_rev=int(task4_after["rev"]),
                    reason="cross hold",
                    actor="actor:U7",
                    idempotency_key="cross-hold",
                ),
            ),
            (
                "token-only-get-task",
                token_only_n3,
                lambda c: c.get_task(created4["taskId"]),
            ),
            (
                "token-only-get-command",
                token_only_n3,
                lambda c: c.get_command(correct_cmd),
            ),
            (
                "token-only-list-manifests",
                token_only_n3,
                lambda c: c.list_context_manifests(created4["taskId"]),
            ),
            (
                "mismatch-header-get-task",
                mismatch_n4_token,
                lambda c: c.get_task(created4["taskId"]),
            ),
            (
                "mismatch-header-get-command",
                mismatch_n3_token,
                lambda c: c.get_command(correct_cmd),
            ),
        ]
        for label, client, call in checks:
            with self.subTest(operation=label):
                with self.assertRaises(CoordinatorHttpError) as caught:
                    call(client)
                self.assertEqual(caught.exception.status, 403)
                self.assertEqual(caught.exception.code, "NODE_FORBIDDEN")
        # The owning node's token-only client passes auth on the same command
        # but is rejected by business validation (not yet consumed).
        with self.assertRaises(CoordinatorHttpError) as caught:
            token_only_n4.submit_receipt(
                correct_cmd,
                run_id=run4,
                epoch=epoch4,
                receipt_seq="1",
                status="REJECTED",
            )
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.code, "COMMAND_NOT_CONSUMED")
        status, body = self._raw_get(
            f"/v1/tasks/{created4['taskId']}/events",
            token=N3_TOKEN,
            node_id="N3",
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["code"], "NODE_FORBIDDEN")
        status, body = self._raw_get(
            f"/v1/tasks/{created4['taskId']}/events",
            token=N3_TOKEN,
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["code"], "NODE_FORBIDDEN")

        # No cross-node side effects.
        task_after = self.service.get_task(created4["taskId"])
        self.assertEqual(task_after["phase"], "CORRECTING")
        self.assertEqual(len(task_after["approvals"]), 1)
        command_row = self.store.query_one(
            "SELECT * FROM commands WHERE command_id = ?",
            (correct_cmd,),
        )
        self.assertEqual(command_row["status"], "PENDING")
        self.assertIsNone(command_row["claimed_by"])
        self.assertIsNone(command_row["consumed_at"])
        self.assertEqual(
            self.store.query_one(
                "SELECT COUNT(*) AS count FROM run_events WHERE run_id = ?",
                (run4,),
            )["count"],
            0,
        )
        self.assertEqual(
            self.service.list_context_manifests(created4["taskId"])["items"],
            [],
        )

        # The owning node's token is accepted on the same resources.
        self.assertEqual(
            node4.get_task(created4["taskId"])["taskId"],
            created4["taskId"],
        )
        self.assertEqual(
            node4.get_command(correct_cmd)["commandId"],
            correct_cmd,
        )
        self.assertEqual(
            node4.get_approval(approval4["approvalId"])["approvalId"],
            approval4["approvalId"],
        )
        self.assertEqual(
            token_only_n4.get_task(created4["taskId"])["taskId"],
            created4["taskId"],
        )
        self.assertEqual(
            token_only_n4.get_command(correct_cmd)["commandId"],
            correct_cmd,
        )
        self.assertEqual(
            token_only_n4.list_context_manifests(created4["taskId"])["items"],
            [],
        )
        status, body = self._raw_get(
            f"/v1/tasks/{created4['taskId']}/events",
            token=N4_TOKEN,
        )
        self.assertEqual(status, 200)
        self.assertIn("items", body)

    # ------------------------------------------------------------------
    # token-only client derives node for D1-D4 / P5 / A1 / node reads
    # ------------------------------------------------------------------
    def test_token_only_client_derives_node_for_node_marked_calls(self) -> None:
        _, created = self._create_task_via_api("N3", "token-only")
        token_only = CoordinatorHttpClient(
            self.base_url,
            node_token=N3_TOKEN,
        )
        self._node_heartbeat(token_only, "N3")
        token_only.pull_commands("N3")
        lease = token_only.claim_command(
            created["commandId"],
            node_id="N3",
            capability_ref="K1",
        )
        token_only.submit_receipt(
            created["commandId"],
            run_id=lease["runId"],
            epoch=int(lease["epoch"]),
            receipt_seq="1",
            status="APPLIED",
        )
        self.assertEqual(
            token_only.get_task(created["taskId"])["taskId"],
            created["taskId"],
        )
        self.assertEqual(
            token_only.get_command(created["commandId"])["commandId"],
            created["commandId"],
        )
        approval, task = self._hold_and_open(
            token_only,
            node_id="N3",
            task_id=created["taskId"],
            run_id=lease["runId"],
            epoch=int(lease["epoch"]),
            key="token-only",
        )
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(
            token_only.get_approval(approval["approvalId"])["approvalId"],
            approval["approvalId"],
        )
        self.assertEqual(
            token_only.list_context_manifests(created["taskId"])["items"],
            [],
        )
        self.assertIn(
            "serverTime",
            token_only.heartbeat(
                "N3",
                device_version="v",
                capabilities=[],
                current_lease={},
                last_cursor="0",
                project_id="P9",
                harness="codex",
                capability_ref="K1",
            ),
        )
        # Token-only requests never sent X-Node-Id.
        for request in self.recorder.requests:
            self.assertNotIn("x-node-id", request["headers"], request)

    # ------------------------------------------------------------------
    # runner --node-token-file / AC_NODE_TOKEN_FILE
    # ------------------------------------------------------------------
    def _run_cli(
        self,
        extra_args: list[str],
        *,
        env_extra: dict[str, str] | None = None,
        node_id: str = "N3",
        store_name: str = "node.sqlite3",
    ) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env.pop("AC_NODE_TOKEN", None)
        env.pop("AC_NODE_TOKEN_FILE", None)
        if env_extra:
            env.update(env_extra)
        args = [
            sys.executable,
            "-m",
            "node.runner",
            "--coordinator",
            self.base_url,
            "--node-id",
            node_id,
            "--project-id",
            "P9",
            "--source",
            str(self.repo),
            "--assertion-pack",
            str(REPO_ROOT / "examples/demo/ac01.json"),
            "--store",
            str(self.root / store_name),
            "--workspace-root",
            str(self.root / f"workspaces-{node_id}-{store_name}"),
            "--once",
            "--poll-seconds",
            "0",
            "--harness",
            "codex",
        ] + extra_args
        return subprocess.run(
            args,
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def test_runner_node_token_file_and_env_fallback(self) -> None:
        n3_file = self.root / "n3.token"
        n3_file.write_text(f"\n{N3_TOKEN}\n", encoding="utf-8")
        n4_file = self.root / "n4.token"
        n4_file.write_text(f"{N4_TOKEN}\n", encoding="utf-8")
        wrong_file = self.root / "n4-for-n3.token"
        wrong_file.write_text(f"{N4_TOKEN}\n", encoding="utf-8")

        cli = self._run_cli(
            ["--node-token-file", str(n3_file)],
            store_name="cli-file.sqlite3",
        )
        self.assertEqual(cli.returncode, 0, cli.stdout + cli.stderr)
        self.assertNotIn(N3_TOKEN, cli.stdout + cli.stderr)
        self.assertEqual(
            [node["nodeId"] for node in self.service.list_nodes("P9")],
            ["N3"],
        )

        env_file = self._run_cli(
            [],
            env_extra={"AC_NODE_TOKEN_FILE": str(n4_file)},
            node_id="N4",
            store_name="env-file.sqlite3",
        )
        self.assertEqual(
            env_file.returncode,
            0,
            env_file.stdout + env_file.stderr,
        )
        self.assertNotIn(N4_TOKEN, env_file.stdout + env_file.stderr)
        self.assertEqual(
            sorted(node["nodeId"] for node in self.service.list_nodes("P9")),
            ["N3", "N4"],
        )

        # CLI --node-token wins over --node-token-file.
        precedence = self._run_cli(
            [
                "--node-token",
                N3_TOKEN,
                "--node-token-file",
                str(wrong_file),
            ],
            store_name="precedence.sqlite3",
        )
        self.assertEqual(
            precedence.returncode,
            0,
            precedence.stdout + precedence.stderr,
        )

        missing = self._run_cli(
            ["--node-token-file", str(self.root / "missing.token")],
            node_id="N5",
            store_name="missing.sqlite3",
        )
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("--node-token-file", missing.stderr)
        self.assertNotIn(
            "N5",
            [node["nodeId"] for node in self.service.list_nodes("P9")],
        )

        wrong = self._run_cli(
            ["--node-token-file", str(wrong_file)],
            store_name="wrong.sqlite3",
        )
        self.assertNotEqual(wrong.returncode, 0)
        self.assertIn("403", wrong.stderr)
        self.assertNotIn(N4_TOKEN, wrong.stdout + wrong.stderr)


if __name__ == "__main__":
    unittest.main()
