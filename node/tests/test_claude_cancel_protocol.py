"""Claude CLI SIGINT cancellation protocol and adapter tests.

Uses a local fake streaming CLI script; no real model call.
"""

from __future__ import annotations

import json
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path

from node.adapters.claude import ClaudeCliClient, ClaudeCliHarnessAdapter
from node.adapters.claude.client import ClaudeInterrupted
from node.core.ports.harness import (
    harness_has_active_turn,
    harness_supports_native_cancel,
    interrupt_harness_turn,
)
from node.core.ports.workspace import WorkspaceHandle


FAKE_CLI = textwrap.dedent(
    """
    import json
    import signal
    import sys
    import time

    mode = sys.argv[1] if len(sys.argv) > 1 else "error"
    log_path = sys.argv[2] if len(sys.argv) > 2 else None
    interrupted = False

    def log(entry):
        if log_path:
            with open(log_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry) + "\\n")

    def on_sigint(signum, frame):
        global interrupted
        interrupted = True
        log({"event": "signal", "signal": int(signum)})

    signal.signal(signal.SIGINT, on_sigint)

    def send(message):
        print(json.dumps(message), flush=True)

    for line in sys.stdin:
        message = json.loads(line)
        if message.get("type") != "user":
            continue
        text = message.get("message", {}).get("content", "")
        send({
            "type": "system",
            "subtype": "init",
            "session_id": "sess-cancel",
        })
        if "BLOCK" in text:
            while not interrupted:
                time.sleep(0.01)
            if mode == "silent":
                sys.exit(130)
            if mode == "success":
                send({
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "result": "ok",
                    "session_id": "sess-cancel",
                    "uuid": "msg-success-after-sigint",
                })
                break
            else:
                send({
                    "type": "result",
                    "subtype": "error_during_execution",
                    "is_error": True,
                    "result": "interrupted",
                    "session_id": "sess-cancel",
                    "uuid": "msg-error-after-sigint",
                })
                break
        else:
            send({
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": "ok",
                "session_id": "sess-cancel",
                "uuid": "msg-normal",
            })
    """
)


class ClaudeCancelProtocolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.cli_script = self.root / "fake_claude_cli.py"
        self.cli_script.write_text(FAKE_CLI, encoding="utf-8")
        self.log_path = self.root / "claude-cancel.log"
        self.workspace = WorkspaceHandle(
            workspace_id="ws-1",
            source_path=str(self.root),
            working_copy=str(self.root),
            base_ref=None,
            workspace_rev="W0",
            baseline_digest="sha256:x",
        )

    def _log(self) -> list[dict]:
        if not self.log_path.exists():
            return []
        return [
            json.loads(line)
            for line in self.log_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def _signals(self) -> list[dict]:
        return [
            entry for entry in self._log() if entry.get("event") == "signal"
        ]

    def _wait_signals(self, count: int = 1, timeout: float = 2.0) -> list[dict]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            signals = self._signals()
            if len(signals) >= count:
                return signals
            time.sleep(0.01)
        return self._signals()

    def _client(self, mode: str) -> ClaudeCliClient:
        client = ClaudeCliClient(
            [
                sys.executable,
                "-u",
                str(self.cli_script),
                mode,
                str(self.log_path),
            ],
            cwd=str(self.root),
            session_id=f"sess-{mode}",
            timeout=5,
        )
        self.addCleanup(client.close)
        return client

    def _adapter(self, mode: str) -> ClaudeCliHarnessAdapter:
        adapter = ClaudeCliHarnessAdapter(
            client_factory=lambda cwd: ClaudeCliClient(
                [
                    sys.executable,
                    "-u",
                    str(self.cli_script),
                    mode,
                    str(self.log_path),
                ],
                cwd=cwd,
                session_id=f"sess-{mode}",
                timeout=5,
            ),
            turn_timeout=5,
        )
        self.addCleanup(adapter.close)
        return adapter

    def _start_adapter_turn(
        self,
        adapter: ClaudeCliHarnessAdapter,
        *,
        run_id: str = "run-1",
        prompt: str = "BLOCK",
    ) -> tuple[threading.Thread, dict]:
        outcome: dict = {}

        def run() -> None:
            outcome["result"] = adapter.execute(
                command={"commandId": "cmd-1", "kind": "START_RUN"},
                claim={"runId": run_id, "taskId": "task-1"},
                workspace=self.workspace,
                prompt=prompt,
            )

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread, outcome

    def _wait_ready(self, adapter: ClaudeCliHarnessAdapter, run_id: str) -> None:
        deadline = time.monotonic() + 3
        client = None
        while time.monotonic() < deadline:
            client = adapter.client_for_run(run_id)
            if client is not None and client.is_running():
                break
            time.sleep(0.01)
        self.assertIsNotNone(client)
        client.wait_for_message(
            lambda message: message.get("type") == "system",
            timeout=3,
        )

    def test_client_interrupt_sends_sigint_and_wakes_waiter(self) -> None:
        client = self._client("silent")
        self.assertFalse(client.interrupt())
        client.send_user_message("BLOCK")
        client.wait_for_message(
            lambda message: message.get("type") == "system",
            timeout=3,
        )
        self.assertTrue(client.interrupt())
        started = time.monotonic()
        with self.assertRaises(ClaudeInterrupted):
            client.wait_for_result(timeout=5)
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertTrue(client.interrupt())
        self.assertEqual(len(self._wait_signals()), 1)

    def test_interrupt_is_idempotent_and_thread_safe(self) -> None:
        client = self._client("error")
        client.send_user_message("BLOCK")
        client.wait_for_message(
            lambda message: message.get("type") == "system",
            timeout=3,
        )
        results: list[bool] = []
        lock = threading.Lock()

        def call() -> None:
            value = client.interrupt()
            with lock:
                results.append(value)

        threads = [
            threading.Thread(target=call) for _ in range(4)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(results, [True, True, True, True])
        with self.assertRaises(ClaudeInterrupted):
            client.wait_for_result(timeout=5)
        self.assertEqual(len(self._wait_signals()), 1)

    def test_client_without_process_interrupt_is_safe(self) -> None:
        client = ClaudeCliClient(
            [sys.executable, "-u", str(self.cli_script)],
            cwd=str(self.root),
        )
        self.addCleanup(client.close)
        self.assertFalse(client.interrupt())
        self.assertFalse(client.interrupt_current_turn())
        self.assertFalse(client.interrupt())

    def test_adapter_interrupt_maps_to_rejected_not_applied(self) -> None:
        for mode in ("silent", "error", "success"):
            with self.subTest(mode=mode):
                self.log_path.unlink(missing_ok=True)
                adapter = self._adapter(mode)
                self.assertTrue(adapter.supports_native_cancel())
                self.assertTrue(harness_supports_native_cancel(adapter))
                self.assertFalse(adapter.has_active_turn())
                self.assertFalse(adapter.interrupt_current_turn())
                thread, outcome = self._start_adapter_turn(adapter)
                self._wait_ready(adapter, "run-1")
                self.assertTrue(adapter.has_active_turn())
                self.assertTrue(harness_has_active_turn(adapter))
                self.assertTrue(adapter.interrupt_current_turn())
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())
                result = outcome["result"]
                self.assertEqual(result.status, "REJECTED")
                self.assertNotEqual(result.status, "APPLIED")
                self.assertIn("interrupted", str(result.reason))
                self.assertFalse(adapter.has_active_turn())
                self.assertFalse(adapter.interrupt_current_turn())
                client = adapter.client_for_run("run-1")
                self.assertIsNotNone(client)
                deadline = time.monotonic() + 2
                while client.is_running() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertFalse(client.is_running())
                self.assertTrue(self._wait_signals())

    def test_normal_turn_and_no_active_turn_interrupt_are_safe(self) -> None:
        adapter = self._adapter("error")
        self.assertFalse(interrupt_harness_turn(adapter))
        result = adapter.execute(
            command={"commandId": "cmd-1", "kind": "START_RUN"},
            claim={"runId": "run-1", "taskId": "task-1"},
            workspace=self.workspace,
            prompt="hello",
        )
        self.assertEqual(result.status, "APPLIED")
        self.assertFalse(adapter.has_active_turn())
        self.assertFalse(adapter.interrupt_current_turn())
        self.assertFalse(adapter.interrupt_current_turn())
        self.assertEqual(self._signals(), [])


if __name__ == "__main__":
    unittest.main()
