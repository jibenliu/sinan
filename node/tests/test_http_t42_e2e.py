import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from clients.web.server import create_web_server
from node.adapters.codex import CodexAppServerClient, CodexHarnessAdapter
from node.adapters.sync import CoordinatorHttpClient
from node.core.application.context import manifest_digest
from node.core.application.runtime import NodeRuntime
from node.core.application.verifier import load_assertion_pack
from node.export_result import export_accepted_result
from node.storage.sqlite.store import LocalNodeStore
from node.tests.test_codex_harness import FAKE_SERVER
from node.workspace import LocalWorkspaceManager
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import make_service, p2_request


class HttpT42EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.repo / "a.txt").write_text("one", encoding="utf-8")
        for relative in (
            "web/index.html",
            "ac/timeline_query.py",
            "platform_app.py",
            "ac/store.py",
            "ac/engine.py",
        ):
            path = self.repo / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"baseline {relative}", encoding="utf-8")
        observation = {
            "expected": {
                "executionOrder": [1, 4, 6, 9, 11, 14],
                "auditOrder": [2, 3, 6],
                "failed": [11],
                "approvalAuditOrder": [6],
                "noApprovalTasks": ["F8"],
                "authorizedTaskIds": ["F7"],
                "unauthorizedTaskIds": [],
                "crossTaskCursorRejected": True,
                "crossTaskLeak": False,
                "callAssociations": [
                    {
                        "callRef": 4,
                        "resultRef": 6,
                        "status": "returned",
                    },
                    {
                        "callRef": 9,
                        "resultRef": 11,
                        "status": "failed",
                    },
                ],
                "orphanResultCount": 0,
                "pendingCallCount": 0,
                "page1": [1, 4],
                "page2": [6, 9],
                "page3": [11, 14],
                "page4": [15],
                "snapshotWithoutNewEvent": [1, 4, 6, 9, 11, 14],
                "refreshedIncludesNewEvent": True,
                "emptyTaskState": "EMPTY",
                "unknownTimeLabel": "UNKNOWN",
                "unknownToolLabel": "UNKNOWN",
                "preservesRelativeNumbers": True,
                "readOnlyUnchanged": True,
                "writeRequestCount": 0,
                "tableSchemaUnchanged": True,
                "regressionFailures": 0,
                "narrowScreenUsable": True,
                "detailNavigationUsable": True,
                "filterAndEmptyStateUsable": True,
            }
        }
        evidence = self.repo / "evidence" / "t42-observation.json"
        evidence.parent.mkdir()
        evidence.write_text(json.dumps(observation), encoding="utf-8")
        self.fake_server = self.root / "fake_codex.py"
        self.fake_server.write_text(FAKE_SERVER, encoding="utf-8")

        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.local_store = LocalNodeStore(self.root / "node.db")
        self.addCleanup(self.local_store.close)
        self.workspace_manager = LocalWorkspaceManager(self.root / "workspaces")

        self.server = create_server(
            CoordinatorApp(self.service),
            host="127.0.0.1",
            port=0,
        )
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.server_thread = threading.Thread(
            target=self.server.serve_forever,
            daemon=True,
        )
        self.server_thread.start()
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"
        self.user = CoordinatorHttpClient(self.base_url)
        self.node_http = CoordinatorHttpClient(
            self.base_url,
            node_id="N3",
        )

        self.codex_client = CodexAppServerClient(
            [sys.executable, "-u", str(self.fake_server)],
            cwd=self.temporary.name,
        )
        self.adapter = CodexHarnessAdapter(
            self.codex_client,
            thread_store=self.local_store,
            turn_timeout=5,
        )
        self.addCleanup(self.adapter.close)
        self.runtime = NodeRuntime(
            node_id="N3",
            capability_ref="K1",
            coordinator=self.node_http,
            store=self.local_store,
            workspace_manager=self.workspace_manager,
            workspace_source=str(self.repo),
            harness=self.adapter,
            clock=self.clock.now,
            project_id="P9",
            harness_name="codex",
            capabilities=[
                {
                    "action": "write",
                    "mode": "MANAGED_WRITE",
                    "modes": ["MANAGED_WRITE", "IMPLEMENT"],
                },
                {"action": "read", "mode": "READ_ONLY"},
            ],
        )

    def test_heartbeat_self_registers_node_before_task_creation(self):
        self.assertEqual(
            self.user.list_tasks(project_id="P9")["items"],
            [],
        )
        self.runtime.heartbeat()
        directory = self.user.list_nodes(
            "P9",
            harness="codex",
            required_mode="MANAGED_WRITE",
        )
        nodes = directory["nodes"]
        self.assertEqual([node["nodeId"] for node in nodes], ["N3"])
        self.assertEqual(nodes[0]["capabilityRef"], "K1")
        self.assertEqual(nodes[0]["environment"]["harness"], "codex")

    def test_http_t42_main_path_reaches_done(self):
        self._complete_t42()

    def test_web_proxy_through_correction_acceptance_and_export(self):
        """Drive user requests through Web, leaving the node on its own port."""
        web = create_web_server(self.base_url, host="127.0.0.1", port=0)
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.user = CoordinatorHttpClient(f"http://127.0.0.1:{web.server_port}/api")

        app = self.server.app
        with patch.object(app, "handle", wraps=app.handle) as recorded:
            self._complete_t42()
            exported = export_accepted_result(
                task_id="task-1",
                run_id=None,
                store_path=self.root / "node.db",
                workspace_root=self.root / "workspaces",
                out_path=self.root / "export",
                source_path=self.repo,
                coordinator=self.base_url,
                node_id="N3",
                node_token=None,
            )
        self.assertTrue(exported["ok"])
        self.assertEqual(exported["task"]["phase"], "DONE")
        writes = []
        for call in recorded.call_args_list:
            method, path, headers, body = call.args
            if method == "GET":
                continue
            request = json.loads(body)
            headers = {k.lower(): v for k, v in headers.items()}
            key = headers["idempotency-key"]
            user = path == "/v1/tasks" or path.endswith("/decisions")
            if user:
                self.assertEqual(headers["x-actor"], "actor:U7")
            else:
                self.assertEqual(headers["x-node-id"], "N3")
            if path.endswith("/context-manifests"):
                # The isolated workspace has a fresh ID on each run.
                digest = manifest_digest(request["manifest"])
                self.assertEqual(key, f"manifest:run-1:{request['commandId']}:{digest}")
                key = request["commandId"]
            if path.endswith("/bundles"):
                self.assertEqual(len(request["assertionResults"]), 33)
            outcome = request.get("choice") or request.get("status")
            writes.append((method, path, key, outcome))

        self.assertEqual(len(recorded.call_args_list), 32)
        self.assertEqual(writes, [
            ("POST", "/v1/tasks", "mobile-draft-81", None),
            ("PUT", "/v1/nodes/N3/heartbeat", "heartbeat:N3:0", None),
            ("POST", "/v1/commands/cmd-1/claim", "claim:cmd-1:N3", None),
            ("POST", "/v1/runs/run-1/context-manifests", "cmd-1", None),
            ("POST", "/v1/commands/cmd-1/receipts", "receipt:cmd-1:run-1:1:cmd-1:1:APPLIED", "APPLIED"),
            ("POST", "/v1/runs/run-1/events", "node:N3:run-1:0", None),
            ("POST", "/v1/runs/run-1/approvals", "approval-open-1", None),
            ("POST", "/v1/approvals/approval-1/decisions", "decision-1", "CORRECT"),
            ("PUT", "/v1/nodes/N3/heartbeat", "heartbeat:N3:1", None),
            ("POST", "/v1/commands/cmd-2/claim", "claim:cmd-2:N3", None),
            ("POST", "/v1/commands/cmd-2/consume", "node:N3:cmd-2:consume", None),
            ("POST", "/v1/runs/run-1/context-manifests", "cmd-2", None),
            ("POST", "/v1/commands/cmd-2/receipts", "receipt:cmd-2:run-1:1:cmd-2:1:APPLIED", "APPLIED"),
            ("POST", "/v1/runs/run-1/events", "node:N3:run-1:1", None),
            ("POST", "/v1/runs/run-1/bundles", "e2-1", None),
            ("POST", "/v1/approvals/approval-2/decisions", "final-decision-1", "ACCEPT"),
        ])
        expected = {
            "tasks": 1, "runs": 1, "commands": 2, "approvals": 2,
            "approval_decisions": 2, "run_events": 2, "outbox": 23,
            "evidence_bundles": 1, "context_manifests": 2,
        }
        for table, count in expected.items():
            with self.subTest(table=table):
                row = self.store.query_one(f"SELECT COUNT(*) AS n FROM {table}")
                self.assertEqual(row["n"], count)

    def _complete_t42(self):
        request = p2_request()
        created = self.user.create_task(
            request,
            actor="actor:U7",
            idempotency_key="mobile-draft-81",
        )
        self.assertEqual(created["taskId"], "task-1")
        self.assertEqual(created["commandId"], "cmd-1")

        first = self.runtime.tick()
        self.assertEqual(first["claimed"], ["cmd-1"])
        self.assertEqual(first["executed"], ["cmd-1"])
        task = self.user.get_task("task-1")
        self.assertEqual(task["phase"], "RUNNING")
        self.assertEqual(task["rev"], "3")

        # HOLD is a platform-local policy transition; later this should have
        # its own policy-gate API.
        self.service.hold_task("task-1", expected_rev=3)
        approval = self.runtime.request_approval(
            expected_task_rev=4,
            goal_version="1",
            plan_ref="S1",
            decision_ref="D1",
            original_action_digest="sha256:call-X1",
            replacement_plan_digest="sha256:kfix",
            expires_at="2026-12-22T09:15:00Z",
            idempotency_key="approval-open-1",
        )
        self.assertEqual(approval["state"], "PENDING")
        decision = self.user.decide_approval(
            approval["approvalId"],
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="decision-1",
        )
        self.assertEqual(decision["taskPhase"], "CORRECTING")

        second = self.runtime.tick()
        self.assertEqual(second["claimed"], ["cmd-2"])
        self.assertEqual(second["executed"], ["cmd-2"])
        task = self.user.get_task("task-1")
        self.assertEqual(task["phase"], "RUNNING")
        self.assertEqual(task["rev"], "7")

        pack_root = Path(__file__).resolve().parents[2] / "quality/fixtures/t42/acceptance"
        assertion_specs = []
        for name in (
            "ac01-access.json",
            "ac02-order.json",
            "ac03-calls.json",
            "ac04-filter.json",
            "ac05-pagination.json",
            "ac06-old-data.json",
            "ac07-read-only.json",
            "ac08-scope.json",
            "ac09-delivery.json",
        ):
            assertion_specs.extend(
                load_assertion_pack(pack_root / name)
            )
        verified = self.runtime.verify_and_submit_bundle(
            assertions=assertion_specs,
            plan_ref="S1",
            bundle_ref="B1",
            artifact_ref="artifact:W1",
            idempotency_key="e2-1",
        )
        self.assertTrue(verified["report"]["allPass"])
        self.assertTrue(verified["bundle"]["acceptanceEligible"])
        self.assertEqual(verified["bundle"]["missingAssertionIds"], [])
        task = self.user.get_task("task-1")
        self.assertEqual(task["phase"], "AWAITING_ACCEPTANCE")
        self.assertEqual(task["rev"], "9")
        final_approval = self.user.get_approval(
            verified["bundle"]["approvalId"]
        )
        self.assertEqual(final_approval["kind"], "FINAL")
        final = self.user.decide_approval(
            verified["bundle"]["approvalId"],
            choice="ACCEPT",
            expected_task_rev=9,
            expected_approval_rev=1,
            bound_digest=final_approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="final-decision-1",
        )
        self.assertEqual(final["taskPhase"], "DONE")
        final_task = self.user.get_task("task-1")
        self.assertEqual(final_task["phase"], "DONE")
        self.assertEqual(final_task["rev"], "10")
