import shutil
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from node.adapters.claude import ClaudeCliClient, ClaudeCliHarnessAdapter
from node.core.ports.workspace import WorkspaceHandle


FAKE_SERVER = textwrap.dedent(
    """
    import json
    import sys

    counter = 0
    for line in sys.stdin:
        message = json.loads(line)
        if message.get("type") != "user":
            continue
        counter += 1
        text = message.get("message", {}).get("content", "")
        print(json.dumps({
            "type": "system",
            "subtype": "init",
            "session_id": "sess-test",
        }), flush=True)
        if "FORCE_FAIL" in text:
            subtype = "error_during_execution"
            is_error = True
            result = "failed"
        else:
            subtype = "success"
            is_error = False
            result = "ok"
        print(json.dumps({
            "type": "result",
            "subtype": subtype,
            "is_error": is_error,
            "result": result,
            "session_id": "sess-test",
            "uuid": f"msg-{counter}",
        }), flush=True)
    """
)


class ClaudeAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.server_script = self.root / "fake_claude.py"
        self.server_script.write_text(FAKE_SERVER, encoding="utf-8")
        self.workspace = WorkspaceHandle(
            workspace_id="ws-1",
            source_path=str(self.root),
            working_copy=str(self.root),
            base_ref=None,
            workspace_rev="W0",
            baseline_digest="sha256:x",
        )

    def adapter(self, instruction_provider=None):
        adapter = ClaudeCliHarnessAdapter(
            client_factory=lambda cwd: ClaudeCliClient(
                [sys.executable, "-u", str(self.server_script)],
                cwd=cwd,
                session_id="sess-1",
            ),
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

    def test_claude_command_uses_streaming_input_and_conservative_permissions(self):
        client = ClaudeCliClient(session_id="sess-1")
        self.assertIn("--input-format", client.command)
        self.assertIn("stream-json", client.command)
        self.assertIn("--output-format", client.command)
        self.assertIn("--permission-mode", client.command)
        self.assertIn("plan", client.command)
        self.assertIn("--permission-prompts", client.command)
        self.assertIn("none", client.command)
        self.assertIn("--session-id", client.command)

    def test_start_and_correct_reuse_streaming_process(self):
        adapter = self.adapter()
        first = adapter.execute(
            command=self.command("START_RUN"),
            claim=self.claim(),
            workspace=self.workspace,
        )
        self.assertEqual(first.status, "APPLIED")
        self.assertEqual(first.native_ref, "msg-1")
        first_client = adapter.client_for_run("run-1")
        self.assertIsNotNone(first_client)
        second = adapter.execute(
            command=self.command("CORRECT"),
            claim=self.claim(),
            workspace=self.workspace,
        )
        self.assertEqual(second.status, "APPLIED")
        self.assertEqual(second.native_ref, "msg-2")
        self.assertIs(adapter.client_for_run("run-1"), first_client)

    def test_failed_result_maps_to_rejected(self):
        adapter = self.adapter(
            lambda _command, _claim, _workspace: "FORCE_FAIL"
        )
        result = adapter.execute(
            command=self.command("START_RUN"),
            claim=self.claim(),
            workspace=self.workspace,
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertIn("failed", result.reason)

    def test_cancel_and_unknown_session_are_not_started(self):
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
            claim=self.claim("unknown-run"),
            workspace=self.workspace,
        )
        self.assertEqual(correct_without_start.status, "UNKNOWN")
        self.assertIn("session is not known", correct_without_start.reason)

    @unittest.skipUnless(shutil.which("claude"), "claude not installed")
    def test_real_claude_streaming_startup_without_model_turn(self):
        with ClaudeCliClient(
            cwd=self.temporary.name,
            permission_mode="plan",
            no_session_persistence=True,
        ) as client:
            self.assertTrue(client.is_running())
            message = client.wait_for_message(
                lambda item: item.get("type") == "system",
                timeout=5,
            )
            self.assertEqual(message["type"], "system")
