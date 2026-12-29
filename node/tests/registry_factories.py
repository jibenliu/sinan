"""Test-only factories/entrypoints for Adapter Registry v0 tests.

Not discovered by unittest (filename is not ``test_*``). No model, network,
file or subprocess side effects.
"""

from __future__ import annotations

from typing import Any

from node.adapters.reference import ReferenceHarnessAdapter
from node.core.ports.harness import HarnessGuardProfile

LAST_CONTEXT: dict[str, Any] = {}


def recording_factory(**context: Any) -> ReferenceHarnessAdapter:
    LAST_CONTEXT.clear()
    LAST_CONTEXT.update(context)
    return ReferenceHarnessAdapter()


def exploding_factory(**context: Any) -> Any:
    raise RuntimeError("factory boom for registry test")


def wrong_port_factory(**context: Any) -> Any:
    return object()


class _WrongGuardReference(ReferenceHarnessAdapter):
    def guard_profile(self) -> HarnessGuardProfile:
        return HarnessGuardProfile(
            harness="not-reference",
            write_mode="reference-read-only",
            write_capable=False,
            supported=True,
        )


def wrong_guard_factory(**context: Any) -> ReferenceHarnessAdapter:
    return _WrongGuardReference()


class _UnsupportedSteerReference(ReferenceHarnessAdapter):
    def supports_native_steer(self) -> bool:
        return False


def unsupported_steer_factory(**context: Any) -> ReferenceHarnessAdapter:
    return _UnsupportedSteerReference()


def subset_factory(harness: str, manifest: dict[str, Any]) -> ReferenceHarnessAdapter:
    """Explicit-context factory: accepts only two of the documented keys."""

    return ReferenceHarnessAdapter()
