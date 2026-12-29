"""Codex turn/steer protocol and adapter safety tests.

Uses a local fake app-server speaking the installed Codex JSON-RPC protocol
(`turn/steer` params `{threadId, expectedTurnId, input:[{type:"text",text}]}`,
response `{turnId}`); no real model call.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from node.adapters.claude import ClaudeCliHarnessAdapter
from node.adapters.codex import CodexAppServerClient, CodexHarnessAdapter
from node.core.ports.harness import (
    STEER_APPLIED,
    STEER_ERROR,
    STEER_STALE,
    STEER_UNSUPPORTED,
    ActiveTurnInfo,
    SteerResult,
    harness_active_turn_info,
    harness_supports_native_steer,
    steer_harness_turn,
)
from node.core.ports.workspace import WorkspaceHandle

REAL_MODEL_ENABLED = os.environ.get("AC_RUN_REAL_MODEL") == "1"

FAKE_SERVER = textwrap.dedent(
    """
    import json
    import sys
    import threading
    import time

    mode = sys.argv[1] if len(sys.argv) > 1 else "block_steer"
    log_path = sys.argv[2] if len(sys.argv) > 2 else None
    thread_counter = 0
    turn_counter = 0
    active = None
    write_lock = threading.Lock()

    def send(message):
        with write_lock:
            print(json.dumps(message), flush=True)

    def log(method, params, request_id):
        if log_path:
            with write_lock:
                with open(log_path, "a", encoding="utf-8") as handle:
                    handle.write(json.dumps({
                        "method": method,
                        "params": params,
                        "id": request_id,
                    }) + "\\n")

    def complete(status):
        global active
        if active is None:
            return
        thread_id, turn_id = active
        active = None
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

    def delayed_steer(request_id, expected):
        time.sleep(0.35)
        send({"id": request_id, "result": {"turnId": expected}})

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
                complete("completed")
        elif method == "turn/steer":
            expected = params.get("expectedTurnId")
            thread_id = params.get("threadId")
            if mode == "steer_mismatch":
                send({
                    "id": request_id,
                    "error": {
                        "code": -32600,
                        "message": "expectedTurnId does not match active turn",
                    },
                })
            elif mode == "steer_unsupported":
                send({
                    "id": request_id,
                    "error": {
                        "code": -32601,
                        "message": "Method not found: turn/steer",
                    },
                })
            elif mode == "steer_error":
                send({
                    "id": request_id,
                    "error": {"code": -32000, "message": "internal failure"},
                })
            elif mode == "steer_bad_response":
                send({"id": request_id, "result": {}})
            elif mode == "steer_wrong_turn":
                send({"id": request_id, "result": {"turnId": "turn-other"}})
            elif mode == "steer_delayed":
                threading.Thread(
                    target=delayed_steer,
                    args=(request_id, expected),
                    daemon=True,
                ).start()
            else:
                send({"id": request_id, "result": {"turnId": expected}})
                if mode == "block_steer_then_complete":
                    complete("completed")
        elif method == "turn/interrupt":
            send({"id": request_id, "result": {}})
            status = (
                "completed"
                if mode == "block_then_complete"
                else "interrupted"
            )
            complete(status)
        else:
            send({
                "id": request_id,
                "error": {"code": -32601, "message": "unsupported"},
            })
    """
)


class CodexSteerProtocolTests(unittest.TestCase):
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
        self.now = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)

    def _log(self) -> list[dict]:
        if not self.log_path.exists():
            return []
        return [
            json.loads(line)
            for line in self.log_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def _adapter(
        self,
        mode: str,
        *,
        clock=None,
    ) -> CodexHarnessAdapter:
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
        adapter = CodexHarnessAdapter(
            client,
            turn_timeout=5,
            clock=clock,
        )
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

    def _wait_active(self, adapter: CodexHarnessAdapter) -> None:
        deadline = time.monotonic() + 3
        while not adapter.has_active_turn() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(adapter.has_active_turn())

    def _join(self, thread: threading.Thread) -> None:
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive(), "turn thread did not finish")

    def test_client_steer_turn_shape_and_validation(self) -> None:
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
        thread_id = client.start_thread({"cwd": self.temporary.name})[
            "thread"
        ]["id"]
        turn_id = client.start_turn(thread_id, "hello")["turn"]["id"]
        client.wait_for_notification("turn/completed", timeout=2)

        result = client.steer_turn(thread_id, turn_id, "focus on tests")
        self.assertEqual(result, {"turnId": turn_id})
        steers = [
            entry for entry in self._log() if entry["method"] == "turn/steer"
        ]
        self.assertEqual(len(steers), 1)
        self.assertEqual(
            steers[0]["params"],
            {
                "threadId": thread_id,
                "expectedTurnId": turn_id,
                "input": [{"type": "text", "text": "focus on tests"}],
            },
        )
        with self.assertRaises(ValueError):
            client.steer_turn("", turn_id, "focus")
        with self.assertRaises(ValueError):
            client.steer_turn(thread_id, "", "focus")
        with self.assertRaises(ValueError):
            client.steer_turn(thread_id, turn_id, "   ")

    def test_adapter_exposes_active_turn_and_delivers_steer_once(self) -> None:
        adapter = self._adapter("block_steer_then_complete", clock=lambda: self.now)
        self.assertTrue(adapter.supports_native_steer())
        self.assertTrue(harness_supports_native_steer(adapter))
        self.assertIsNone(adapter.active_turn_info())
        stale = adapter.steer_current_turn("too early")
        self.assertEqual(stale.status, STEER_STALE)

        thread, outcome = self._start_turn_thread(adapter)
        self._wait_active(adapter)
        info = adapter.active_turn_info()
        self.assertIsNotNone(info)
        self.assertEqual(info.turn_id, "turn-1")
        self.assertEqual(info.started_at, "2026-12-23T09:00:00Z")
        self.assertEqual(info.thread_id, "thr-1")
        self.assertEqual(adapter.active_turn_id(), "turn-1")
        self.assertEqual(
            adapter.active_turn_started_at(),
            "2026-12-23T09:00:00Z",
        )
        self.assertEqual(
            harness_active_turn_info(adapter).turn_id,
            "turn-1",
        )

        steer = adapter.steer_current_turn("  focus on tests  ")
        self.assertEqual(steer.status, STEER_APPLIED)
        self.assertEqual(steer.turn_id, "turn-1")
        self._join(thread)
        self.assertEqual(outcome["result"].status, "APPLIED")
        self.assertEqual(outcome["result"].native_ref, "turn-1")
        self.assertIsNone(adapter.active_turn_info())
        self.assertIsNone(adapter.active_turn_id())
        self.assertIsNone(adapter.active_turn_started_at())

        steers = [
            entry for entry in self._log() if entry["method"] == "turn/steer"
        ]
        self.assertEqual(len(steers), 1)
        self.assertEqual(
            steers[0]["params"],
            {
                "threadId": "thr-1",
                "expectedTurnId": "turn-1",
                "input": [{"type": "text", "text": "focus on tests"}],
            },
        )
        # Steer never carries sandbox/approval/permission fields.
        self.assertEqual(
            set(steers[0]["params"]),
            {"threadId", "expectedTurnId", "input"},
        )
        self.assertFalse(adapter.steer_current_turn("late").status == STEER_APPLIED)

    def test_steer_stale_unsupported_and_error_mappings(self) -> None:
        cases = [
            ("steer_mismatch", STEER_STALE),
            ("steer_unsupported", STEER_UNSUPPORTED),
            ("steer_error", STEER_ERROR),
            ("steer_bad_response", STEER_ERROR),
            ("steer_wrong_turn", STEER_STALE),
        ]
        for mode, expected in cases:
            with self.subTest(mode=mode):
                self.log_path.unlink(missing_ok=True)
                adapter = self._adapter(mode)
                thread, outcome = self._start_turn_thread(adapter)
                self._wait_active(adapter)
                result = adapter.steer_current_turn("please focus")
                self.assertEqual(result.status, expected)
                self.assertNotEqual(result.status, STEER_APPLIED)
                self.assertTrue(adapter.interrupt_current_turn())
                self._join(thread)
                self.assertEqual(outcome["result"].status, "REJECTED")
                steers = [
                    entry
                    for entry in self._log()
                    if entry["method"] == "turn/steer"
                ]
                self.assertEqual(len(steers), 1)
                self.assertEqual(
                    steers[0]["params"]["expectedTurnId"],
                    "turn-1",
                )

    def test_no_active_turn_is_safe_without_rpc(self) -> None:
        adapter = self._adapter("immediate")
        result = adapter.steer_current_turn("nothing active")
        self.assertEqual(result.status, STEER_STALE)
        self.assertFalse(adapter.steer_current_turn("").status == STEER_APPLIED)
        thread, outcome = self._start_turn_thread(adapter)
        self._join(thread)
        self.assertEqual(outcome["result"].status, "APPLIED")
        late = adapter.steer_current_turn("after completion")
        self.assertEqual(late.status, STEER_STALE)
        self.assertEqual(
            [
                entry
                for entry in self._log()
                if entry["method"] == "turn/steer"
            ],
            [],
        )

    def test_interrupted_turn_never_accepts_steer(self) -> None:
        adapter = self._adapter("block_steer")
        thread, outcome = self._start_turn_thread(adapter)
        self._wait_active(adapter)
        self.assertTrue(adapter.interrupt_current_turn())
        result = adapter.steer_current_turn("stale during interrupt")
        self.assertEqual(result.status, STEER_STALE)
        self._join(thread)
        self.assertEqual(outcome["result"].status, "REJECTED")
        self.assertEqual(
            [
                entry
                for entry in self._log()
                if entry["method"] == "turn/steer"
            ],
            [],
        )

    def test_interrupt_during_inflight_steer_is_stale(self) -> None:
        adapter = self._adapter("steer_delayed")
        thread, outcome = self._start_turn_thread(adapter)
        self._wait_active(adapter)
        result_box: dict = {}

        def steer() -> None:
            result_box["result"] = adapter.steer_current_turn("racing steer")

        steer_thread = threading.Thread(target=steer, daemon=True)
        steer_thread.start()
        time.sleep(0.05)
        self.assertTrue(adapter.interrupt_current_turn())
        steer_thread.join(timeout=5)
        self.assertFalse(steer_thread.is_alive())
        self._join(thread)
        self.assertEqual(outcome["result"].status, "REJECTED")
        result = result_box["result"]
        self.assertEqual(result.status, STEER_STALE)
        self.assertNotEqual(result.status, STEER_APPLIED)
        steers = [
            entry for entry in self._log() if entry["method"] == "turn/steer"
        ]
        self.assertEqual(len(steers), 1)

    def test_helper_normalizes_fake_steer_results(self) -> None:
        class FakeSteerHarness:
            def __init__(self, value):
                self.value = value

            def supports_native_steer(self):
                return True

            def active_turn_info(self):
                return ActiveTurnInfo(
                    turn_id="turn-7",
                    started_at="2026-12-23T09:00:00Z",
                )

            def steer_current_turn(self, instruction):
                return self.value

        self.assertEqual(
            steer_harness_turn(
                FakeSteerHarness({"status": "APPLIED", "turnId": "turn-7"}),
                "focus",
            ).status,
            STEER_APPLIED,
        )
        self.assertEqual(
            steer_harness_turn(
                FakeSteerHarness(SteerResult(status=STEER_STALE)),
                "focus",
            ).status,
            STEER_STALE,
        )
        self.assertEqual(
            steer_harness_turn(
                FakeSteerHarness(True),
                "focus",
            ).turn_id,
            "turn-7",
        )
        self.assertEqual(
            steer_harness_turn(FakeSteerHarness(None), "focus").status,
            STEER_ERROR,
        )

    def test_claude_adapter_declares_no_native_steer(self) -> None:
        adapter = ClaudeCliHarnessAdapter()
        self.assertFalse(adapter.supports_native_steer())
        self.assertFalse(harness_supports_native_steer(adapter))
        result = steer_harness_turn(adapter, "focus")
        self.assertEqual(result.status, STEER_UNSUPPORTED)

    @unittest.skipUnless(
        REAL_MODEL_ENABLED and shutil.which("codex"),
        "real Codex steer test: set AC_RUN_REAL_MODEL=1 with codex installed",
    )
    def test_real_codex_turn_steer_accepted_on_active_turn(self) -> None:
        prompt = (
            "Write a detailed 1200-word essay explaining the history of the "
            "printing press, from its invention to its social effects in "
            "early modern Europe. Do not use any tools and do not create or "
            "modify any files."
        )
        steer_text = (
            "Change of plan: stop the essay immediately and reply with "
            "exactly: STEER_ACCEPTED_OK"
        )
        with CodexAppServerClient(
            cwd=self.temporary.name,
            timeout=30,
        ) as client:
            client.initialize()
            thread = client.start_thread(
                {
                    "cwd": self.temporary.name,
                    "approvalPolicy": "never",
                    "sandbox": "read-only",
                    "ephemeral": True,
                }
            )
            thread_id = thread["thread"]["id"]
            turn = client.start_turn(
                thread_id,
                prompt,
                cwd=self.temporary.name,
                approval_policy="never",
            )
            turn_id = turn["turn"]["id"]
            client.wait_for_notification(
                "turn/started",
                timeout=20,
                predicate=lambda item: (
                    item.get("params", {}).get("threadId") == thread_id
                ),
            )
            response = client.steer_turn(thread_id, turn_id, steer_text)
            self.assertEqual(response, {"turnId": turn_id})
            completed = client.wait_for_notification(
                "turn/completed",
                timeout=120,
                predicate=lambda item: (
                    item.get("params", {}).get("threadId") == thread_id
                    and item.get("params", {}).get("turn", {}).get("id")
                    == turn_id
                ),
            )
            self.assertEqual(
                completed["params"]["turn"]["status"],
                "completed",
            )


if __name__ == "__main__":
    unittest.main()
