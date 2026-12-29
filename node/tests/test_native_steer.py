"""Active-turn STEER_RUN E2E tests (real coordinator + real runner).

A fake blocking native-capable harness stands in for Codex so watcher
delivery, F10 stale rejection, unsupported harnesses and control receipts can
be tested deterministically without a real model call.
"""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from node.adapters.sync import CoordinatorHttpClient
from node.core.application.runtime import (
    NodeRuntime,
    steer_state_key,
)
from node.core.application.verifier import AssertionSpec
from node.core.ports.harness import (
    STEER_APPLIED,
    STEER_ERROR,
    STEER_STALE,
    STEER_UNSUPPORTED,
    ActiveTurnInfo,
    HarnessGuardProfile,
    HarnessResult,
    SteerResult,
)
from node.runner import NodeRunner
from node.storage.sqlite.store import LocalNodeStore
from node.workspace.local import LocalWorkspaceManager
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import (
    goal_with_acceptance_refs,
    make_service,
    p2_request,
)

NO_PROXY_OPENER = build_opener(ProxyHandler({}))


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return (
        value.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


class NativeSteerHarness:
    """Blocking fake harness exposing native cancel and (optional) steer."""

    def __init__(
        self,
        *,
        block_calls: set[int] | None = None,
        gate_active: bool = False,
        supports_steer: bool = True,
        steer_mode: str = "APPLIED",
        clock=None,
    ) -> None:
        self.block_calls = set(block_calls or set())
        self.gate_active = gate_active
        self.supports_steer = supports_steer
        self.steer_mode = steer_mode
        self.clock = clock
        self.calls: list[str] = []
        self.steer_calls: list[dict] = []
        self.interrupt_calls = 0
        self.interrupt_true = 0
        self.turn_started = threading.Event()
        self.turn_active = threading.Event()
        self.gate = threading.Event()
        self.release = threading.Event()
        self._interrupted = threading.Event()
        self._closed = threading.Event()
        self._lock = threading.Lock()
        self._active = False
        self._turn_id: str | None = None
        self._started_at: str | None = None

    def _now_iso(self) -> str:
        if self.clock is not None:
            return _iso(self.clock.now())
        return _iso(datetime.now(timezone.utc))

    def guard_profile(self) -> HarnessGuardProfile:
        return HarnessGuardProfile(
            harness="codex",
            write_mode="workspace-write",
            write_capable=True,
            supported=True,
            native_policy="native steer test fake",
        )

    def supports_native_cancel(self) -> bool:
        return True

    def supports_native_steer(self) -> bool:
        return self.supports_steer

    def has_active_turn(self) -> bool:
        with self._lock:
            return self._active

    def active_turn_info(self) -> ActiveTurnInfo | None:
        with self._lock:
            if not self._active or not self._turn_id:
                return None
            return ActiveTurnInfo(
                turn_id=self._turn_id,
                started_at=self._started_at or self._now_iso(),
                thread_id="thr-1",
            )

    def active_turn_id(self) -> str | None:
        with self._lock:
            return self._turn_id if self._active else None

    def active_turn_started_at(self) -> str | None:
        with self._lock:
            return self._started_at if self._active else None

    def steer_current_turn(self, instruction: str) -> SteerResult:
        with self._lock:
            active = self._active
            turn_id = self._turn_id
            interrupted = self._interrupted.is_set()
        if not active or not turn_id or interrupted:
            return SteerResult(
                status=STEER_STALE,
                reason="no active turn to steer",
                observed_at=self._now_iso(),
            )
        self.steer_calls.append(
            {
                "turnId": turn_id,
                "instruction": instruction,
                "observedAt": self._now_iso(),
            }
        )
        if self.steer_mode == "STALE":
            return SteerResult(
                status=STEER_STALE,
                turn_id=turn_id,
                reason="expectedTurnId does not match active turn",
                observed_at=self._now_iso(),
            )
        if self.steer_mode == "UNSUPPORTED":
            return SteerResult(
                status=STEER_UNSUPPORTED,
                turn_id=turn_id,
                reason="turn/steer unsupported",
                observed_at=self._now_iso(),
            )
        if self.steer_mode == "ERROR":
            return SteerResult(
                status=STEER_ERROR,
                turn_id=turn_id,
                reason="steer outcome uncertain",
                observed_at=self._now_iso(),
            )
        return SteerResult(
            status=STEER_APPLIED,
            turn_id=turn_id,
            reason="steer delivered to active turn",
            observed_at=self._now_iso(),
        )

    def interrupt_current_turn(self) -> bool:
        self.interrupt_calls += 1
        with self._lock:
            if not self._active:
                return False
            self._active = False
            self._interrupted.set()
        self.interrupt_true += 1
        return True

    def execute(self, *, command, claim, workspace, prompt=None):
        kind = str(command.get("kind") or "")
        self.calls.append(kind)
        call_index = len(self.calls)
        if call_index not in self.block_calls:
            return HarnessResult(
                status="APPLIED",
                native_ref=f"turn-{call_index}",
                observed_at=self._now_iso(),
            )
        self._interrupted.clear()
        self.release.clear()
        self.turn_started.set()
        if self.gate_active:
            self.gate.wait(timeout=5)
        with self._lock:
            self._active = True
            self._turn_id = f"turn-{call_index}"
            self._started_at = self._now_iso()
        self.turn_active.set()
        deadline = time.monotonic() + 10
        while (
            not self._interrupted.is_set()
            and not self._closed.is_set()
            and not self.release.is_set()
            and time.monotonic() < deadline
        ):
            time.sleep(0.005)
        with self._lock:
            self._active = False
            interrupted = self._interrupted.is_set()
        if interrupted:
            return HarnessResult(
                status="REJECTED",
                native_ref=f"turn-{call_index}",
                reason="turn interrupted",
                observed_at=self._now_iso(),
            )
        if self._closed.is_set() and not self.release.is_set():
            return HarnessResult(
                status="REJECTED",
                native_ref=f"turn-{call_index}",
                reason="harness closed",
                observed_at=self._now_iso(),
            )
        return HarnessResult(
            status="APPLIED",
            native_ref=f"turn-{call_index}",
            observed_at=self._now_iso(),
        )

    def close(self) -> None:
        self._closed.set()


class NativeSteerE2ETests(unittest.TestCase):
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
        self.node_client = CoordinatorHttpClient(
            self.base_url,
            node_id="N3",
        )
        payload = p2_request()
        payload["goal"] = goal_with_acceptance_refs("AC01")
        self.created = self.user.create_task(
            payload,
            actor="actor:U7",
            idempotency_key="steer-task-create",
        )

    def _runner(
        self,
        harness,
        *,
        cancel_poll_seconds: float = 0.01,
    ) -> NodeRunner:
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
            harness_name="codex",
            cancel_poll_seconds=cancel_poll_seconds,
        )
        self.addCleanup(runner.close)
        return runner

    def _runtime(self, harness) -> NodeRuntime:
        return NodeRuntime(
            node_id="N3",
            capability_ref="K1",
            coordinator=self.node_client,
            store=self.local_store,
            workspace_manager=LocalWorkspaceManager(
                self.root / "runtime-workspaces"
            ),
            workspace_source=str(self.repo),
            harness=harness,
            clock=self.clock.now,
            project_id="P9",
            harness_name="codex",
            assertion_specs=[
                AssertionSpec("AC01", "file_exists", path="web/index.html")
            ],
        )

    def _raw_post(
        self,
        path: str,
        body: dict,
        *,
        key: str,
    ) -> tuple[int, dict]:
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
                return int(response.status), json.loads(
                    response.read() or b"{}"
                )
        except HTTPError as error:
            try:
                raw = error.read()
            finally:
                error.close()
            return int(error.code), json.loads(raw or b"{}")

    def _p4_body(self, kind: str, **extra) -> tuple[dict, dict]:
        task = self.service.get_task("task-1")
        lease = self.local_store.get_current_lease()
        body = {
            "expectedTaskRev": int(task["rev"]),
            "runId": lease["runId"],
            "epoch": int(lease["epoch"]),
            "kind": kind,
            "reason": f"test {kind.lower()}",
        }
        body.update(extra)
        return body, task

    def _steer(
        self,
        instruction: str,
        key: str,
        *,
        reason: str = "node: steer active turn",
    ) -> tuple[int, dict]:
        body, _task = self._p4_body(
            "STEER_RUN",
            instruction=instruction,
            reason=reason,
        )
        return self._raw_post(
            "/v1/tasks/task-1/commands",
            body,
            key=key,
        )

    def _stop(self, key: str) -> tuple[int, dict]:
        body, _task = self._p4_body("REQUEST_STOP")
        return self._raw_post(
            "/v1/tasks/task-1/commands",
            body,
            key=key,
        )

    def _start_step(
        self,
        runner: NodeRunner,
    ) -> tuple[threading.Thread, dict]:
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

    def _wait_step_flag(
        self,
        event: threading.Event,
        timeout: float,
        message: str,
    ) -> None:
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

    def _wait_active(self, harness: NativeSteerHarness) -> None:
        self._wait_step_flag(
            harness.turn_active,
            4.0,
            "fake harness turn did not become active",
        )

    def _wait_steer(self, harness: NativeSteerHarness, count: int = 1) -> None:
        deadline = time.monotonic() + 4.0
        thread, outcome = getattr(self, "_latest_step", (None, {}))
        while time.monotonic() < deadline:
            if len(harness.steer_calls) >= count:
                return
            if thread is not None and not thread.is_alive():
                error = outcome.get("error")
                if error is not None:
                    raise error
                self.fail(
                    f"turn ended before steer was delivered: {outcome!r}"
                )
            time.sleep(0.01)
        self.fail(
            f"steer was not delivered; calls={harness.steer_calls!r}"
        )

    def _join_step(
        self,
        thread: threading.Thread,
        outcome: dict,
    ) -> dict:
        thread.join(timeout=8)
        self.assertFalse(thread.is_alive(), "runner step did not finish")
        if "error" in outcome:
            raise outcome["error"]
        return outcome["result"]

    def _decide(self, approval: dict, choice: str, key: str) -> dict:
        return self.user.decide_approval(
            approval_id=approval["approvalId"],
            choice=choice,
            expected_task_rev=int(approval["taskRev"]),
            expected_approval_rev=int(approval["approvalRev"]),
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key=key,
        )

    def _open_correction(self, task: dict) -> dict:
        return next(
            approval
            for approval in task["approvals"]
            if approval["kind"] == "CORRECTION"
            and approval["state"] == "PENDING"
        )

    def _events(self, event_type: str) -> list[dict]:
        return [
            event
            for event in self.local_store.events()
            if event["eventType"] == event_type
        ]

    def _command(self, command_id: str) -> dict:
        return self.service.get_command(command_id)

    def _approval(self, approval_id: str) -> dict:
        return self.service.get_approval(approval_id)

    def _runner_steer_state(self, command_id: str) -> dict | None:
        raw = self.local_store.get_meta(
            steer_state_key(command_id),
            "",
        )
        return json.loads(raw) if raw else None

    @staticmethod
    def _lease_identity(lease: dict) -> dict:
        return {
            key: lease.get(key)
            for key in ("runId", "epoch", "taskId")
        }

    # ------------------------------------------------------------------
    # active turn accept/receipt + flow continuation
    # ------------------------------------------------------------------
    def test_active_start_run_steer_applied_once_and_flow_completes(self) -> None:
        harness = NativeSteerHarness(block_calls={1}, clock=self.clock)
        runner = self._runner(harness)
        thread, outcome = self._start_step(runner)
        self._wait_active(harness)

        before_task = self.service.get_task("task-1")
        before_lease = self.local_store.get_current_lease()
        self.assertEqual(before_task["phase"], "PREPARING")
        self.assertEqual(before_task["approvals"], [])

        body, _task = self._p4_body(
            "STEER_RUN",
            instruction="  focus on the timeline query  ",
            reason="node: steer active turn",
        )
        status, accepted = self._raw_post(
            "/v1/tasks/task-1/commands",
            body,
            key="steer-start",
        )
        self.assertEqual(status, 202)
        self.assertEqual(accepted["kind"], "STEER_RUN")
        self.assertEqual(accepted["status"], "PENDING")
        self.assertEqual(accepted["phase"], "PREPARING")
        self.assertEqual(accepted["taskRev"], str(before_task["rev"]))
        steer_command_id = accepted["commandId"]

        self._wait_steer(harness)
        self.assertEqual(len(harness.steer_calls), 1)
        self.assertEqual(harness.steer_calls[0]["turnId"], "turn-1")
        self.assertEqual(
            harness.steer_calls[0]["instruction"],
            "focus on the timeline query",
        )
        self.assertTrue(
            self.wait_until(lambda: self._runner_steer_state(steer_command_id))
        )
        state = self._runner_steer_state(steer_command_id)
        self.assertEqual(state["status"], "DELIVERED")
        self.assertEqual(state["turnId"], "turn-1")
        self.assertEqual(state["source"], "watcher")
        self.assertEqual(len(self._events("SteerDelivered")), 1)
        # Repeated watcher polls must not deliver the same command twice.
        time.sleep(0.08)
        self.assertEqual(len(harness.steer_calls), 1)

        # Queueing/delivering the steer changed no task/run/lease/approval.
        mid_task = self.service.get_task("task-1")
        self.assertEqual(mid_task["phase"], before_task["phase"])
        self.assertEqual(mid_task["rev"], before_task["rev"])
        self.assertEqual(mid_task["approvals"], [])
        self.assertEqual(
            self._lease_identity(self.local_store.get_current_lease()),
            self._lease_identity(before_lease),
        )

        # Same-key replay returns the cached 202; a second in-flight steer is
        # rejected with STEER_IN_PROGRESS; only one command exists.
        replay_status, replay = self._raw_post(
            "/v1/tasks/task-1/commands",
            body,
            key="steer-start",
        )
        self.assertEqual(replay_status, 202)
        self.assertEqual(replay["commandId"], steer_command_id)
        conflict_status, conflict = self._steer(
            "second steer",
            "steer-start-2",
        )
        self.assertEqual(conflict_status, 409)
        self.assertEqual(conflict["code"], "STEER_IN_PROGRESS")
        self.assertEqual(len(harness.steer_calls), 1)

        harness.release.set()
        result = self._join_step(thread, outcome)
        self.assertEqual(result["tick"]["executed"], ["cmd-1"])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        correction = self._open_correction(task)
        self.assertEqual(
            self._command(steer_command_id)["status"],
            "PENDING",
        )

        # Next tick consumes the watcher delivery state into a record-only
        # APPLIED receipt; phase/rev/lease/approval stay unchanged.
        task_before_receipt = self.service.get_task("task-1")
        lease_before_receipt = self.local_store.get_current_lease()
        second = runner.step()
        self.assertEqual(second["tick"]["claimed"], [steer_command_id])
        self.assertEqual(second["tick"]["executed"], [])
        task_after = self.service.get_task("task-1")
        self.assertEqual(task_after["phase"], task_before_receipt["phase"])
        self.assertEqual(task_after["rev"], task_before_receipt["rev"])
        self.assertEqual(task_after["approvals"], task_before_receipt["approvals"])
        self.assertEqual(
            self._lease_identity(self.local_store.get_current_lease()),
            self._lease_identity(lease_before_receipt),
        )
        command = self._command(steer_command_id)
        self.assertEqual(command["status"], "APPLIED")
        self.assertEqual(
            command["nativeReceipt"]["nativeRef"],
            "turn-1",
        )
        self.assertIn(
            "delivered",
            command["nativeReceipt"]["reason"],
        )
        self.assertEqual(harness.calls, ["START_RUN"])
        self.assertEqual(len(harness.steer_calls), 1)
        self.assertEqual(len(self._events("SteerDelivered")), 1)
        self.assertEqual(
            len(self._events("ControlCommandApplied")),
            1,
        )
        receipt_events = [
            event
            for event in self._events("ReceiptSubmitted")
            if event["payload"]["commandId"] == steer_command_id
        ]
        self.assertEqual(len(receipt_events), 1)

        # The original approval flow continues; the steer is never injected
        # into the CORRECT turn and never executes as a harness turn.
        self._decide(correction, "CORRECT", "steer-correct")
        third = runner.step()
        self.assertEqual(third["tick"]["executed"], ["cmd-3"])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "AWAITING_ACCEPTANCE")
        final = next(
            approval
            for approval in task["approvals"]
            if approval["kind"] == "FINAL"
        )
        self._decide(final, "ACCEPT", "steer-accept")
        self.assertEqual(
            self.service.get_task("task-1")["phase"],
            "DONE",
        )
        self.assertEqual(harness.calls, ["START_RUN", "CORRECT"])
        self.assertEqual(len(harness.steer_calls), 1)

    def wait_until(self, predicate, timeout: float = 3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return False

    def test_active_correct_turn_steer_receipt_after_turn(self) -> None:
        harness = NativeSteerHarness(block_calls={2}, clock=self.clock)
        runner = self._runner(harness)
        runner.step()
        task = self.service.get_task("task-1")
        correction = self._open_correction(task)
        self._decide(correction, "CORRECT", "steer-correct-turn")

        thread, outcome = self._start_step(runner)
        self._wait_active(harness)
        task_during = self.service.get_task("task-1")
        self.assertEqual(task_during["phase"], "CORRECTING")
        before_lease = self.local_store.get_current_lease()

        status, accepted = self._steer(
            "focus on the corrected implementation",
            "steer-correct",
        )
        self.assertEqual(status, 202)
        steer_command_id = accepted["commandId"]
        self._wait_steer(harness)
        self.assertEqual(harness.steer_calls[0]["turnId"], "turn-2")
        self.assertTrue(
            self.wait_until(
                lambda: self._runner_steer_state(steer_command_id)
            )
        )
        state = self._runner_steer_state(steer_command_id)
        self.assertEqual(state["status"], "DELIVERED")
        self.assertEqual(state["turnId"], "turn-2")

        harness.release.set()
        result = self._join_step(thread, outcome)
        self.assertEqual(result["tick"]["executed"], ["cmd-2"])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "AWAITING_ACCEPTANCE")
        final = next(
            approval
            for approval in task["approvals"]
            if approval["kind"] == "FINAL"
        )
        self.assertEqual(
            self._command(steer_command_id)["status"],
            "PENDING",
        )

        # Receipt after the turn while task is AWAITING_ACCEPTANCE/VERIFYING.
        followup = runner.step()
        self.assertEqual(followup["tick"]["claimed"], [steer_command_id])
        task_after = self.service.get_task("task-1")
        self.assertEqual(task_after["phase"], "AWAITING_ACCEPTANCE")
        self.assertEqual(task_after["rev"], task["rev"])
        self.assertEqual(task_after["approvals"], task["approvals"])
        self.assertEqual(
            self._lease_identity(self.local_store.get_current_lease()),
            self._lease_identity(before_lease),
        )
        command = self._command(steer_command_id)
        self.assertEqual(command["status"], "APPLIED")
        self.assertEqual(
            command["nativeReceipt"]["nativeRef"],
            "turn-2",
        )
        self.assertEqual(harness.calls, ["START_RUN", "CORRECT"])
        self.assertEqual(len(harness.steer_calls), 1)
        self.assertEqual(
            self._approval(final["approvalId"])["state"],
            "PENDING",
        )
        self._decide(final, "ACCEPT", "steer-correct-accept")
        self.assertEqual(
            self.service.get_task("task-1")["phase"],
            "DONE",
        )

    # ------------------------------------------------------------------
    # F10 stale rejection
    # ------------------------------------------------------------------
    def test_f10_old_pending_steer_not_applied_to_new_correct_turn(self) -> None:
        harness = NativeSteerHarness(block_calls={1}, clock=self.clock)
        # Delay watcher polling so the steer created during the old turn is
        # never delivered and remains PENDING into the next turn.
        runner = self._runner(harness, cancel_poll_seconds=10.0)
        thread, outcome = self._start_step(runner)
        self._wait_active(harness)
        old_body, _task = self._p4_body(
            "STEER_RUN",
            instruction="old-turn steer",
            reason="node: old turn steer",
        )
        status, accepted = self._raw_post(
            "/v1/tasks/task-1/commands",
            old_body,
            key="f10-old-steer",
        )
        self.assertEqual(status, 202)
        old_command_id = accepted["commandId"]
        self.assertFalse(self.wait_until(lambda: harness.steer_calls, 0.15))
        self.assertEqual(harness.steer_calls, [])
        self.assertIsNone(self._runner_steer_state(old_command_id))

        harness.release.set()
        self._join_step(thread, outcome)
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        correction = self._open_correction(task)
        self.assertEqual(self._command(old_command_id)["status"], "PENDING")
        self.assertEqual(harness.steer_calls, [])

        runner.cancel_poll_seconds = 0.01
        self._decide(correction, "CORRECT", "f10-correct")
        before_correct = self.service.get_task("task-1")
        self.assertEqual(before_correct["phase"], "CORRECTING")

        # Step 2 pre-sweep marks the old pending steer stale before the new
        # CORRECT turn can start; the runtime records REJECTED stale.
        second = runner.step()
        self.assertEqual(second["tick"]["claimed"], [old_command_id])
        self.assertEqual(second["tick"]["executed"], [])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "CORRECTING")
        self.assertEqual(harness.calls, ["START_RUN"])
        self.assertEqual(harness.steer_calls, [])
        old_command = self._command(old_command_id)
        self.assertEqual(old_command["status"], "REJECTED")
        self.assertIsNone(old_command["nativeReceipt"]["nativeRef"])
        self.assertIn(
            "pending before an active turn",
            old_command["nativeReceipt"]["reason"],
        )
        state = self._runner_steer_state(old_command_id)
        self.assertEqual(state["status"], "STALE")
        self.assertEqual(state["source"], "presweep")
        self.assertEqual(len(self._events("SteerStale")), 1)

        # Step 3 executes the new CORRECT turn; the old steer is not applied.
        third = runner.step()
        self.assertEqual(third["tick"]["executed"], ["cmd-3"])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "AWAITING_ACCEPTANCE")
        self.assertEqual(harness.calls, ["START_RUN", "CORRECT"])
        self.assertEqual(harness.steer_calls, [])

    def test_f10_created_at_before_active_turn_start_is_stale(self) -> None:
        self.clock.advance(10)
        harness = NativeSteerHarness(block_calls={1}, clock=self.clock)
        runner = self._runner(harness)
        thread, outcome = self._start_step(runner)
        self._wait_active(harness)
        self.assertEqual(
            harness.active_turn_started_at(),
            "2026-12-22T09:00:10Z",
        )
        # Create the steer with a coordinator timestamp before turn start.
        self.clock.current = datetime(
            2026,
            12,
            22,
            9,
            0,
            0,
            tzinfo=timezone.utc,
        )
        status, accepted = self._steer(
            "stale timestamp steer",
            "f10-stale-created-at",
        )
        self.assertEqual(status, 202)
        stale_command_id = accepted["commandId"]
        self.assertTrue(
            self.wait_until(
                lambda: self._runner_steer_state(stale_command_id),
                3.0,
            )
        )
        state = self._runner_steer_state(stale_command_id)
        self.assertEqual(state["status"], "STALE")
        self.assertIn("precedes active turn start", state["reason"])
        self.assertEqual(harness.steer_calls, [])

        harness.release.set()
        self._join_step(thread, outcome)
        runner.step()
        command = self._command(stale_command_id)
        self.assertEqual(command["status"], "REJECTED")
        self.assertIn("precedes active turn start", command["nativeReceipt"]["reason"])
        self.assertEqual(harness.calls, ["START_RUN"])
        self.assertEqual(harness.steer_calls, [])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(len(self._events("SteerStale")), 1)

    def test_f10_expected_turn_mismatch_rejected_no_false_applied(self) -> None:
        harness = NativeSteerHarness(
            block_calls={1},
            steer_mode="STALE",
            clock=self.clock,
        )
        runner = self._runner(harness)
        thread, outcome = self._start_step(runner)
        self._wait_active(harness)
        status, accepted = self._steer(
            "mismatched turn steer",
            "f10-turn-mismatch",
        )
        self.assertEqual(status, 202)
        command_id = accepted["commandId"]
        self._wait_steer(harness)
        self.assertTrue(
            self.wait_until(lambda: self._runner_steer_state(command_id))
        )
        state = self._runner_steer_state(command_id)
        self.assertEqual(state["status"], "STALE")
        self.assertIn("expectedTurnId", state["reason"])
        harness.release.set()
        self._join_step(thread, outcome)
        runner.step()
        command = self._command(command_id)
        self.assertEqual(command["status"], "REJECTED")
        self.assertNotEqual(command["status"], "APPLIED")
        self.assertIsNone(command["nativeReceipt"]["nativeRef"])
        self.assertIn("expectedTurnId", command["nativeReceipt"]["reason"])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(harness.calls, ["START_RUN"])
        self.assertEqual(len(harness.steer_calls), 1)

    def test_steer_uncertain_error_maps_to_unknown_receipt(self) -> None:
        harness = NativeSteerHarness(
            block_calls={1},
            steer_mode="ERROR",
            clock=self.clock,
        )
        runner = self._runner(harness)
        thread, outcome = self._start_step(runner)
        self._wait_active(harness)
        status, accepted = self._steer(
            "erroring steer",
            "steer-error",
        )
        self.assertEqual(status, 202)
        command_id = accepted["commandId"]
        self._wait_steer(harness)
        self.assertTrue(
            self.wait_until(lambda: self._runner_steer_state(command_id))
        )
        state = self._runner_steer_state(command_id)
        self.assertEqual(state["status"], "ERROR")
        harness.release.set()
        self._join_step(thread, outcome)
        runner.step()
        command = self._command(command_id)
        self.assertEqual(command["status"], "UNKNOWN")
        self.assertNotEqual(command["status"], "APPLIED")
        self.assertIsNone(command["nativeReceipt"]["nativeRef"])
        self.assertIn(
            "uncertain",
            command["nativeReceipt"]["reason"].lower(),
        )
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(harness.calls, ["START_RUN"])
        self.assertEqual(len(harness.steer_calls), 1)
        self.assertEqual(len(self._events("SteerError")), 1)
        self.assertEqual(
            len(self._events("ControlCommandUnknown")),
            1,
        )

    # ------------------------------------------------------------------
    # Claude / non-steer unsupported
    # ------------------------------------------------------------------
    def test_non_steer_harness_returns_unsupported_and_no_harness_steer(self) -> None:
        harness = NativeSteerHarness(
            block_calls={1},
            supports_steer=False,
            clock=self.clock,
        )
        runner = self._runner(harness)
        thread, outcome = self._start_step(runner)
        self._wait_active(harness)
        self.assertEqual(
            self.service.get_task("task-1")["phase"],
            "PREPARING",
        )
        status, accepted = self._steer(
            "unsupported steer",
            "non-steer",
        )
        self.assertEqual(status, 202)
        command_id = accepted["commandId"]
        self.assertTrue(
            self.wait_until(
                lambda: self._runner_steer_state(command_id),
                3.0,
            )
        )
        state = self._runner_steer_state(command_id)
        self.assertEqual(state["status"], "UNSUPPORTED")
        self.assertEqual(harness.steer_calls, [])
        harness.release.set()
        self._join_step(thread, outcome)
        before_receipt = self.service.get_task("task-1")
        before_lease = self.local_store.get_current_lease()
        self.assertEqual(before_receipt["phase"], "WAITING_DECISION")
        self.assertTrue(before_receipt["approvals"])
        runner.step()
        command = self._command(command_id)
        self.assertEqual(command["status"], "UNSUPPORTED")
        self.assertEqual(harness.steer_calls, [])
        self.assertEqual(harness.calls, ["START_RUN"])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["rev"], before_receipt["rev"])
        self.assertEqual(task["approvals"], before_receipt["approvals"])
        self.assertNotEqual(task["approvals"], [])
        self.assertEqual(
            self._lease_identity(self.local_store.get_current_lease()),
            self._lease_identity(before_lease),
        )
        self.assertEqual(len(self._events("SteerUnsupported")), 1)
        self.assertEqual(
            len(self._events("ControlCommandUnsupported")),
            1,
        )

    def test_runtime_steer_without_watcher_or_steer_support_is_unsupported(
        self,
    ) -> None:
        harness = NativeSteerHarness(
            supports_steer=False,
            clock=self.clock,
        )
        runtime = self._runtime(harness)
        first = runtime.tick()
        self.assertEqual(first["executed"], ["cmd-1"])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "RUNNING")
        lease = self.local_store.get_current_lease()
        status, accepted = self._steer(
            "no watcher steer",
            "no-watcher",
        )
        self.assertEqual(status, 202)
        second = runtime.tick()
        self.assertEqual(second["claimed"], [accepted["commandId"]])
        self.assertEqual(second["executed"], [])
        task_after = self.service.get_task("task-1")
        self.assertEqual(task_after["phase"], "RUNNING")
        self.assertEqual(task_after["rev"], task["rev"])
        self.assertEqual(
            self._lease_identity(self.local_store.get_current_lease()),
            self._lease_identity(lease),
        )
        command = self._command(accepted["commandId"])
        self.assertEqual(command["status"], "UNSUPPORTED")
        self.assertEqual(harness.calls, ["START_RUN"])
        self.assertEqual(harness.steer_calls, [])
        self.assertEqual(len(self._events("SteerUnsupported")), 1)

    # ------------------------------------------------------------------
    # stop/cancel interaction and receipts after CANCELLED
    # ------------------------------------------------------------------
    def test_stop_during_steer_keeps_stop_semantics(self) -> None:
        harness = NativeSteerHarness(block_calls={1}, clock=self.clock)
        runner = self._runner(harness)
        thread, outcome = self._start_step(runner)
        self._wait_active(harness)
        status, steer = self._steer(
            "steer before stop",
            "stop-steer",
        )
        self.assertEqual(status, 202)
        self._wait_steer(harness)
        self.assertEqual(len(harness.steer_calls), 1)

        stop_status, stop = self._stop("stop-after-steer")
        self.assertEqual(stop_status, 202)
        self.assertEqual(stop["phase"], "STOPPING")
        self._join_step(thread, outcome)
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "STOPPING")
        self.assertEqual(
            self._command(steer["commandId"])["status"],
            "PENDING",
        )
        self.assertEqual(
            self._command(stop["commandId"])["status"],
            "PENDING",
        )

        # Steer receipt first (record-only), then stop receipt cancels task.
        runner.step()
        command = self._command(steer["commandId"])
        self.assertEqual(command["status"], "APPLIED")
        self.assertEqual(
            command["nativeReceipt"]["nativeRef"],
            "turn-1",
        )
        task_after_steer = self.service.get_task("task-1")
        self.assertEqual(task_after_steer["phase"], "STOPPING")
        self.assertEqual(
            self.local_store.get_current_lease()["runId"],
            "run-1",
        )

        runner.step()
        task_final = self.service.get_task("task-1")
        self.assertEqual(task_final["phase"], "CANCELLED")
        self.assertEqual(self.local_store.get_current_lease(), {})
        stop_command = self._command(stop["commandId"])
        self.assertEqual(stop_command["status"], "APPLIED")
        self.assertIn(
            "native turn cancellation applied",
            stop_command["nativeReceipt"]["reason"],
        )
        self.assertEqual(harness.calls, ["START_RUN"])
        self.assertEqual(len(harness.steer_calls), 1)

    def _cancelled_late_steer(self, *, delivered: bool) -> dict:
        harness = NativeSteerHarness(clock=self.clock)
        runtime = self._runtime(harness)
        first = runtime.tick()
        self.assertEqual(first["executed"], ["cmd-1"])
        task = self.service.get_task("task-1")
        lease = self.local_store.get_current_lease()
        steer_status, steer = self._steer(
            "late steer",
            "late-steer",
        )
        self.assertEqual(steer_status, 202)
        stop_status, stop = self._stop("late-stop")
        self.assertEqual(stop_status, 202)

        page = self.service.pull_commands("N3", after_cursor="0")
        commands = {
            command["commandId"]: command
            for command in page["commands"]
        }
        next_cursor = page["nextCursor"]
        now_text = _iso(self.clock.now())
        # Process STOP first, leaving STEER_RUN untouched in the D2 page.
        self.local_store.persist_command_page(
            {
                "commands": [commands[stop["commandId"]]],
                "nextCursor": next_cursor,
            },
            now=now_text,
        )
        runtime.tick()
        task_after_stop = self.service.get_task("task-1")
        self.assertEqual(task_after_stop["phase"], "CANCELLED")
        self.assertEqual(self.local_store.get_current_lease(), {})
        # Force the coordinator lease to be unusable so D3 claim is
        # impossible; the record-only receipt path must still work.
        self.clock.advance(60)

        if delivered:
            self.local_store.set_meta(
                steer_state_key(steer["commandId"]),
                json.dumps(
                    {
                        "status": "DELIVERED",
                        "turnId": "turn-1",
                        "reason": "steer delivered to active turn",
                    }
                ),
            )
        # Late-arriving steer command is processed after CANCELLED/lease loss.
        self.local_store.persist_command_page(
            {
                "commands": [commands[steer["commandId"]]],
                "nextCursor": next_cursor,
            },
            now=now_text,
        )
        late = runtime.tick()
        task_after = self.service.get_task("task-1")
        self.assertEqual(task_after["phase"], "CANCELLED")
        self.assertEqual(task_after["rev"], task_after_stop["rev"])
        self.assertEqual(self.local_store.get_current_lease(), {})
        command = self._command(steer["commandId"])
        self.assertEqual(harness.calls, ["START_RUN"])
        self.assertEqual(harness.steer_calls, [])
        self.assertTrue(task["rev"] != task_after["rev"])
        self.assertTrue(self._events("CommandClaimFailed"))
        self.assertEqual(late["executed"], [])
        return command

    def test_steer_receipt_after_cancelled_without_delivery_is_rejected(self) -> None:
        command = self._cancelled_late_steer(delivered=False)
        self.assertEqual(command["status"], "REJECTED")
        self.assertIsNone(command["nativeReceipt"]["nativeRef"])
        self.assertIn("delivered", command["nativeReceipt"]["reason"].lower())
        self.assertEqual(len(self._events("SteerStale")), 1)

    def test_steer_receipt_after_cancelled_delivered_is_record_only_applied(
        self,
    ) -> None:
        command = self._cancelled_late_steer(delivered=True)
        self.assertEqual(command["status"], "APPLIED")
        self.assertEqual(
            command["nativeReceipt"]["nativeRef"],
            "turn-1",
        )
        self.assertEqual(
            self.service.get_task("task-1")["phase"],
            "CANCELLED",
        )
        self.assertEqual(self.local_store.get_current_lease(), {})


if __name__ == "__main__":
    unittest.main()
