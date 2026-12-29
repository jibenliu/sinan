"""Deterministic, in-process reference adapter for the Sinan HarnessPort.

This module is a **developer reference / conformance fixture only**. It is not
a production harness, does not call a model or a subprocess, does not read or
write the filesystem, and is never a default or builtin ``node.runner --harness``
choice (the builtins remain ``codex|claude`` only). With Registry v0 it can be
selected only as an explicitly registered external manifest for tests/examples.

``ReferenceHarnessAdapter`` demonstrates the optional native cancel/steer
methods with a tiny thread-safe state machine; ``MinimalReferenceHarnessAdapter``
implements only ``execute`` + ``guard_profile`` and therefore takes the
runtime's explicit UNSUPPORTED/degraded paths. See
``docs/adapters.md#adapter-contracts``.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any, Callable

from node.core.ports.harness import (
    STEER_APPLIED,
    STEER_ERROR,
    STEER_STALE,
    ActiveTurnInfo,
    HarnessGuardProfile,
    HarnessResult,
    SteerResult,
)
from node.core.ports.workspace import WorkspaceHandle

REFERENCE_HARNESS = "reference"
_ECHO_PREFIX = "reference echo; no model call"


def _utc_now(clock: Callable[[], datetime] | None = None) -> str:
    value = (clock or (lambda: datetime.now(timezone.utc)))()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _guard_profile() -> HarnessGuardProfile:
    return HarnessGuardProfile(
        harness=REFERENCE_HARNESS,
        write_mode="reference-read-only",
        write_capable=False,
        supported=True,
        native_policy=(
            "in-process reference fake; no filesystem writes; no model, "
            "network or subprocess; test-only"
        ),
    )


def _command_result(
    *,
    kind: Any,
    claim: dict[str, Any],
    prompt: str | None,
    turn_counter: int,
    clock: Callable[[], datetime] | None,
) -> HarnessResult:
    """Return the deterministic echo result for a managed command kind."""

    if kind == "CANCEL_RUN":
        return HarnessResult(
            status="UNKNOWN",
            reason="cancel requires a concurrent turn controller",
            observed_at=_utc_now(clock),
        )
    if kind not in {"START_RUN", "CORRECT", "RETURN_FOR_REVISION"}:
        return HarnessResult(
            status="UNKNOWN",
            reason=f"unsupported command kind for reference harness: {kind}",
            observed_at=_utc_now(clock),
        )
    run_id = claim.get("runId")
    if not run_id:
        return HarnessResult(
            status="UNKNOWN",
            reason="claim has no runId",
            observed_at=_utc_now(clock),
        )
    return HarnessResult(
        status="APPLIED",
        native_ref=f"reference:{run_id}:turn-{turn_counter}",
        reason=f"{_ECHO_PREFIX}; prompt chars={len(prompt or '')}",
        observed_at=_utc_now(clock),
    )


class _ReferenceBase:
    """Shared deterministic state for the reference adapters (no optional methods)."""

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] | None = None,
        **context: Any,
    ) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        self._turn_counter = 0
        self._closed = False
        self._executions: list[dict[str, Any]] = []
        self.last_prompt: str | None = None
        self.last_workspace: WorkspaceHandle | None = None

    @property
    def executions(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._executions]

    def guard_profile(self) -> HarnessGuardProfile:
        return _guard_profile()

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def _record(
        self,
        *,
        kind: Any,
        claim: dict[str, Any],
        prompt: str | None,
    ) -> HarnessResult:
        prompt_text = prompt or ""
        with self._lock:
            if self._closed:
                return HarnessResult(
                    status="UNKNOWN",
                    reason="reference adapter is closed",
                    observed_at=_utc_now(self._clock),
                )
            self._turn_counter += 1
            turn_counter = self._turn_counter
            self.last_prompt = prompt_text
            self._executions.append(
                {
                    "kind": kind,
                    "runId": claim.get("runId"),
                    "promptChars": len(prompt_text),
                    "turn": turn_counter,
                }
            )
        return _command_result(
            kind=kind,
            claim=claim,
            prompt=prompt,
            turn_counter=turn_counter,
            clock=self._clock,
        )


class ReferenceHarnessAdapter(_ReferenceBase):
    """Test-only reference with optional native cancel + steer semantics.

    The optional methods are intentionally small but complete enough to show
    the contract: a steer only applies to the *currently active* simulated
    turn (no queue, no later-turn injection); an interrupt wakes/ends the
    active turn and the original ``execute`` then returns ``REJECTED`` (never
    ``APPLIED``), even though no real model or tool runs. Use ``hold_seconds``
    (or start ``execute`` from another thread and call ``interrupt_current_turn``)
    to observe an active turn.
    """

    harness = REFERENCE_HARNESS

    def __init__(
        self,
        *,
        hold_seconds: float = 0.0,
        clock: Callable[[], datetime] | None = None,
        **context: Any,
    ) -> None:
        super().__init__(clock=clock, **context)
        self.hold_seconds = max(0.0, float(hold_seconds))
        self._active_turn_id: str | None = None
        self._active_started_at: str | None = None
        self._active_interrupted = False
        self._active_wake: threading.Event | None = None

    def supports_native_cancel(self) -> bool:
        return True

    def supports_native_steer(self) -> bool:
        return True

    def has_active_turn(self) -> bool:
        with self._lock:
            return self._active_turn_id is not None

    def active_turn_info(self) -> ActiveTurnInfo | None:
        with self._lock:
            if self._active_turn_id is None:
                return None
            return ActiveTurnInfo(
                turn_id=self._active_turn_id,
                started_at=self._active_started_at or _utc_now(self._clock),
                thread_id=None,
            )

    def active_turn_id(self) -> str | None:
        with self._lock:
            return self._active_turn_id

    def active_turn_started_at(self) -> str | None:
        with self._lock:
            return self._active_started_at

    def execute(
        self,
        *,
        command: dict[str, Any],
        claim: dict[str, Any],
        workspace: WorkspaceHandle | None,
        prompt: str | None = None,
    ) -> HarnessResult:
        kind = command.get("kind")
        if kind == "CANCEL_RUN" or kind not in {
            "START_RUN",
            "CORRECT",
            "RETURN_FOR_REVISION",
        }:
            return self._record(kind=kind, claim=claim, prompt=prompt)
        with self._lock:
            if self._closed:
                return self._record(kind=kind, claim=claim, prompt=prompt)
            self.last_workspace = workspace
            base = self._record(kind=kind, claim=claim, prompt=prompt)
            if base.status != "APPLIED":
                return base
            self._turn_counter = max(self._turn_counter, 1)
            run_id = claim.get("runId")
            turn_id = f"reference-turn-{self._turn_counter}"
            wake = threading.Event()
            self._active_turn_id = turn_id
            self._active_started_at = _utc_now(self._clock)
            self._active_interrupted = False
            self._active_wake = wake
        try:
            if self.hold_seconds > 0:
                wake.wait(self.hold_seconds)
            with self._lock:
                interrupted = self._active_interrupted
                self._active_turn_id = None
                self._active_started_at = None
                self._active_interrupted = False
                self._active_wake = None
            if interrupted:
                return HarnessResult(
                    status="REJECTED",
                    native_ref=turn_id,
                    reason="turn interrupted",
                    observed_at=_utc_now(self._clock),
                )
            return HarnessResult(
                status="APPLIED",
                native_ref=turn_id,
                reason=f"{_ECHO_PREFIX}; prompt chars={len(prompt or '')}",
                observed_at=_utc_now(self._clock),
            )
        except Exception as error:  # pragma: no cover - tiny reference guard
            with self._lock:
                self._active_turn_id = None
                self._active_started_at = None
                self._active_interrupted = False
                self._active_wake = None
            return HarnessResult(
                status="UNKNOWN",
                reason=f"reference harness error: {error}",
                observed_at=_utc_now(self._clock),
            )

    def steer_current_turn(self, instruction: str) -> SteerResult:
        """Deliver a simulated steer only to the active turn; never queue it."""

        if not isinstance(instruction, str) or not instruction.strip():
            return SteerResult(
                status=STEER_ERROR,
                reason="instruction must be a non-empty string",
                observed_at=_utc_now(self._clock),
            )
        with self._lock:
            if self._active_turn_id is None or self._active_interrupted:
                return SteerResult(
                    status=STEER_STALE,
                    reason="no active turn",
                    observed_at=_utc_now(self._clock),
                )
            turn_id = self._active_turn_id
        return SteerResult(
            status=STEER_APPLIED,
            turn_id=turn_id,
            reason=f"{_ECHO_PREFIX}; reference state machine only",
            observed_at=_utc_now(self._clock),
        )

    def interrupt_current_turn(self) -> bool:
        with self._lock:
            if self._active_turn_id is None:
                return False
            self._active_interrupted = True
            if self._active_wake is not None:
                self._active_wake.set()
            return True

    def close(self) -> None:
        with self._lock:
            if self._active_turn_id is not None:
                self._active_interrupted = True
                if self._active_wake is not None:
                    self._active_wake.set()
            self._closed = True


class MinimalReferenceHarnessAdapter(_ReferenceBase):
    """Test-only reference without native steer/cancel (degraded UNSUPPORTED path)."""

    harness = REFERENCE_HARNESS

    def execute(
        self,
        *,
        command: dict[str, Any],
        claim: dict[str, Any],
        workspace: WorkspaceHandle | None,
        prompt: str | None = None,
    ) -> HarnessResult:
        with self._lock:
            self.last_workspace = workspace
        return self._record(kind=command.get("kind"), claim=claim, prompt=prompt)


def reference_adapter_factory(**context: Any) -> ReferenceHarnessAdapter:
    """Factory-contract example for an explicitly registered external harness.

    Registry v0 calls ``entrypoint(**context)`` with dry-run/runner context
    keys; the reference fixture ignores them and performs no I/O/model calls.
    """

    return ReferenceHarnessAdapter()


def minimal_reference_adapter_factory(
    **context: Any,
) -> MinimalReferenceHarnessAdapter:
    return MinimalReferenceHarnessAdapter()
