"""Claude Code soft-steer capability tests (task-85).

Claude Code CLI 2.1.356 has no active-turn steer protocol: stdin user messages
carry no expected turn id and are queued by the CLI to run as a separate
follow-up turn after the active turn's result. These tests lock in the
UNSUPPORTED capability decision and prove the node never injects a STEER_RUN
instruction into the Claude session or a later turn.
"""

from __future__ import annotations

import io
import json
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from node.adapters.claude.client import ClaudeCliClient
from node.adapters.claude.harness import ClaudeCliHarnessAdapter
from node.adapters.sync import CoordinatorHttpClient
from node.core.application.runtime import steer_state_key
from node.core.application.verifier import AssertionSpec
from node.core.ports.harness import (
    STEER_UNSUPPORTED,
    SteerResult,
    harness_supports_native_steer,
    steer_harness_turn,
)
from node.runner import NodeRunner
from node.storage.sqlite.store import LocalNodeStore
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import (
    goal_with_acceptance_refs,
    make_service,
    p2_request,
)

NO_PROXY_OPENER = build_opener(ProxyHandler({}))


class BlockingFakeClaudeClient:
    """Fake ClaudeCliClient: one blocking turn, records every user message."""

    def __init__(self) -> None:
        self.session_id = "claude-session-1"
        self.sent: list[str] = []
        self.wait_calls = 0
        self.started = threading.Event()
        self.active = threading.Event()
        self.release = threading.Event()
        self._closed = threading.Event()

    def send_user_message(self, text: str) -> None:
        self.sent.append(text)
        self.started.set()

    def wait_for_result(self, *, timeout=None):
        self.wait_calls += 1
        self.active.set()
        deadline = time.monotonic() + 10
        while (
            not self.release.is_set()
            and not self._closed.is_set()
            and time.monotonic() < deadline
        ):
            time.sleep(0.005)
        if self._closed.is_set() and not self.release.is_set():
            raise RuntimeError("closed")
        return {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "uuid": f"claude-result-{self.wait_calls}",
            "session_id": self.session_id,
        }

    def interrupt(self) -> bool:
        self._closed.set()
        return True

    def ensure_stopped(self) -> None:
        return None

    def close(self) -> None:
        self._closed.set()


class ClaudeSteerCapabilityTests(unittest.TestCase):
    def test_claude_adapter_declares_no_native_steer_or_steer_method(self) -> None:
        adapter = ClaudeCliHarnessAdapter()
        self.assertFalse(adapter.supports_native_steer())
        self.assertFalse(harness_supports_native_steer(adapter))
        self.assertFalse(hasattr(adapter, "steer_current_turn"))
        self.assertFalse(hasattr(adapter, "steer_turn"))
        result = steer_harness_turn(adapter, "focus on the timeline query")
        self.assertIsInstance(result, SteerResult)
        self.assertEqual(result.status, STEER_UNSUPPORTED)
        self.assertIn("not supported", (result.reason or "").lower())
        self.assertIsNone(result.turn_id)
        self.assertFalse(adapter.has_active_turn())
        self.assertFalse(adapter.interrupt_current_turn())

    def test_claude_user_input_has_no_expected_turn_identity(self) -> None:
        session_id = str(uuid.uuid4())
        client = ClaudeCliClient(session_id=session_id)
        command = client.command
        self.assertIn("--input-format", command)
        self.assertIn("stream-json", command)
        self.assertIn("--output-format", command)
        # The node harness does not request replay/partial lifecycle frames;
        # even with them the CLI only reports queue/start of a later turn.
        self.assertNotIn("--replay-user-messages", command)
        self.assertNotIn("--include-partial-messages", command)
        self.assertNotIn("steer", " ".join(command).lower())

        captured = io.StringIO()
        client.start = lambda: None  # type: ignore[method-assign]
        client._process = SimpleNamespace(stdin=captured)  # type: ignore[assignment]
        client.send_user_message("instruction text")
        line = captured.getvalue().strip()
        payload = json.loads(line)
        self.assertEqual(payload["type"], "user")
        self.assertEqual(
            payload["message"],
            {"role": "user", "content": "instruction text"},
        )
        self.assertIsNone(payload["parent_tool_use_id"])
        self.assertEqual(payload["session_id"], session_id)
        self.assertEqual(
            set(payload),
            {"type", "message", "parent_tool_use_id", "session_id"},
        )
        for forbidden in (
            "expectedTurnId",
            "expected_turn_id",
            "turnId",
            "turn_id",
            "command_uuid",
            "queue",
        ):
            self.assertNotIn(forbidden, payload)

    def test_default_harness_client_command_has_no_steer_or_turn_target(self) -> None:
        adapter = ClaudeCliHarnessAdapter(permission_mode="acceptEdits")
        client = adapter._default_client("/tmp/example")
        self.assertNotIn("--replay-user-messages", client.command)
        self.assertNotIn("--include-partial-messages", client.command)
        self.assertFalse(hasattr(client, "steer"))
        self.assertFalse(hasattr(client, "steer_turn"))
        self.assertFalse(hasattr(client, "interrupt_turn"))


class ClaudeSteerRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        (self.repo / "web").mkdir(parents=True)
        (self.repo / "web" / "index.html").write_text(
            "baseline page\n",
            encoding="utf-8",
        )
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.local_store = LocalNodeStore(":memory:")
        self.addCleanup(self.local_store.close)
        self.server = create_server(
            CoordinatorApp(self.service),
            host="127.0.0.1",
            port=0,
        )
        self.server_thread = threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.05),
            daemon=True,
        )
        self.server_thread.start()
        self.addCleanup(self.server_thread.join, 5)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"
        self.user = CoordinatorHttpClient(self.base_url)
        self.node_client = CoordinatorHttpClient(
            self.base_url,
            node_id="N3",
        )
        payload = p2_request()
        payload["goal"] = goal_with_acceptance_refs("AC01")
        self.user.create_task(
            payload,
            actor="actor:U7",
            idempotency_key="claude-steer-task-create",
        )

    def _raw_post(self, path: str, body: dict, *, key: str) -> tuple[int, dict]:
        request = Request(
            self.base_url + path,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": key,
                "X-Actor": "actor:U7",
            },
            method="POST",
        )
        try:
            with NO_PROXY_OPENER.open(request, timeout=5) as response:
                return int(response.status), json.loads(response.read() or b"{}")
        except HTTPError as error:
            try:
                raw = error.read()
            finally:
                error.close()
            return int(error.code), json.loads(raw or b"{}")

    def _steer_command(self, command_id: str) -> dict:
        return self.service.get_command(command_id)

    def _wait_until(self, predicate, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.01)
        self.fail("condition was not reached in time")

    def test_active_steer_is_unsupported_and_never_injected_into_claude(self) -> None:
        client = BlockingFakeClaudeClient()
        factory_calls: list[str | None] = []

        def factory(cwd: str | None) -> BlockingFakeClaudeClient:
            factory_calls.append(cwd)
            return client

        harness = ClaudeCliHarnessAdapter(
            client_factory=factory,
            permission_mode="acceptEdits",
            turn_timeout=10.0,
        )
        self.assertFalse(harness.supports_native_steer())
        self.assertTrue(harness.supports_native_cancel())
        runner = NodeRunner(
            coordinator=self.node_client,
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
            harness_name="claude",
            cancel_poll_seconds=0.01,
        )
        self.addCleanup(runner.close)
        outcome: dict = {}

        def run() -> None:
            try:
                outcome["result"] = runner.step()
            except Exception as error:  # pragma: no cover - surfaced below
                outcome["error"] = error

        thread = threading.Thread(target=run, daemon=True)
        thread.start()

        def cleanup_step() -> None:
            client.close()
            thread.join(timeout=5)

        self.addCleanup(cleanup_step)
        self._wait_until(client.active.is_set, 5.0)
        self.assertTrue(harness.has_active_turn())
        task = self.service.get_task("task-1")
        lease = self.local_store.get_current_lease()
        self.assertEqual(lease["runId"], "run-1")
        body = {
            "expectedTaskRev": int(task["rev"]),
            "runId": lease["runId"],
            "epoch": int(lease["epoch"]),
            "kind": "STEER_RUN",
            "reason": "test claude steer unsupported",
            "instruction": "STEER_MUST_NOT_REACH_CLAUDE_42",
        }
        status, accepted = self._raw_post(
            "/v1/tasks/task-1/commands",
            body,
            key="claude-steer-unsupported",
        )
        self.assertEqual(status, 202)
        command_id = accepted["commandId"]
        self._wait_until(
            lambda: self.local_store.get_meta(
                steer_state_key(command_id),
                "",
            )
            != "",
            5.0,
        )
        state = json.loads(
            self.local_store.get_meta(steer_state_key(command_id), "{}")
        )
        self.assertEqual(state["status"], "UNSUPPORTED")
        self.assertEqual(state["source"], "watcher")

        client.release.set()
        thread.join(timeout=8)
        self.assertFalse(thread.is_alive(), "runner step did not finish")
        if "error" in outcome:
            raise outcome["error"]
        # Process the pending STEER_RUN receipt after the turn completes.
        runner.step()
        command = self._steer_command(command_id)
        self.assertEqual(command["status"], "UNSUPPORTED")
        self.assertEqual(command["nativeReceipt"]["status"], "UNSUPPORTED")
        self.assertIn("not supported", command["nativeReceipt"]["reason"].lower())

        # Only the managed START_RUN prompt reached the Claude session; the
        # steer instruction was never sent as a user message / follow-up turn.
        self.assertEqual(len(factory_calls), 1)
        self.assertEqual(len(client.sent), 1)
        self.assertNotIn(
            "STEER_MUST_NOT_REACH_CLAUDE_42",
            "\n".join(client.sent),
        )
        self.assertEqual(client.wait_calls, 1)
        self.assertEqual(harness.client_for_run("run-1"), client)
        self.assertFalse(harness.has_active_turn())
        final_task = self.service.get_task("task-1")
        self.assertEqual(final_task["phase"], "WAITING_DECISION")
        self.assertEqual(final_task["currentRunId"], "run-1")
        self.assertEqual(self.local_store.get_current_lease()["runId"], "run-1")


if __name__ == "__main__":
    unittest.main()
