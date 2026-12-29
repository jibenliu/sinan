from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

from node.adapters.codex.client import CodexAppServerClient, CodexRpcError
from node.core.ports.harness import (
    ActiveTurnInfo,
    HarnessGuardProfile,
    HarnessResult,
    STEER_APPLIED,
    STEER_ERROR,
    STEER_STALE,
    STEER_UNSUPPORTED,
    SteerResult,
)
from node.core.ports.workspace import WorkspaceHandle


InstructionProvider = Callable[
    [dict[str, Any], dict[str, Any], WorkspaceHandle | None],
    str,
]


class ThreadStore(Protocol):
    def get_thread(self, run_id: str) -> str | None: ...

    def save_thread(
        self,
        run_id: str,
        thread_id: str,
        *,
        now: str,
    ) -> None: ...


DEFAULT_PROMPTS = {
    "START_RUN": (
        "Start the assigned task. Work only inside the assigned isolated workspace."
    ),
    "CORRECT": (
        "Apply the approved correction. Keep the original goal scope and do not "
        "change unrelated files."
    ),
    "RETURN_FOR_REVISION": (
        "Revise the candidate according to the acceptance feedback and return "
        "an updated result."
    ),
}


def _iso_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return (
        value.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


class CodexHarnessAdapter:
    """Codex app-server adapter for the node's HarnessPort.

    One app-server process hosts threads. A thread is created for a run on
    START_RUN and reused by CORRECT/RETURN_FOR_REVISION. Thread mapping is
    cached in memory and can be backed by an optional durable ThreadStore.
    """

    def __init__(
        self,
        client: CodexAppServerClient,
        *,
        thread_store: ThreadStore | None = None,
        instruction_provider: InstructionProvider | None = None,
        thread_params: dict[str, Any] | None = None,
        model: str | None = None,
        approval_policy: str | None = "on-request",
        sandbox: str | None = "workspace-write",
        turn_timeout: float = 300.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.client = client
        self.thread_store = thread_store
        self.instruction_provider = instruction_provider
        self.thread_params = dict(thread_params or {})
        self.model = model
        self.approval_policy = approval_policy
        self.sandbox = sandbox
        self.turn_timeout = turn_timeout
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._threads: dict[str, str] = {}
        self._active_lock = threading.Lock()
        self._active_thread_id: str | None = None
        self._active_turn_id: str | None = None
        self._active_turn_started_at: str | None = None
        self._active_interrupted = False
        self._active_interrupt_signalled = False
        self._interrupt_generation = 0

    def execute(
        self,
        *,
        command: dict[str, Any],
        claim: dict[str, Any],
        workspace: WorkspaceHandle | None,
        prompt: str | None = None,
    ) -> HarnessResult:
        kind = command.get("kind")
        run_id = claim.get("runId")
        if not run_id:
            return HarnessResult(
                status="UNKNOWN",
                reason="claim has no runId",
                observed_at=_iso_now(),
            )
        if kind == "CANCEL_RUN":
            return HarnessResult(
                status="UNKNOWN",
                reason="cancel requires a concurrent turn controller",
                observed_at=_iso_now(),
            )
        if kind not in DEFAULT_PROMPTS:
            return HarnessResult(
                status="UNKNOWN",
                reason=f"unsupported command kind for Codex harness: {kind}",
                observed_at=_iso_now(),
            )
        turn_id: str | None = None
        try:
            self.client.initialize()
            thread_id = self._get_thread(run_id)
            if thread_id is None:
                if kind != "START_RUN":
                    return HarnessResult(
                        status="UNKNOWN",
                        reason="thread is not known for this run; resume is required",
                        observed_at=_iso_now(),
                    )
                thread_id = self._start_thread(workspace)
                self._save_thread(run_id, thread_id)
            prompt_text = (
                prompt
                if prompt is not None
                else self._prompt(command, claim, workspace, kind)
            )
            turn = self.client.start_turn(
                thread_id,
                prompt_text,
                cwd=workspace.working_copy if workspace else None,
                model=self.model,
                approval_policy=self.approval_policy,
            )
            turn_id = str(turn["turn"]["id"])
            with self._active_lock:
                self._active_thread_id = thread_id
                self._active_turn_id = turn_id
                self._active_turn_started_at = self._now_iso()
                self._active_interrupted = False
                self._active_interrupt_signalled = False
            notification = self.client.wait_for_notification(
                "turn/completed",
                timeout=self.turn_timeout,
                predicate=lambda item: (
                    item.get("params", {}).get("threadId") == thread_id
                    and item.get("params", {}).get("turn", {}).get("id") == turn_id
                ),
            )
            with self._active_lock:
                interrupted = self._active_interrupted
                self._active_thread_id = None
                self._active_turn_id = None
                self._active_turn_started_at = None
                self._active_interrupted = False
                self._active_interrupt_signalled = False
            if interrupted:
                return HarnessResult(
                    status="REJECTED",
                    native_ref=turn_id,
                    reason="turn interrupted",
                    observed_at=_iso_now(),
                )
            return self._result_from_turn(
                notification["params"]["turn"],
                turn_id,
            )
        except Exception as error:
            with self._active_lock:
                interrupted = self._active_interrupted
                self._active_thread_id = None
                self._active_turn_id = None
                self._active_turn_started_at = None
                self._active_interrupted = False
                self._active_interrupt_signalled = False
            if interrupted:
                return HarnessResult(
                    status="REJECTED",
                    native_ref=turn_id,
                    reason="turn interrupted",
                    observed_at=_iso_now(),
                )
            return HarnessResult(
                status="UNKNOWN",
                reason=f"Codex app-server error: {error}",
                observed_at=_iso_now(),
            )

    def close(self) -> None:
        with self._active_lock:
            self._active_thread_id = None
            self._active_turn_id = None
            self._active_turn_started_at = None
            self._active_interrupted = False
            self._active_interrupt_signalled = False
        self.client.close()

    def _now_iso(self) -> str:
        return _iso(self._clock())

    def supports_native_cancel(self) -> bool:
        return True

    def supports_native_steer(self) -> bool:
        return True

    def has_active_turn(self) -> bool:
        with self._active_lock:
            return self._active_turn_id is not None

    def active_turn_info(self) -> ActiveTurnInfo | None:
        with self._active_lock:
            if not self._active_turn_id:
                return None
            return ActiveTurnInfo(
                turn_id=self._active_turn_id,
                started_at=self._active_turn_started_at or self._now_iso(),
                thread_id=self._active_thread_id,
            )

    def active_turn_id(self) -> str | None:
        with self._active_lock:
            return self._active_turn_id

    def active_turn_started_at(self) -> str | None:
        with self._active_lock:
            return self._active_turn_started_at

    def steer_current_turn(self, instruction: str) -> SteerResult:
        """Deliver soft guidance to the currently active Codex turn.

        Thread-safe and fail-closed: no active turn, an interrupted turn, a
        changed turn id, an expectedTurnId mismatch, or an unsupported
        turn/steer method returns a typed result instead of steering a later
        turn. Sandbox/approval/permission configuration is never modified.
        """

        observed_at = self._now_iso()
        if not isinstance(instruction, str) or not instruction.strip():
            return SteerResult(
                status=STEER_ERROR,
                reason="steer instruction must be a non-empty string",
                observed_at=observed_at,
            )
        text = instruction.strip()
        with self._active_lock:
            thread_id = self._active_thread_id
            turn_id = self._active_turn_id
            interrupted = self._active_interrupted
            interrupt_signalled = self._active_interrupt_signalled
            interrupt_generation = self._interrupt_generation
        if not thread_id or not turn_id:
            return SteerResult(
                status=STEER_STALE,
                reason="no active turn to steer",
                observed_at=observed_at,
            )
        if interrupted or interrupt_signalled:
            return SteerResult(
                status=STEER_STALE,
                turn_id=turn_id,
                reason="active turn is interrupted or being interrupted",
                observed_at=observed_at,
            )
        try:
            response = self.client.steer_turn(thread_id, turn_id, text)
        except CodexRpcError as error:
            return self._steer_error_result(error, turn_id)
        except Exception as error:
            return SteerResult(
                status=STEER_ERROR,
                turn_id=turn_id,
                reason=f"Codex turn/steer failed: {error}",
                observed_at=self._now_iso(),
            )
        accepted_turn = (
            response.get("turnId") if isinstance(response, dict) else None
        )
        if not isinstance(accepted_turn, str) or not accepted_turn:
            return SteerResult(
                status=STEER_ERROR,
                turn_id=turn_id,
                reason="turn/steer response is missing turnId",
                observed_at=self._now_iso(),
            )
        if accepted_turn != turn_id:
            return SteerResult(
                status=STEER_STALE,
                turn_id=accepted_turn,
                reason=(
                    f"turn/steer accepted turn {accepted_turn!r}, "
                    f"expected {turn_id!r}"
                ),
                observed_at=self._now_iso(),
            )
        with self._active_lock:
            active_turn_id = self._active_turn_id
            interrupted = (
                self._active_interrupted
                or self._active_interrupt_signalled
                or self._interrupt_generation != interrupt_generation
            )
        if interrupted:
            return SteerResult(
                status=STEER_STALE,
                turn_id=turn_id,
                reason="active turn was interrupted during steer",
                observed_at=self._now_iso(),
            )
        # A normal turn completion can race with the turn/steer response. The
        # server accepted expectedTurnId for the matching active turn, so the
        # steer genuinely reached that turn; only a *different* active turn
        # means the expected turn changed underneath us.
        if active_turn_id is not None and active_turn_id != turn_id:
            return SteerResult(
                status=STEER_STALE,
                turn_id=turn_id,
                reason="active turn changed during steer",
                observed_at=self._now_iso(),
            )
        return SteerResult(
            status=STEER_APPLIED,
            turn_id=accepted_turn,
            reason="steer delivered to active turn",
            observed_at=self._now_iso(),
        )

    def _steer_error_result(
        self,
        error: CodexRpcError,
        turn_id: str,
    ) -> SteerResult:
        message = str(error)
        detail = f"{message} {getattr(error, 'data', None)!r}".lower()
        code = getattr(error, "code", None)
        observed = self._now_iso()
        if (
            code == -32601
            or "activeTurnNotSteerable".lower() in detail
            or "not steerable" in detail
            or "method not found" in detail
            or "unsupported" in detail
            or "not supported" in detail
        ):
            return SteerResult(
                status=STEER_UNSUPPORTED,
                turn_id=turn_id,
                reason=message,
                observed_at=observed,
            )
        stale_tokens = (
            "expectedturnid",
            "expected turn",
            "no active turn",
            "not active",
            "no longer active",
            "not currently active",
            "turn is not active",
            "active turn not found",
            "turn not found",
            "already completed",
            "already finished",
            "already ended",
            "has ended",
            "interrupted",
            "stale",
            "mismatch",
            "does not match",
            "turn changed",
            "active turn changed",
        )
        if any(token in detail for token in stale_tokens):
            return SteerResult(
                status=STEER_STALE,
                turn_id=turn_id,
                reason=message,
                observed_at=observed,
            )
        return SteerResult(
            status=STEER_ERROR,
            turn_id=turn_id,
            reason=message,
            observed_at=observed,
        )

    def cancel_current_turn(self) -> bool:
        return self.interrupt_current_turn()

    def interrupt_current_turn(self) -> bool:
        """Ask Codex app-server to interrupt the active turn.

        Thread-safe and safe to call when no turn is active or the turn has
        already completed. Returns whether an interrupt request was signalled.
        Once signalled, the interrupted turn is reported as REJECTED even if a
        completion notification races with the interrupt.
        """

        with self._active_lock:
            thread_id = self._active_thread_id
            turn_id = self._active_turn_id
            if not thread_id or not turn_id:
                return False
            if self._active_interrupt_signalled:
                return True
            self._active_interrupted = True
            self._interrupt_generation += 1
        try:
            self.client.interrupt_turn(thread_id, turn_id)
            with self._active_lock:
                if self._active_turn_id == turn_id:
                    self._active_interrupt_signalled = True
            return True
        except Exception:
            return False

    def guard_profile(self) -> HarnessGuardProfile:
        sandbox = self.sandbox
        approval_policy = self.approval_policy or "on-request"
        handler = getattr(self.client, "server_request_handler", None)
        server_policy = (
            "fail-closed-deny"
            if handler is not None
            else "fail-closed-unsupported-error"
        )
        native_policy = (
            f"codex-sandbox={sandbox or 'unset'};"
            f"approvalPolicy={approval_policy};"
            f"serverRequests={server_policy}"
        )
        if sandbox not in {"workspace-write", "read-only"}:
            return HarnessGuardProfile(
                harness="codex",
                write_mode=str(sandbox or "unset"),
                write_capable=False,
                supported=False,
                reason=(
                    f"codex sandbox mode {sandbox!r} is not a bounded write "
                    "mode; expected 'workspace-write' or 'read-only'"
                ),
                native_policy=native_policy,
            )
        if approval_policy not in {"never", "on-request"}:
            return HarnessGuardProfile(
                harness="codex",
                write_mode=sandbox,
                write_capable=False,
                supported=False,
                reason=(
                    f"codex approval policy {approval_policy!r} is not a "
                    "supported guarded mode"
                ),
                native_policy=native_policy,
            )
        return HarnessGuardProfile(
            harness="codex",
            write_mode=sandbox,
            write_capable=sandbox == "workspace-write",
            supported=True,
            reason=None,
            native_policy=native_policy,
        )

    def thread_id_for_run(self, run_id: str) -> str | None:
        return self._get_thread(run_id)

    def _start_thread(self, workspace: WorkspaceHandle | None) -> str:
        params: dict[str, Any] = {}
        if workspace is not None:
            params["cwd"] = workspace.working_copy
        if self.approval_policy is not None:
            params["approvalPolicy"] = self.approval_policy
        if self.sandbox is not None:
            params["sandbox"] = self.sandbox
        params.update(self.thread_params)
        response = self.client.start_thread(params)
        return str(response["thread"]["id"])

    def _get_thread(self, run_id: str) -> str | None:
        thread_id = self._threads.get(run_id)
        if thread_id is not None:
            return thread_id
        if self.thread_store is not None:
            thread_id = self.thread_store.get_thread(run_id)
            if thread_id is not None:
                self._threads[run_id] = thread_id
        return thread_id

    def _save_thread(self, run_id: str, thread_id: str) -> None:
        self._threads[run_id] = thread_id
        if self.thread_store is not None:
            self.thread_store.save_thread(
                run_id,
                thread_id,
                now=_iso_now(),
            )

    def _prompt(
        self,
        command: dict[str, Any],
        claim: dict[str, Any],
        workspace: WorkspaceHandle | None,
        kind: str,
    ) -> str:
        if self.instruction_provider is not None:
            return self.instruction_provider(command, claim, workspace)
        return DEFAULT_PROMPTS[kind]

    def _result_from_turn(
        self,
        turn: dict[str, Any],
        turn_id: str,
    ) -> HarnessResult:
        status = turn.get("status")
        observed_at = _iso_now()
        if status == "completed":
            return HarnessResult(
                status="APPLIED",
                native_ref=turn_id,
                observed_at=observed_at,
            )
        if status == "interrupted":
            return HarnessResult(
                status="REJECTED",
                native_ref=turn_id,
                reason="turn interrupted",
                observed_at=observed_at,
            )
        if status == "failed":
            error = turn.get("error") or {}
            return HarnessResult(
                status="REJECTED",
                native_ref=turn_id,
                reason=str(error.get("message", "turn failed")),
                observed_at=observed_at,
            )
        return HarnessResult(
            status="UNKNOWN",
            native_ref=turn_id,
            reason=f"turn ended in status {status}",
            observed_at=observed_at,
        )
