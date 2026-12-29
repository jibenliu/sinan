"""Shared environment parsing and outbox forwarding for the service mixins.

Dependency-light helpers imported by every mixin module in the ``service``
package so the split does not create circular imports back to the facade.
"""

from __future__ import annotations

import os
from typing import Any


def _env_positive_int(names: tuple[str, ...], default: int) -> int:
    for name in names:
        raw = os.environ.get(name)
        if raw is None or not raw.strip():
            continue
        try:
            value = int(raw.strip())
        except ValueError as error:
            raise ValueError(f"{name} must be a positive integer") from error
        if value <= 0:
            raise ValueError(f"{name} must be a positive integer")
        return value
    return default


def _insert_outbox(*args: Any, **kwargs: Any) -> Any:
    """Forward to ``services.coordinator.service._insert_outbox`` at call time.

    Historically each TaskService write method passed the module-level
    ``_insert_outbox`` bound in the flat ``service.py`` module. Tests
    monkeypatch that attribute on the ``services.coordinator.service``
    facade, so the mixin modules resolve it dynamically from the package
    instead of capturing the original function at import time.
    """
    from .. import service as service_module

    return service_module._insert_outbox(*args, **kwargs)
