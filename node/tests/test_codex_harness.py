import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from node.adapters.codex import CodexAppServerClient, CodexHarnessAdapter
from node.core.application.runtime import NodeRuntime
from node.core.ports.workspace import WorkspaceHandle
from node.storage.sqlite.store import LocalNodeStore
from node.tests.test_node_runtime import ServiceCoordinator
from node.workspace import LocalWorkspaceManager
from services.coordinator.tests.helpers import create_task, make_service


FAKE_SERVER = textwrap.dedent(
    """
    import json
    import sys

    thread_prefix = sys.argv[1] if len(sys.argv) > 1 else "thr"
    thread_counter = 0
    turn_counter = 0

    for line in sys.stdin:
        message = json.loads(line)
        method = message.get("method")
        request_id = message.get("id")
        params = message.get("params") or {}
        if method == "initialize":
            print(json.dumps({
                "id": request_id,
                "result": {
                    "userAgent": "fake-agent",
                    "codexHome": "/tmp",
                    "platformFamily": "unix",
                    "platformOs": "macos",
                },
            }), flush=True)
        elif method == "initialized":
            pass
        elif method == "thread/start":
            thread_counter += 1
            print(json.dumps({
                "id": request_id,
                "result": {"thread": {"id": f"{thread_prefix}-{thread_counter}"}},
            }), flush=True)
        elif method == "turn/start":
            turn_counter += 1
            turn_id = f"turn-{turn_counter}"
            text = " ".join(
                item.get("text", "")
                for item in params.get("input", [])
                if isinstance(item, dict)
            )
            if "FORCE_FAIL" in text:
                status = "failed"
                error = {"message": "boom"}
            elif "FORCE_INTERRUPT" in text:
                status = "interrupted"
                error = None
            else:
                status = "completed"
                error = None
            turn = {"id": turn_id, "items": [], "status": status}
            if error is not None:
                turn["error"] = error
            print(json.dumps({
                "id": request_id,
                "result": {"turn": {"id": turn_id, "items": [], "status": "inProgress"}},
            }), flush=True)
            print(json.dumps({
                "method": "turn/completed",
                "params": {"threadId": params.get("threadId"), "turn": turn},
            }), flush=True)
    """
)


class CodexHarnessAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.server_script = self.root / "fake_codex_server.py"
        self.server_script.write_text(FAKE_SERVER, encoding="utf-8")
        self.workspace = WorkspaceHandle(
            workspace_id="ws-1",
            source_path=str(self.root),
            working_copy=str(self.root),
            base_ref=None,
            workspace_rev="W0",
            baseline_digest="sha256:x",
        )

    def adapter(
        self,
        instruction_provider=None,
        *,
        thread_store=None,
        server_arg=None,
    ):
        command = [sys.executable, "-u", str(self.server_script)]
        if server_arg is not None:
            command.append(server_arg)
        client = CodexAppServerClient(
            command,
            cwd=self.temporary.name,
        )
        adapter = CodexHarnessAdapter(
            client,
            thread_store=thread_store,
            instruction_provider=instruction_provider,
            turn_timeout=5,
        )
        self.addCleanup(adapter.close)
        return adapter

    @staticmethod
    def command(kind):
        return {"commandId": f"cmd-{kind}", "kind": kind}

    @staticmethod
    def claim(run_id="run-1"):
        return {"runId": run_id, "taskId": "task-1"}

    def test_start_run_and_correct_reuse_thread(self):
        adapter = self.adapter()
        first = adapter.execute(
            command=self.command("START_RUN"),
            claim=self.claim(),
            workspace=self.workspace,
        )
        self.assertEqual(first.status, "APPLIED")
        self.assertEqual(first.native_ref, "turn-1")
        second = adapter.execute(
            command=self.command("CORRECT"),
            claim=self.claim(),
            workspace=self.workspace,
        )
        self.assertEqual(second.status, "APPLIED")
        self.assertEqual(second.native_ref, "turn-2")
        self.assertEqual(adapter._threads["run-1"], "thr-1")

    def test_failed_and_interrupted_turns_map_to_rejected(self):
        adapter = self.adapter(lambda _command, _claim, _workspace: "FORCE_FAIL")
        failed = adapter.execute(
            command=self.command("START_RUN"),
            claim=self.claim(),
            workspace=self.workspace,
        )
        self.assertEqual(failed.status, "REJECTED")
        self.assertIn("boom", failed.reason)

        interrupted = self.adapter(
            lambda _command, _claim, _workspace: "FORCE_INTERRUPT"
        )
        result = interrupted.execute(
            command=self.command("START_RUN"),
            claim=self.claim("run-2"),
            workspace=self.workspace,
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertIn("interrupted", result.reason)

    def test_cancel_and_unknown_thread_are_not_started(self):
        adapter = self.adapter()
        cancel = adapter.execute(
            command=self.command("CANCEL_RUN"),
            claim=self.claim(),
            workspace=self.workspace,
        )
        self.assertEqual(cancel.status, "UNKNOWN")
        self.assertIn("concurrent", cancel.reason)

        correct_without_start = adapter.execute(
            command=self.command("CORRECT"),
            claim=self.claim("missing-thread"),
            workspace=self.workspace,
        )
        self.assertEqual(correct_without_start.status, "UNKNOWN")
        self.assertIn("thread is not known", correct_without_start.reason)

    def test_thread_mapping_survives_adapter_restart_via_store(self):
        local_store = LocalNodeStore(":memory:")
        self.addCleanup(local_store.close)
        first_adapter = self.adapter(thread_store=local_store)
        first = first_adapter.execute(
            command=self.command("START_RUN"),
            claim=self.claim(),
            workspace=self.workspace,
        )
        self.assertEqual(first.status, "APPLIED")
        self.assertEqual(local_store.get_thread("run-1"), "thr-1")
        first_adapter.close()

        second_adapter = self.adapter(
            thread_store=local_store,
            server_arg="second",
        )
        self.assertEqual(second_adapter.thread_id_for_run("run-1"), "thr-1")
        second = second_adapter.execute(
            command=self.command("CORRECT"),
            claim=self.claim(),
            workspace=self.workspace,
        )
        self.assertEqual(second.status, "APPLIED")
        self.assertEqual(second_adapter.thread_id_for_run("run-1"), "thr-1")

    def test_node_runtime_start_and_correct_through_codex_adapter(self):
        repo = self.root / "repo"
        repo.mkdir()
        (repo / "a.txt").write_text("one", encoding="utf-8")
        workspace_manager = LocalWorkspaceManager(self.root / "workspaces")
        coordinator_store, service, clock = make_service()
        self.addCleanup(coordinator_store.close)
        local_store = LocalNodeStore(":memory:")
        self.addCleanup(local_store.close)
        adapter = self.adapter()
        runtime = NodeRuntime(
            node_id="N3",
            capability_ref="K1",
            coordinator=ServiceCoordinator(service),
            store=local_store,
            workspace_manager=workspace_manager,
            workspace_source=str(repo),
            harness=adapter,
            clock=clock.now,
        )
        created = create_task(service)
        first = runtime.tick()
        self.assertEqual(first["claimed"], ["cmd-1"])
        self.assertEqual(first["executed"], ["cmd-1"])
        self.assertEqual(service.get_task(created.task_id)["phase"], "RUNNING")
        self.assertEqual(adapter._threads["run-1"], "thr-1")

        service.hold_task(created.task_id, expected_rev=3)
        approval = runtime.request_approval(
            expected_task_rev=4,
            goal_version="1",
            plan_ref="S1",
            decision_ref="D1",
            original_action_digest="sha256:call-X1",
            replacement_plan_digest="sha256:kfix",
            expires_at="2026-12-22T09:15:00Z",
            idempotency_key="approval-open-1",
        )
        service.decide_approval(
            approval_id=approval["approvalId"],
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="decision-1",
        )
        second = runtime.tick()
        self.assertEqual(second["claimed"], ["cmd-2"])
        self.assertEqual(second["executed"], ["cmd-2"])
        self.assertEqual(service.get_task(created.task_id)["phase"], "RUNNING")
        self.assertEqual(service.get_task(created.task_id)["rev"], "7")
        self.assertEqual(adapter._threads["run-1"], "thr-1")
