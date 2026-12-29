from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any, Callable

from node.adapters.claude.client import ClaudeCliClient, ClaudeInterrupted
from node.core.ports.harness import HarnessGuardProfile, HarnessResult
from node.core.ports.workspace import WorkspaceHandle


InstructionProvider = Callable[
    [dict[str, Any], dict[str, Any], WorkspaceHandle | None],
    str,
]
ClientFactory = Callable[[str | None], ClaudeCliClient]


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


class ClaudeCliHarnessAdapter:
    """Claude Code CLI streaming-input adapter for HarnessPort.

    One CLI process is kept per run so turns reuse the same streaming session.
    The CLI is started with explicit permission mode and with interactive
    prompts disabled; a phase-1 write mode therefore needs host isolation and
    an explicit policy configuration.
    """

    def __init__(
        self,
        *,
        client_factory: ClientFactory | None = None,
        instruction_provider: InstructionProvider | None = None,
        permission_mode: str = "plan",
        model: str | None = None,
        extra_args: list[str] | None = None,
        turn_timeout: float = 300.0,
    ) -> None:
        self.client_factory = client_factory or self._default_client
        self.instruction_provider = instruction_provider
        self.permission_mode = permission_mode
        self.model = model
        self.extra_args = list(extra_args or [])
        self.turn_timeout = turn_timeout
        self._clients: dict[str, ClaudeCliClient] = {}
        self._active_lock = threading.Lock()
        self._active_run_id: str | None = None
        self._active_client: ClaudeCliClient | None = None
        self._active_interrupted = False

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
                reason=f"unsupported command kind for Claude harness: {kind}",
                observed_at=_iso_now(),
            )
        client: ClaudeCliClient | None = None
        try:
            client = self._clients.get(run_id)
            if client is None:
                if kind != "START_RUN":
                    return HarnessResult(
                        status="UNKNOWN",
                        reason="session is not known for this run; resume is required",
                        observed_at=_iso_now(),
                    )
                cwd = workspace.working_copy if workspace else None
                client = self.client_factory(cwd)
                self._clients[run_id] = client
            prompt_text = (
                prompt
                if prompt is not None
                else self._prompt(command, claim, workspace, kind)
            )
            with self._active_lock:
                self._active_run_id = run_id
                self._active_client = client
                self._active_interrupted = False
            try:
                client.send_user_message(prompt_text)
                result = client.wait_for_result(timeout=self.turn_timeout)
            except ClaudeInterrupted:
                return self._interrupted_result(client)
            except Exception as error:
                with self._active_lock:
                    interrupted = self._active_interrupted
                if interrupted:
                    return self._interrupted_result(client)
                return HarnessResult(
                    status="UNKNOWN",
                    reason=f"Claude CLI error: {error}",
                    observed_at=_iso_now(),
                )
            with self._active_lock:
                interrupted = self._active_interrupted
            if interrupted:
                return self._interrupted_result(client)
            return self._result_from_message(result, client)
        except Exception as error:
            return HarnessResult(
                status="UNKNOWN",
                reason=f"Claude CLI error: {error}",
                observed_at=_iso_now(),
            )
        finally:
            with self._active_lock:
                if self._active_client is client:
                    self._active_run_id = None
                    self._active_client = None
                    self._active_interrupted = False

    def close(self) -> None:
        with self._active_lock:
            self._active_run_id = None
            self._active_client = None
            self._active_interrupted = False
        for client in self._clients.values():
            client.close()
        self._clients.clear()

    def supports_native_cancel(self) -> bool:
        return True

    def supports_native_steer(self) -> bool:
        # Claude Code has no equivalent active-turn soft-steer protocol:
        # stdin user messages carry no expected turn id and are observed to be
        # queued and executed as a separate follow-up turn after the active
        # turn's result (see docs/adapters.md#claude-steering). STEER_RUN therefore stays
        # explicitly UNSUPPORTED and is never auto-injected into a later turn.
        return False

    def has_active_turn(self) -> bool:
        with self._active_lock:
            return self._active_client is not None

    def cancel_current_turn(self) -> bool:
        return self.interrupt_current_turn()

    def interrupt_current_turn(self) -> bool:
        """SIGINT the CLI process for the active turn, safely and idempotently."""

        with self._active_lock:
            client = self._active_client
            if client is None:
                return False
            self._active_interrupted = True
        interrupt = getattr(client, "interrupt", None)
        if not callable(interrupt):
            return False
        try:
            return bool(interrupt())
        except Exception:
            return False

    def guard_profile(self) -> HarnessGuardProfile:
        mode = self.permission_mode or "plan"
        native_policy = (
            f"claude-permission-mode={mode};"
            "permission-prompts=none;"
            "host-permissions=workspace-read-only-boundary"
        )
        if mode not in {"acceptEdits", "plan", "default"}:
            return HarnessGuardProfile(
                harness="claude",
                write_mode=mode,
                write_capable=False,
                supported=False,
                reason=(
                    f"claude permission mode {mode!r} is not a bounded "
                    "guarded mode; expected 'acceptEdits', 'plan' or 'default'"
                ),
                native_policy=native_policy,
            )
        return HarnessGuardProfile(
            harness="claude",
            write_mode=mode,
            write_capable=mode == "acceptEdits",
            supported=True,
            reason=None,
            native_policy=native_policy,
        )

    def client_for_run(self, run_id: str) -> ClaudeCliClient | None:
        return self._clients.get(run_id)

    def _default_client(self, cwd: str | None) -> ClaudeCliClient:
        return ClaudeCliClient(
            cwd=cwd,
            permission_mode=self.permission_mode,
            model=self.model,
            extra_args=self.extra_args,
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

    def _interrupted_result(self, client: ClaudeCliClient) -> HarnessResult:
        ensure_stopped = getattr(client, "ensure_stopped", None)
        if callable(ensure_stopped):
            try:
                ensure_stopped()
            except Exception:
                pass
        native_ref = str(
            getattr(client, "session_id", "") or ""
        ) or None
        return HarnessResult(
            status="REJECTED",
            native_ref=native_ref,
            reason="turn interrupted",
            observed_at=_iso_now(),
        )

    def _result_from_message(
        self,
        result: dict[str, Any],
        client: ClaudeCliClient,
    ) -> HarnessResult:
        subtype = result.get("subtype")
        is_error = bool(result.get("is_error"))
        native_ref = str(
            result.get("uuid")
            or result.get("session_id")
            or client.session_id
        )
        observed_at = _iso_now()
        if is_error or (subtype is not None and subtype != "success"):
            return HarnessResult(
                status="REJECTED",
                native_ref=native_ref,
                reason=str(
                    result.get("result")
                    or subtype
                    or "Claude turn failed"
                ),
                observed_at=observed_at,
            )
        return HarnessResult(
            status="APPLIED",
            native_ref=native_ref,
            observed_at=observed_at,
        )
