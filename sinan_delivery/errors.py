"""Error types shared by the delivery CLI and library."""

from __future__ import annotations


class DeliveryError(Exception):
    """A user-facing error with no traceback unless debug mode is enabled."""

    def __init__(self, message: str, *, exit_code: int = 1) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.message
