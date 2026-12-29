"""Coercion and fail-closed validation of harness execution guard profiles."""

from __future__ import annotations

from typing import Any, Mapping

from node.core.application.guard.common import (
    UNSAFE_WRITE_MODES,
    GuardUnsupportedError,
)
from node.core.application.guard.policy import WritePolicy
from node.core.ports.harness import HarnessGuardProfile


def coerce_guard_profile(raw: Any) -> HarnessGuardProfile:
    if isinstance(raw, HarnessGuardProfile):
        return raw
    if isinstance(raw, Mapping):
        harness = raw.get("harness")
        write_mode = raw.get("writeMode", raw.get("write_mode"))
        write_capable = raw.get("writeCapable", raw.get("write_capable"))
        supported = raw.get("supported", True)
        reason = raw.get("reason")
        native_policy = raw.get("nativePolicy", raw.get("native_policy", ""))
        if not isinstance(harness, str) or not harness.strip():
            raise ValueError("guard profile harness is required")
        if not isinstance(write_mode, str) or not write_mode.strip():
            raise ValueError("guard profile write mode is required")
        if not isinstance(write_capable, bool):
            raise ValueError("guard profile writeCapable must be a boolean")
        if not isinstance(supported, bool):
            raise ValueError("guard profile supported must be a boolean")
        if reason is not None and not isinstance(reason, str):
            raise ValueError("guard profile reason must be a string")
        if not isinstance(native_policy, str):
            raise ValueError("guard profile nativePolicy must be a string")
        return HarnessGuardProfile(
            harness=harness.strip(),
            write_mode=write_mode.strip(),
            write_capable=write_capable,
            supported=supported,
            reason=reason,
            native_policy=native_policy,
        )
    raise ValueError("guard profile must be a HarnessGuardProfile or object")


def harness_guard_profile(
    harness: Any,
) -> tuple[HarnessGuardProfile | None, str | None]:
    getter = getattr(harness, "guard_profile", None)
    if not callable(getter):
        return None, "harness does not declare an execution guard profile"
    try:
        raw = getter()
    except Exception as error:
        return None, f"harness guard profile failed: {error}"
    try:
        return coerce_guard_profile(raw), None
    except Exception as error:
        return None, f"invalid harness guard profile: {error}"


def validate_guard_profile(
    profile: HarnessGuardProfile | None,
    policy: WritePolicy,
    *,
    profile_error: str | None = None,
) -> None:
    if profile is None:
        raise GuardUnsupportedError(
            profile_error or "harness does not declare an execution guard profile"
        )
    if not profile.supported:
        raise GuardUnsupportedError(
            profile.reason
            or f"harness guard profile for {profile.harness} is unsupported"
        )
    harness = profile.harness.strip().lower()
    mode = profile.write_mode.strip()
    mode_lower = mode.lower()
    if mode_lower in UNSAFE_WRITE_MODES:
        raise GuardUnsupportedError(
            f"{harness} write mode {mode!r} is not a bounded write mode"
        )
    if harness == "codex":
        if mode not in {"workspace-write", "read-only"}:
            raise GuardUnsupportedError(
                f"unproven codex sandbox mode {mode!r}; expected "
                "'workspace-write' or 'read-only'"
            )
        if not policy.read_only and mode != "workspace-write":
            raise GuardUnsupportedError(
                "codex sandbox mode 'read-only' cannot write the goal's "
                "allowed scope; use 'workspace-write' for managed writes"
            )
        if mode == "workspace-write" and not profile.write_capable:
            raise GuardUnsupportedError(
                "codex guard profile reports workspace-write but "
                "writeCapable=false"
            )
    elif harness == "claude":
        if mode not in {"acceptEdits", "plan", "default"}:
            raise GuardUnsupportedError(
                f"unproven claude permission mode {mode!r}; expected "
                "'acceptEdits', 'plan' or 'default'"
            )
        if not policy.read_only and mode != "acceptEdits":
            raise GuardUnsupportedError(
                f"claude permission mode {mode!r} cannot write the goal's "
                "allowed scope; use 'acceptEdits' for managed writes"
            )
        if mode == "acceptEdits" and not profile.write_capable:
            raise GuardUnsupportedError(
                "claude guard profile reports acceptEdits but "
                "writeCapable=false"
            )
    else:
        if not policy.read_only and not profile.write_capable:
            raise GuardUnsupportedError(
                f"{harness} guard profile cannot perform managed writes"
            )
