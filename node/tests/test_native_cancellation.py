"""Native turn cancellation E2E tests (real coordinator + real runner).

A fake blocking native-capable harness stands in for Codex/Claude so the
watcher/interrupt/control-receipt races are deterministic and require no model
call. Unsupported generic harnesses keep the explicit UNSUPPORTED path.
"""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path

from node.adapters.sync import CoordinatorHttpClient
from node.core.application.verifier import AssertionSpec
from node.core.ports.harness import HarnessGuardProfile, HarnessResult
from node.runner import NodeRunner
from node.storage.sqlite.store import LocalNodeStore
from node.tests.test_runner import FakeHarness
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import (
    create_task,
    goal_with_acceptance_refs,
    make_service,
)


class NativeCancelHarness:
    """Blocking fake harness with native interrupt capability."""

    def __init__(
        self,
        *,
        block_calls: set[int] | None = None,
        return_applied_after_interrupt: bool = False,
        gate_active: bool = False,
        expose_active_check: bool = True,
    ) -> None:
        self.block_calls = set(block_calls or set())
        self.return_applied_after_interrupt = return_applied_after_interrupt
        self.gate_active = gate_active
        self.calls: list[str] = []
        self.interrupt_calls = 0
        self.interrupt_true = 0
        self.turn_started = threading.Event()
        self.turn_active = threading.Event()
        self.gate = threading.Event()
        self._interrupted = threading.Event()
        self._closed = threading.Event()
        self._lock = threading.Lock()
        self._active = False
        if not expose_active_check:
            self.has_active_turn = None  # type: ignore[assignment]

    def guard_profile(self) -> HarnessGuardProfile:
        return HarnessGuardProfile(
            harness="codex",
            write_mode="workspace-write",
            write_capable=True,
            supported=True,
            native_policy="native cancel test fake",
        )

    def supports_native_cancel(self) -> bool:
        return True

    def has_active_turn(self) -> bool:
        with self._lock:
            return self._active

    def interrupt_current_turn(self) -> bool:
        self.interrupt_calls += 1
        with self._lock:
            if not self._active:
                return False
            self._active_interrupted = True
        self.interrupt_true += 1
        self._interrupted.set()
        return True

    def execute(self, *, command, claim, workspace, prompt=None):
        self.calls.append(str(command.get("kind") or ""))
        call_index = len(self.calls)
        if call_index not in self.block_calls:
            return HarnessResult(
                status="APPLIED",
                native_ref=f"turn-{call_index}",
                observed_at="2026-12-23T09:00:00Z",
            )
        self._interrupted.clear()
        self.turn_started.set()
        if self.gate_active:
            self.gate.wait(timeout=5)
        with self._lock:
            self._active = True
            self._active_interrupted = False
        self.turn_active.set()
        while not self._interrupted.is_set() and not self._closed.is_set():
            time.sleep(0.005)
        with self._lock:
            self._active = False
            interrupted = self._active_interrupted
        if interrupted and not self.return_applied_after_interrupt:
            return HarnessResult(
                status="REJECTED",
                native_ref=f"turn-{call_index}",
                reason="turn interrupted",
                observed_at="2026-12-23T09:00:00Z",
            )
        if interrupted and self.return_applied_after_interrupt:
            return HarnessResult(
                status="APPLIED",
                native_ref=f"turn-{call_index}",
                observed_at="2026-12-23T09:00:00Z",
            )
        return HarnessResult(
            status="REJECTED",
            native_ref=f"turn-{call_index}",
            reason="harness closed",
            observed_at="2026-12-23T09:00:00Z",
        )

    def close(self) -> None:
        self._closed.set()


class NativeCancellationE2ETests(unittest.TestCase):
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
        self.node_http = CoordinatorHttpClient(
            self.base_url,
            node_id="N3",
        )
        self.created = create_task(
            self.service,
            goal=goal_with_acceptance_refs("AC01"),
        )

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _runner(self, harness) -> NodeRunner:
        runner = NodeRunner(
            coordinator=self.node_http,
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
            cancel_poll_seconds=0.01,
        )
        self.addCleanup(runner.close)
        return runner

    def _events(self, event_type: str) -> list[dict]:
        return [
            event
            for event in self.local_store.events()
            if event["eventType"] == event_type
        ]

    def _p4_request(self, kind: str, key: str) -> dict:
        task = self.service.get_task("task-1")
        lease = self.local_store.get_current_lease()
        self.assertTrue(lease)
        return self.user.request_command(
            "task-1",
            expected_task_rev=int(task["rev"]),
            run_id=str(lease["runId"]),
            epoch=int(lease["epoch"]),
            kind=kind,
            reason=f"test {kind.lower()}",
            actor="actor:U7",
            idempotency_key=key,
        )

    def _start_step(self, runner: NodeRunner) -> tuple[threading.Thread, dict]:
        outcome: dict = {}

        def run() -> None:
            try:
                outcome["result"] = runner.step()
            except Exception as error:  # pragma: no cover - surfaced below
                outcome["error"] = error

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self._latest_step = (thread, outcome)

        def cleanup_step() -> None:
            close = getattr(runner.harness, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
            thread.join(timeout=5)

        self.addCleanup(cleanup_step)
        return thread, outcome

    def _join_step(self, thread: threading.Thread, outcome: dict) -> dict:
        thread.join(timeout=8)
        self.assertFalse(thread.is_alive(), "runner step did not finish")
        if "error" in outcome:
            raise outcome["error"]
        return outcome["result"]

    def _wait_step_flag(
        self,
        event: threading.Event,
        timeout: float,
        message: str,
    ) -> None:
        """Wait for a harness event while surfacing any step-thread error.

        Without this, a runner step that dies before reaching the harness
        (for example on a store error) would only show up as a 4-second
        timeout waiting for ``turn_active``/``turn_started``.
        """
        thread, outcome = getattr(self, "_latest_step", (None, {}))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if event.wait(0.02):
                return
            if thread is not None and not thread.is_alive():
                error = outcome.get("error")
                if error is not None:
                    raise error
                self.fail(f"{message}; step outcome: {outcome!r}")
        error = outcome.get("error") if outcome else None
        if error is not None:
            raise error
        self.fail(message)

    def _wait_active(self, harness: NativeCancelHarness, timeout: float = 4.0):
        self._wait_step_flag(
            harness.turn_active,
            timeout,
            "fake harness turn did not become active",
        )

    def _decide_correct(self) -> dict:
        task = self.service.get_task("task-1")
        approval = next(
            item
            for item in task["approvals"]
            if item["kind"] == "CORRECTION"
            and item["state"] == "PENDING"
            and item["runId"] == "run-1"
        )
        return self.user.decide_approval(
            approval_id=approval["approvalId"],
            choice="CORRECT",
            expected_task_rev=int(approval["taskRev"]),
            expected_approval_rev=int(approval["approvalRev"]),
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="native-correct-1",
        )

    def _command_rows(self) -> list[dict]:
        return self.store.query_all(
            "SELECT * FROM commands WHERE task_id = 'task-1' ORDER BY rowid ASC"
        )

    def _run_rows(self) -> list[dict]:
        return self.store.query_all(
            "SELECT * FROM runs WHERE task_id = 'task-1' ORDER BY rowid ASC"
        )

    # ------------------------------------------------------------------
    # active turn cancellation
    # ------------------------------------------------------------------
    def test_request_stop_cancels_in_flight_start_run_turn(self) -> None:
        harness = NativeCancelHarness(block_calls={1})
        runner = self._runner(harness)
        thread, outcome = self._start_step(runner)
        self._wait_active(harness)

        stop = self._p4_request("REQUEST_STOP", "native-stop-start")
        self.assertEqual(stop["phase"], "STOPPING")
        result = self._join_step(thread, outcome)
        self.assertEqual(result["tick"]["claimed"], ["cmd-1"])
        self.assertEqual(result["tick"]["executed"], ["cmd-1"])

        self.assertEqual(harness.calls, ["START_RUN"])
        self.assertGreaterEqual(harness.interrupt_true, 1)
        command = self.service.get_command("cmd-1")
        self.assertEqual(command["status"], "REJECTED")
        self.assertNotEqual(command["status"], "APPLIED")
        self.assertIn("interrupted", command["nativeReceipt"]["reason"])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(task["approvals"], [])
        self.assertEqual(self.local_store.get_current_lease()["runId"], "run-1")
        events = [event["eventType"] for event in self.local_store.events()]
        self.assertIn("NativeTurnInterruptSignalled", events)
        self.assertIn("NativeTurnInterrupted", events)
        self.assertIn("ContextManifestPublished", events)
        self.assertIn("ExecutionGuardPassed", events)
        self.assertEqual(self._events("ContextManifestPublishFailed"), [])
        self.assertEqual(
            self.service.list_context_manifests("task-1")["items"][0]["runId"],
            "run-1",
        )

        control = runner.step()
        self.assertEqual(control["actions"], [])
        self.assertEqual(control["tick"]["claimed"], [stop["commandId"]])
        control_command = self.service.get_command(stop["commandId"])
        self.assertEqual(control_command["status"], "APPLIED")
        self.assertIn(
            "native turn cancellation applied",
            control_command["nativeReceipt"]["reason"],
        )
        task_after = self.service.get_task("task-1")
        self.assertEqual(task_after["phase"], "CANCELLED")
        self.assertEqual(task_after["approvals"], [])
        self.assertEqual(self.local_store.get_current_lease(), {})
        runs = self._run_rows()
        self.assertEqual([run["run_id"] for run in runs], ["run-1"])
        self.assertEqual(runs[0]["state"], "CLOSED")
        events_after = [event["eventType"] for event in self.local_store.events()]
        self.assertIn("ControlCommandApplied", events_after)
        self.assertIn("ControlLeaseReleased", events_after)
        commands = self._command_rows()
        self.assertEqual(
            [(row["kind"], row["status"]) for row in commands],
            [("START_RUN", "REJECTED"), ("REQUEST_STOP", "APPLIED")],
        )
        self.assertEqual(
            self.service.get_command(stop["commandId"])["status"],
            "APPLIED",
        )

    def test_cancel_run_cancels_in_flight_correct_turn(self) -> None:
        harness = NativeCancelHarness(block_calls={2})
        runner = self._runner(harness)
        first = runner.step()
        self.assertEqual(first["tick"]["claimed"], ["cmd-1"])
        self.assertEqual(self.harness_phase(), "WAITING_DECISION")
        self.assertEqual(self._run_rows()[0]["state"], "ACTIVE")

        self._decide_correct()
        self.assertEqual(self.harness_phase(), "CORRECTING")
        thread, outcome = self._start_step(runner)
        self._wait_active(harness)
        cancel = self._p4_request("CANCEL_RUN", "native-cancel-correct")
        self.assertEqual(cancel["phase"], "STOPPING")
        result = self._join_step(thread, outcome)
        self.assertEqual(result["tick"]["claimed"], ["cmd-2"])
        self.assertEqual(result["tick"]["executed"], ["cmd-2"])
        self.assertEqual(harness.calls, ["START_RUN", "CORRECT"])
        self.assertGreaterEqual(harness.interrupt_true, 1)

        correct = self.service.get_command("cmd-2")
        self.assertEqual(correct["status"], "REJECTED")
        self.assertNotEqual(correct["status"], "APPLIED")
        self.assertIn("interrupted", correct["nativeReceipt"]["reason"])
        row = self.store.query_one(
            "SELECT * FROM commands WHERE command_id = 'cmd-2'"
        )
        self.assertIsNotNone(row["approval_id"])
        self.assertIsNotNone(row["consumption_id"])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(
            self.local_store.get_current_lease()["runId"],
            "run-1",
        )
        manifests = self.service.list_context_manifests("task-1")["items"]
        self.assertEqual(
            [(item["runId"], item["commandId"]) for item in manifests],
            [("run-1", "cmd-1"), ("run-1", "cmd-2")],
        )
        self.assertEqual(len(self._events("ExecutionGuardPassed")), 2)

        control = runner.step()
        self.assertEqual(control["tick"]["claimed"], [cancel["commandId"]])
        self.assertEqual(
            self.service.get_command(cancel["commandId"])["status"],
            "APPLIED",
        )
        self.assertEqual(self.service.get_task("task-1")["phase"], "CANCELLED")
        self.assertEqual(self._run_rows()[0]["state"], "CLOSED")
        self.assertEqual(self.local_store.get_current_lease(), {})
        commands = self._command_rows()
        self.assertEqual(
            [(row["kind"], row["status"]) for row in commands],
            [
                ("START_RUN", "APPLIED"),
                ("CORRECT", "REJECTED"),
                ("CANCEL_RUN", "APPLIED"),
            ],
        )

    def harness_phase(self) -> str:
        return self.service.get_task("task-1")["phase"]

    # ------------------------------------------------------------------
    # idle / unsupported / races
    # ------------------------------------------------------------------
    def test_idle_native_cancel_applies_closes_run_and_keeps_original_turn(
        self,
    ) -> None:
        harness = NativeCancelHarness()
        runner = self._runner(harness)
        runner.step()
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["approvals"][0]["state"], "PENDING")

        stop = self._p4_request("REQUEST_STOP", "native-idle-stop")
        self.assertEqual(stop["phase"], "STOPPING")
        result = runner.step()
        self.assertEqual(result["tick"]["claimed"], [stop["commandId"]])
        self.assertEqual(result["tick"]["executed"], [])
        self.assertEqual(result["actions"], [])
        command = self.service.get_command(stop["commandId"])
        self.assertEqual(command["status"], "APPLIED")
        self.assertIn(
            "native turn cancellation applied",
            command["nativeReceipt"]["reason"],
        )
        self.assertEqual(self.service.get_task("task-1")["phase"], "CANCELLED")
        self.assertEqual(self._run_rows()[0]["state"], "CLOSED")
        self.assertEqual(self.local_store.get_current_lease(), {})
        self.assertEqual(harness.calls, ["START_RUN"])
        self.assertEqual(harness.interrupt_calls, 0)
        self.assertEqual(self.service.get_command("cmd-1")["status"], "APPLIED")
        events = [event["eventType"] for event in self.local_store.events()]
        self.assertIn("ControlCommandApplied", events)
        self.assertIn("ControlLeaseReleased", events)

    def test_unsupported_harness_keeps_stopping_and_lease(self) -> None:
        harness = FakeHarness()
        runner = self._runner(harness)
        runner.step()
        self.assertEqual(self.service.get_task("task-1")["phase"], "WAITING_DECISION")
        lease = self.local_store.get_current_lease()
        stop = self._p4_request("REQUEST_STOP", "unsupported-idle-stop")
        self.assertEqual(stop["phase"], "STOPPING")
        result = runner.step()
        self.assertEqual(result["tick"]["claimed"], [stop["commandId"]])
        self.assertEqual(result["tick"]["executed"], [])
        command = self.service.get_command(stop["commandId"])
        self.assertEqual(command["status"], "UNSUPPORTED")
        self.assertEqual(
            command["nativeReceipt"]["reason"],
            "native turn cancellation is not supported",
        )
        self.assertEqual(self.service.get_task("task-1")["phase"], "STOPPING")
        self.assertEqual(self._run_rows()[0]["state"], "STOP_REQUESTED")
        self.assertEqual(
            self.local_store.get_current_lease()["runId"],
            lease["runId"],
        )
        self.assertEqual(harness.kinds, ["START_RUN"])

    def test_control_arriving_before_active_turn_ids_is_retried(self) -> None:
        harness = NativeCancelHarness(
            block_calls={1},
            gate_active=True,
            expose_active_check=False,
        )
        runner = self._runner(harness)
        thread, outcome = self._start_step(runner)
        self._wait_step_flag(
            harness.turn_started,
            4,
            "fake harness turn did not start",
        )
        cursor_before = self.local_store.get_last_cursor()
        # Control arrives while the harness is starting and has no active turn
        # ids yet; the watcher must poll and retry without claiming it.
        stop = self._p4_request("REQUEST_STOP", "native-before-ids")
        self.assertEqual(stop["phase"], "STOPPING")
        deadline = time.monotonic() + 3
        while harness.interrupt_calls < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertGreaterEqual(harness.interrupt_calls, 1)
        self.assertEqual(harness.interrupt_true, 0)
        self.assertEqual(self.local_store.pending_commands(), [])
        self.assertEqual(
            self.local_store.get_last_cursor(),
            cursor_before,
        )
        self.assertEqual(
            self.service.get_command(stop["commandId"])["status"],
            "PENDING",
        )
        self.assertEqual(
            self.service.get_task("task-1")["phase"],
            "STOPPING",
        )
        harness.gate.set()
        self._wait_active(harness)
        result = self._join_step(thread, outcome)
        self.assertEqual(result["tick"]["claimed"], ["cmd-1"])
        self.assertEqual(harness.interrupt_true, 1)
        self.assertGreaterEqual(harness.interrupt_calls, 2)
        rejected = self.service.get_command("cmd-1")
        self.assertEqual(rejected["status"], "REJECTED")
        self.assertIn(
            "interrupted",
            rejected["nativeReceipt"]["reason"],
        )

        control = runner.step()
        self.assertEqual(control["tick"]["claimed"], [stop["commandId"]])
        self.assertEqual(
            self.service.get_command(stop["commandId"])["status"],
            "APPLIED",
        )
        self.assertEqual(self.service.get_task("task-1")["phase"], "CANCELLED")
        self.assertEqual(self._run_rows()[0]["state"], "CLOSED")
        self.assertEqual(self.local_store.get_current_lease(), {})

    def test_interrupt_signalled_but_harness_returns_applied_is_not_applied(
        self,
    ) -> None:
        harness = NativeCancelHarness(
            block_calls={1},
            return_applied_after_interrupt=True,
        )
        runner = self._runner(harness)
        thread, outcome = self._start_step(runner)
        self._wait_active(harness)
        stop = self._p4_request("REQUEST_STOP", "native-misbehaving")
        self.assertEqual(stop["phase"], "STOPPING")
        result = self._join_step(thread, outcome)
        self.assertEqual(result["tick"]["claimed"], ["cmd-1"])
        self.assertEqual(result["tick"]["executed"], ["cmd-1"])
        self.assertEqual(harness.interrupt_true, 1)
        command = self.service.get_command("cmd-1")
        self.assertEqual(command["status"], "REJECTED")
        self.assertNotEqual(command["status"], "APPLIED")
        self.assertIn(
            "turn interrupted by native cancellation",
            command["nativeReceipt"]["reason"],
        )
        interrupted = self._events("NativeTurnInterrupted")
        self.assertEqual(len(interrupted), 1)
        self.assertEqual(interrupted[0]["payload"]["harnessStatus"], "APPLIED")
        self.assertEqual(interrupted[0]["payload"]["receiptStatus"], "REJECTED")

        control = runner.step()
        self.assertEqual(control["tick"]["claimed"], [stop["commandId"]])
        self.assertEqual(
            self.service.get_command(stop["commandId"])["status"],
            "APPLIED",
        )
        self.assertEqual(self.service.get_task("task-1")["phase"], "CANCELLED")
        self.assertEqual(self.local_store.get_current_lease(), {})

    def test_control_after_turn_finished_keeps_original_applied_and_cancels(
        self,
    ) -> None:
        harness = NativeCancelHarness()
        runner = self._runner(harness)
        first = runner.step()
        self.assertEqual(first["tick"]["executed"], ["cmd-1"])
        self.assertEqual(self.service.get_command("cmd-1")["status"], "APPLIED")
        self.assertEqual(
            self.service.get_task("task-1")["phase"],
            "WAITING_DECISION",
        )

        stop = self._p4_request("REQUEST_STOP", "native-after-turn")
        self.assertEqual(stop["phase"], "STOPPING")
        result = runner.step()
        self.assertEqual(result["tick"]["claimed"], [stop["commandId"]])
        self.assertEqual(
            self.service.get_command(stop["commandId"])["status"],
            "APPLIED",
        )
        self.assertEqual(self.service.get_task("task-1")["phase"], "CANCELLED")
        self.assertEqual(self._run_rows()[0]["state"], "CLOSED")
        self.assertEqual(self.local_store.get_current_lease(), {})
        self.assertEqual(harness.interrupt_calls, 0)
        self.assertEqual(self.service.get_command("cmd-1")["status"], "APPLIED")
        commands = self._command_rows()
        self.assertEqual(
            [(row["kind"], row["status"]) for row in commands],
            [("START_RUN", "APPLIED"), ("REQUEST_STOP", "APPLIED")],
        )
        receipts = self._events("ReceiptSubmitted")
        self.assertEqual(
            [event["payload"]["commandId"] for event in receipts].count("cmd-1"),
            1,
        )
        self.assertEqual(
            [event["payload"]["commandId"] for event in receipts].count(
                stop["commandId"]
            ),
            1,
        )


if __name__ == "__main__":
    unittest.main()
