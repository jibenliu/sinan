import os
import tempfile
import threading
import unittest
from pathlib import Path

from node.adapters.claude import ClaudeCliClient
from node.adapters.claude import ClaudeCliHarnessAdapter
from node.adapters.codex import CodexAppServerClient, CodexHarnessAdapter
from node.adapters.sync import CoordinatorHttpClient
from node.core.application.verifier import load_assertion_pack
from node.core.ports.workspace import WorkspaceHandle
from node.runner import NodeRunner, build_instruction_provider
from node.storage.sqlite.store import LocalNodeStore
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import (
    create_task,
    goal_with_acceptance_refs,
    make_service,
)


REAL_MODEL_ENABLED = os.environ.get("AC_RUN_REAL_MODEL") == "1"
REAL_MODEL_REASON = (
    "set AC_RUN_REAL_MODEL=1 to run opt-in real model integration tests"
)


@unittest.skipUnless(REAL_MODEL_ENABLED, REAL_MODEL_REASON)
class RealHarnessIntegrationTests(unittest.TestCase):
    def test_real_codex_turn_under_isolated_read_only_thread(self):
        with tempfile.TemporaryDirectory() as temporary:
            with CodexAppServerClient(cwd=temporary) as client:
                client.initialize()
                thread = client.start_thread(
                    {
                        "ephemeral": True,
                        "cwd": temporary,
                        "sandbox": "read-only",
                        "approvalPolicy": "never",
                    }
                )
                thread_id = thread["thread"]["id"]
                turn = client.start_turn(
                    thread_id,
                    "Reply with exactly OK. Do not read or write files.",
                    cwd=temporary,
                    approval_policy="never",
                )
                turn_id = turn["turn"]["id"]
                completed = client.wait_for_notification(
                    "turn/completed",
                    timeout=180,
                    predicate=lambda item: (
                        item.get("params", {}).get("threadId") == thread_id
                        and item.get("params", {}).get("turn", {}).get("id")
                        == turn_id
                    ),
                )
                self.assertEqual(
                    completed["params"]["turn"].get("status"),
                    "completed",
                )

    def test_real_claude_turn_in_plan_mode(self):
        with tempfile.TemporaryDirectory() as temporary:
            with ClaudeCliClient(
                cwd=temporary,
                timeout=180,
                permission_mode="plan",
                no_session_persistence=True,
            ) as client:
                client.send_user_message(
                    "Reply with exactly OK. Do not read or write files."
                )
                result = client.wait_for_result(timeout=180)
                self.assertFalse(result.get("is_error"))
                self.assertEqual(result.get("subtype"), "success")

    def test_real_codex_harness_adapter_turn(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = WorkspaceHandle(
                workspace_id="ws-real",
                source_path=temporary,
                working_copy=temporary,
                base_ref=None,
                workspace_rev="W1",
                baseline_digest="sha256:0",
            )
            with CodexAppServerClient(cwd=temporary) as client:
                adapter = CodexHarnessAdapter(
                    client,
                    thread_params={"ephemeral": True},
                    approval_policy="never",
                    sandbox="read-only",
                    turn_timeout=180,
                    instruction_provider=lambda *_: (
                        "Reply with exactly OK. Do not read or write files."
                    ),
                )
                self.addCleanup(adapter.close)
                result = adapter.execute(
                    command={
                        "commandId": "cmd-real",
                        "kind": "START_RUN",
                    },
                    claim={"runId": "run-real", "taskId": "task-real"},
                    workspace=workspace,
                )
                self.assertEqual(result.status, "APPLIED")
                self.assertTrue(result.native_ref)

    def test_real_claude_harness_adapter_turn(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = WorkspaceHandle(
                workspace_id="ws-real",
                source_path=temporary,
                working_copy=temporary,
                base_ref=None,
                workspace_rev="W1",
                baseline_digest="sha256:0",
            )
            adapter = ClaudeCliHarnessAdapter(
                client_factory=lambda cwd: ClaudeCliClient(
                    cwd=cwd,
                    timeout=180,
                    permission_mode="plan",
                    no_session_persistence=True,
                ),
                permission_mode="plan",
                turn_timeout=180,
                instruction_provider=lambda *_: (
                    "Reply with exactly OK. Do not read or write files."
                ),
            )
            self.addCleanup(adapter.close)
            result = adapter.execute(
                command={
                    "commandId": "cmd-real",
                    "kind": "START_RUN",
                },
                claim={"runId": "run-real", "taskId": "task-real"},
                workspace=workspace,
            )
            self.assertEqual(result.status, "APPLIED")
            self.assertTrue(result.native_ref)

    def _exercise_real_runner_flow(self, build_adapter, harness_name):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            (repo / "web").mkdir(parents=True)
            (repo / "web" / "index.html").write_text(
                "<html><body>Replace me</body></html>",
                encoding="utf-8",
            )
            store, service, clock = make_service()
            self.addCleanup(store.close)
            local_store = LocalNodeStore(":memory:")
            self.addCleanup(local_store.close)
            server = create_server(
                CoordinatorApp(service),
                host="127.0.0.1",
                port=0,
            )
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            thread = threading.Thread(
                target=server.serve_forever,
                daemon=True,
            )
            thread.start()
            host, port = server.server_address[:2]
            base_url = f"http://{host}:{port}"
            node_client = CoordinatorHttpClient(
                base_url,
                node_id="N3",
            )
            adapter = build_adapter(root, node_client)
            runner = NodeRunner(
                coordinator=node_client,
                node_id="N3",
                capability_ref="K1",
                workspace_source=str(repo),
                workspace_root=str(root / "workspaces"),
                store=local_store,
                harness=adapter,
                assertion_specs=load_assertion_pack(
                    Path(__file__).resolve().parents[2]
                    / "examples"
                    / "demo"
                    / "ac01.json"
                ),
                clock=clock.now,
                poll_seconds=0,
                project_id="P9",
                harness_name=harness_name,
            )
            self.addCleanup(runner.close)
            goal = goal_with_acceptance_refs("AC01")
            goal["instructionRef"] = (
                "Create or replace web/index.html with a minimal page "
                "containing the text: Hello from AgentConsistency. "
                "Only modify web/index.html."
            )
            goal["allow"] = [goal["allow"][0]]
            goal["deny"] = []
            create_task(service, goal=goal)

            runner.step()
            task = service.get_task("task-1")
            self.assertEqual(task["phase"], "WAITING_DECISION")
            correction = task["approvals"][0]
            service.decide_approval(
                approval_id=correction["approvalId"],
                choice="CORRECT",
                expected_task_rev=int(correction["taskRev"]),
                expected_approval_rev=int(correction["approvalRev"]),
                bound_digest=correction["boundDigest"],
                actor="actor:U7",
                idempotency_key="real-runner-correction",
            )
            runner.step()
            task = service.get_task("task-1")
            self.assertEqual(task["phase"], "AWAITING_ACCEPTANCE")
            final_approval = next(
                approval
                for approval in task["approvals"]
                if approval["kind"] == "FINAL"
            )
            service.decide_approval(
                approval_id=final_approval["approvalId"],
                choice="ACCEPT",
                expected_task_rev=int(final_approval["taskRev"]),
                expected_approval_rev=int(final_approval["approvalRev"]),
                bound_digest=final_approval["boundDigest"],
                actor="actor:U7",
                idempotency_key="real-runner-final",
            )
            self.assertEqual(service.get_task("task-1")["phase"], "DONE")

    def test_real_codex_runner_completes_browser_flow(self):
        self._exercise_real_runner_flow(
            lambda root, node_client: CodexHarnessAdapter(
                CodexAppServerClient(cwd=str(root)),
                instruction_provider=build_instruction_provider(
                    node_client
                ),
                approval_policy="never",
                sandbox="workspace-write",
                turn_timeout=180,
            ),
            "codex",
        )

    def test_real_claude_runner_completes_browser_flow(self):
        self._exercise_real_runner_flow(
            lambda root, node_client: ClaudeCliHarnessAdapter(
                instruction_provider=build_instruction_provider(
                    node_client
                ),
                permission_mode="acceptEdits",
                turn_timeout=180,
                extra_args=["--no-session-persistence"],
            ),
            "claude",
        )
