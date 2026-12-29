"""Codex turn/interrupt protocol and adapter safety tests.

Uses a local fake app-server speaking the installed Codex JSON-RPC protocol
(`turn/interrupt` params `{threadId, turnId}`; no real model call).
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

from node.adapters.codex import CodexAppServerClient, CodexHarnessAdapter
from node.core.ports.harness import (
    harness_has_active_turn,
    harness_supports_native_cancel,
    interrupt_harness_turn,
)
from node.core.ports.workspace import WorkspaceHandle


FAKE_SERVER = textwrap.dedent(
    """
    import json
    import sys

    mode = sys.argv[1] if len(sys.argv) > 1 else "immediate"
    log_path = sys.argv[2] if len(sys.argv) > 2 else None
    thread_counter = 0
    turn_counter = 0
    active = None

    def send(message):
        print(json.dumps(message), flush=True)

    def log(method, params, request_id):
        if log_path:
            with open(log_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps({
                    "method": method,
                    "params": params,
                    "id": request_id,
                }) + "\\n")

    for line in sys.stdin:
        message = json.loads(line)
        method = message.get("method")
        request_id = message.get("id")
        params = message.get("params") or {}
        log(method, params, request_id)
        if method == "initialize":
            send({
                "id": request_id,
                "result": {
                    "userAgent": "fake-agent",
                    "codexHome": "/tmp",
                    "platformFamily": "unix",
                    "platformOs": "macos",
                },
            })
        elif method == "initialized":
            pass
        elif method == "thread/start":
            thread_counter += 1
            send({
                "id": request_id,
                "result": {"thread": {"id": f"thr-{thread_counter}"}},
            })
        elif method == "turn/start":
            turn_counter += 1
            turn_id = f"turn-{turn_counter}"
            thread_id = params.get("threadId")
            active = (thread_id, turn_id)
            send({
                "id": request_id,
                "result": {
                    "turn": {
                        "id": turn_id,
                        "items": [],
                        "status": "inProgress",
                    }
                },
            })
            if mode == "immediate":
                send({
                    "method": "turn/completed",
                    "params": {
                        "threadId": thread_id,
                        "turn": {
                            "id": turn_id,
                            "items": [],
                            "status": "completed",
                        },
                    },
                })
                active = None
        elif method == "turn/interrupt":
            send({"id": request_id, "result": {}})
            if active is not None:
                thread_id, turn_id = active
                status = (
                    "completed"
                    if mode == "block_then_complete"
                    else "interrupted"
                )
                send({
                    "method": "turn/completed",
                    "params": {
                        "threadId": thread_id,
                        "turn": {
                            "id": turn_id,
                            "items": [],
                            "status": status,
                        },
                    },
                })
                active = None
        else:
            send({
                "id": request_id,
                "error": {"code": -32601, "message": "unsupported"},
            })
    """
)


class CodexCancelProtocolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.server_script = self.root / "fake_codex_server.py"
        self.server_script.write_text(FAKE_SERVER, encoding="utf-8")
        self.log_path = self.root / "protocol.log"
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

    def _adapter(self, mode: str) -> CodexHarnessAdapter:
        client = CodexAppServerClient(
            [
                sys.executable,
                "-u",
                str(self.server_script),
                mode,
                str(self.log_path),
            ],
            cwd=self.temporary.name,
        )
        adapter = CodexHarnessAdapter(client, turn_timeout=5)
        self.addCleanup(adapter.close)
        return adapter

    def _start_turn_thread(
        self,
        adapter: CodexHarnessAdapter,
    ) -> tuple[threading.Thread, dict]:
        outcome: dict = {}

        def run() -> None:
            outcome["result"] = adapter.execute(
                command={"commandId": "cmd-1", "kind": "START_RUN"},
                claim={"runId": "run-1", "taskId": "task-1"},
                workspace=self.workspace,
            )

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread, outcome

    def test_interrupt_current_turn_sends_turn_interrupt_with_active_ids(self) -> None:
        adapter = self._adapter("block")
        self.assertTrue(adapter.supports_native_cancel())
        self.assertTrue(harness_supports_native_cancel(adapter))
        self.assertFalse(adapter.has_active_turn())
        self.assertFalse(adapter.interrupt_current_turn())

        thread, outcome = self._start_turn_thread(adapter)
        deadline = time.monotonic() + 3
        while not adapter.has_active_turn() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(adapter.has_active_turn())
        self.assertTrue(harness_has_active_turn(adapter))
        self.assertTrue(adapter.interrupt_current_turn())
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        result = outcome["result"]
        self.assertEqual(result.status, "REJECTED")
        self.assertNotEqual(result.status, "APPLIED")
        self.assertIn("interrupted", str(result.reason))
        self.assertEqual(result.native_ref, "turn-1")
        self.assertFalse(adapter.has_active_turn())
        self.assertFalse(adapter.interrupt_current_turn())

        interrupts = [
            entry for entry in self._log() if entry["method"] == "turn/interrupt"
        ]
        self.assertEqual(len(interrupts), 1)
        self.assertEqual(
            interrupts[0]["params"],
            {"threadId": "thr-1", "turnId": "turn-1"},
        )

    def test_interrupt_before_turn_ids_then_after_starts(self) -> None:
        adapter = self._adapter("block")
        self.assertFalse(interrupt_harness_turn(adapter))
        thread, outcome = self._start_turn_thread(adapter)
        deadline = time.monotonic() + 3
        while not adapter.has_active_turn() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(adapter.cancel_current_turn())
        thread.join(timeout=5)
        self.assertEqual(outcome["result"].status, "REJECTED")
        self.assertEqual(
            [
                entry
                for entry in self._log()
                if entry["method"] == "turn/interrupt"
            ][0]["params"],
            {"threadId": "thr-1", "turnId": "turn-1"},
        )

    def test_interrupted_turn_is_rejected_even_if_completion_races(self) -> None:
        adapter = self._adapter("block_then_complete")
        thread, outcome = self._start_turn_thread(adapter)
        deadline = time.monotonic() + 3
        while not adapter.has_active_turn() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(adapter.interrupt_current_turn())
        thread.join(timeout=5)
        result = outcome["result"]
        self.assertEqual(result.status, "REJECTED")
        self.assertNotEqual(result.status, "APPLIED")
        self.assertIn("interrupted", str(result.reason))

    def test_no_active_turn_and_immediate_turn_are_safe(self) -> None:
        adapter = self._adapter("immediate")
        self.assertFalse(adapter.interrupt_current_turn())
        result = adapter.execute(
            command={"commandId": "cmd-1", "kind": "START_RUN"},
            claim={"runId": "run-1", "taskId": "task-1"},
            workspace=self.workspace,
        )
        self.assertEqual(result.status, "APPLIED")
        self.assertFalse(adapter.has_active_turn())
        self.assertFalse(adapter.interrupt_current_turn())
        self.assertFalse(adapter.interrupt_current_turn())
        interrupts = [
            entry for entry in self._log() if entry["method"] == "turn/interrupt"
        ]
        self.assertEqual(interrupts, [])

    def test_client_interrupt_turn_request_shape_and_validation(self) -> None:
        client = CodexAppServerClient(
            [
                sys.executable,
                "-u",
                str(self.server_script),
                "immediate",
                str(self.log_path),
            ],
            cwd=self.temporary.name,
        )
        self.addCleanup(client.close)
        client.initialize()
        thread = client.start_thread({"cwd": self.temporary.name})
        thread_id = thread["thread"]["id"]
        turn = client.start_turn(thread_id, "hello")
        turn_id = turn["turn"]["id"]
        client.wait_for_notification("turn/completed", timeout=2)
        result = client.interrupt_turn(thread_id, turn_id)
        self.assertEqual(result, {})
        interrupts = [
            entry for entry in self._log() if entry["method"] == "turn/interrupt"
        ]
        self.assertEqual(len(interrupts), 1)
        self.assertEqual(
            interrupts[0]["params"],
            {"threadId": thread_id, "turnId": turn_id},
        )
        with self.assertRaises(ValueError):
            client.interrupt_turn("", turn_id)
        with self.assertRaises(ValueError):
            client.interrupt_turn(thread_id, "")


if __name__ == "__main__":
    unittest.main()
