from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from node.core.ports.workspace import WorkspaceHandle


@dataclass(frozen=True)
class HarnessResult:
    status: str
    native_ref: str | None = None
    reason: str | None = None
    observed_at: str | None = None


@dataclass(frozen=True)
class HarnessGuardProfile:
    """Declared execution-boundary capabilities for a harness configuration.

    The node runtime only allows a managed turn when the harness can declare
    how its write scope is constrained. ``supported=False`` (or a missing
    profile) makes the runtime reject the turn instead of reporting a managed
    write as ``APPLIED``.
    """

    harness: str
    write_mode: str
    write_capable: bool
    supported: bool = True
    reason: str | None = None
    native_policy: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "harness": self.harness,
            "writeMode": self.write_mode,
            "writeCapable": self.write_capable,
            "supported": self.supported,
            "reason": self.reason,
            "nativePolicy": self.native_policy,
        }


STEER_APPLIED = "APPLIED"
STEER_STALE = "STALE"
STEER_UNSUPPORTED = "UNSUPPORTED"
STEER_ERROR = "ERROR"


@dataclass(frozen=True)
class ActiveTurnInfo:
    """Current active turn identity and its UTC wall-clock start time."""

    turn_id: str
    started_at: str
    thread_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "turnId": self.turn_id,
            "startedAt": self.started_at,
            "threadId": self.thread_id,
        }


@dataclass(frozen=True)
class SteerResult:
    """Typed outcome of a native active-turn steer attempt."""

    status: str
    turn_id: str | None = None
    reason: str | None = None
    observed_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "turnId": self.turn_id,
            "reason": self.reason,
            "observedAt": self.observed_at,
        }


class HarnessPort(Protocol):
    """Minimal phase-1 execution boundary for a claimed command.

    A real Codex/Claude adapter can implement this with its native
    startTurn/steer/interrupt lifecycle; the node runtime only needs the
    normalized execution outcome and evidence reference. The runtime passes a
    bounded prompt built by the deterministic ContextPolicy so the manifest
    and the actual model input cannot drift apart.

    Native in-flight cancellation is optional: adapters that can interrupt an
    active turn declare ``supports_native_cancel() -> True`` and implement
    ``interrupt_current_turn() -> bool`` (and optionally ``has_active_turn()``).
    Generic/fake harnesses without those methods keep the explicit
    ``UNSUPPORTED`` control-receipt path.

    Native active-turn steering is optional: adapters that can deliver a
    soft steer to the current turn declare ``supports_native_steer() -> True``
    and implement ``steer_current_turn(instruction) -> SteerResult`` plus
    ``active_turn_info() -> ActiveTurnInfo | None``. Adapters without native
    steer (for example Claude) return an explicit UNSUPPORTED control receipt.
    """

    def execute(
        self,
        *,
        command: dict[str, Any],
        claim: dict[str, Any],
        workspace: WorkspaceHandle | None,
        prompt: str | None = None,
    ) -> HarnessResult: ...

    def guard_profile(self) -> HarnessGuardProfile: ...


def _harness_interrupt_callable(harness: Any) -> Any:
    for name in ("interrupt_current_turn", "cancel_current_turn"):
        candidate = getattr(harness, name, None)
        if callable(candidate):
            return candidate
    return None


def harness_supports_native_cancel(harness: Any) -> bool:
    """Return True when a harness declares native turn cancellation.

    Accepts either a boolean ``supports_native_cancel`` attribute/property or
    a callable capability check. Calling ``interrupt_harness_turn`` on a
    harness that declares the capability but lacks an interrupt method is a
    safe no-op, so generic/fake harnesses that omit the declaration keep the
    explicit UNSUPPORTED path.
    """

    if harness is None:
        return False
    value = getattr(harness, "supports_native_cancel", False)
    if callable(value):
        try:
            value = value()
        except Exception:
            return False
    return bool(value)


def interrupt_harness_turn(harness: Any) -> bool:
    """Signal native cancellation and return whether a turn was signalled."""

    interrupt = _harness_interrupt_callable(harness)
    if interrupt is None:
        return False
    try:
        return bool(interrupt())
    except Exception:
        return False


def harness_has_active_turn(harness: Any) -> bool | None:
    """Return a known active-turn flag, or None when the harness cannot say.

    Adapters that track their active turn implement ``has_active_turn()``;
    callers may attempt an interrupt when the state is unknown.
    """

    checker = getattr(harness, "has_active_turn", None)
    if not callable(checker):
        return None
    try:
        return bool(checker())
    except Exception:
        return None


def harness_supports_native_steer(harness: Any) -> bool:
    """Return True when a harness declares native active-turn steering."""

    if harness is None:
        return False
    value = getattr(harness, "supports_native_steer", False)
    if callable(value):
        try:
            value = value()
        except Exception:
            return False
    return bool(value)


def _call_or_attribute(harness: Any, name: str) -> Any:
    value = getattr(harness, name, None)
    if callable(value):
        try:
            return value()
        except Exception:
            return None
    return value


def _iso_wall_time(value: Any) -> str | None:
    if isinstance(value, datetime):
        normalized = (
            value.replace(tzinfo=timezone.utc)
            if value.tzinfo is None
            else value.astimezone(timezone.utc)
        )
        return normalized.isoformat(timespec="seconds").replace("+00:00", "Z")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _normalize_active_turn(value: Any) -> ActiveTurnInfo | None:
    if value is None:
        return None
    if isinstance(value, ActiveTurnInfo):
        return value
    if isinstance(value, dict):
        turn_id = value.get("turnId", value.get("turn_id"))
        started = value.get(
            "startedAt",
            value.get("started_at", value.get("started")),
        )
        thread = value.get("threadId", value.get("thread_id"))
    elif isinstance(value, (tuple, list)):
        if len(value) < 2:
            return None
        turn_id, started = value[0], value[1]
        thread = value[2] if len(value) > 2 else None
    else:
        return None
    if not isinstance(turn_id, str) or not turn_id:
        return None
    started_at = _iso_wall_time(started)
    if not started_at:
        return None
    return ActiveTurnInfo(
        turn_id=turn_id,
        started_at=started_at,
        thread_id=str(thread) if thread else None,
    )


def harness_active_turn_info(harness: Any) -> ActiveTurnInfo | None:
    """Read the active turn id and UTC start time from a harness adapter.

    Supports ``active_turn_info()`` plus the individual
    ``active_turn_id``/``active_turn_started_at`` methods or attributes so
    fake harnesses can expose only what they need.
    """

    if harness is None:
        return None
    getter = getattr(harness, "active_turn_info", None)
    if callable(getter):
        try:
            info = _normalize_active_turn(getter())
        except Exception:
            info = None
        if info is not None:
            return info
    turn_id = _call_or_attribute(harness, "active_turn_id")
    started = _call_or_attribute(harness, "active_turn_started_at")
    if started is None:
        started = _call_or_attribute(harness, "active_turn_started")
    if started is None:
        started = _call_or_attribute(harness, "turn_started_at")
    thread = _call_or_attribute(harness, "active_thread_id")
    return _normalize_active_turn(
        {
            "turnId": turn_id,
            "startedAt": started,
            "threadId": thread,
        }
    )


def _normalize_steer_status(status: Any) -> str:
    value = str(status or "").strip().upper()
    if value in {"APPLIED", "ACCEPTED", "DELIVERED", "OK"}:
        return STEER_APPLIED
    if value in {"STALE", "REJECTED", "MISMATCH", "EXPIRED"}:
        return STEER_STALE
    if value in {"UNSUPPORTED", "NOT_SUPPORTED"}:
        return STEER_UNSUPPORTED
    return STEER_ERROR


def normalize_steer_result(harness: Any, value: Any) -> SteerResult:
    """Normalize adapter/fake steer return values into ``SteerResult``."""

    if isinstance(value, SteerResult):
        return value
    if isinstance(value, dict):
        status = _normalize_steer_status(
            value.get("status", value.get("result", value.get("outcome")))
        )
        turn_id = value.get("turnId", value.get("turn_id"))
        reason = value.get("reason", value.get("message"))
        observed = value.get("observedAt", value.get("observed_at"))
        return SteerResult(
            status=status,
            turn_id=str(turn_id) if turn_id else None,
            reason=str(reason) if reason is not None else None,
            observed_at=str(observed) if observed is not None else None,
        )
    if isinstance(value, bool):
        if value:
            info = harness_active_turn_info(harness)
            return SteerResult(
                status=STEER_APPLIED,
                turn_id=info.turn_id if info else None,
            )
        return SteerResult(
            status=STEER_STALE,
            reason="harness declined native steer",
        )
    if isinstance(value, str) and value.strip():
        return SteerResult(status=STEER_APPLIED, turn_id=value.strip())
    return SteerResult(
        status=STEER_ERROR,
        reason="steer call returned no usable result",
    )


def steer_harness_turn(harness: Any, instruction: str) -> SteerResult:
    """Deliver a soft steer to a native-capable harness safely.

    Never raises: adapter errors become a typed ``ERROR`` result and adapters
    that do not declare native steer produce ``UNSUPPORTED`` without calling
    any method.
    """

    if not harness_supports_native_steer(harness):
        return SteerResult(
            status=STEER_UNSUPPORTED,
            reason="native turn steering is not supported",
        )
    steer = getattr(harness, "steer_current_turn", None)
    if not callable(steer):
        return SteerResult(
            status=STEER_UNSUPPORTED,
            reason="harness declares steer support without steer_current_turn",
        )
    try:
        raw = steer(instruction)
    except Exception as error:
        return SteerResult(
            status=STEER_ERROR,
            reason=f"steer failed: {error}",
        )
    return normalize_steer_result(harness, raw)
