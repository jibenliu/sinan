"""Stage events on the caller's transaction."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from ..service.types import Connection
from ..service.values import _canonical_json, _iso


class OutboxWriter(Protocol):
    def __call__(
        self,
        conn: Connection,
        aggregate_type: str,
        aggregate_id: str,
        event_type: str,
        payload: dict[str, Any],
        now: datetime,
        /,
    ) -> None: ...


def _insert_outbox(
    conn: Connection,
    aggregate_type: str,
    aggregate_id: str,
    event_type: str,
    payload: dict[str, Any],
    now: datetime,
) -> None:
    task_id = payload.get("taskId")
    if not isinstance(task_id, str) and aggregate_type == "task":
        task_id = aggregate_id
    conn.execute(
        """
        INSERT INTO outbox(
            aggregate_type, aggregate_id, event_type, payload_json, task_id,
            status, created_at
        ) VALUES (?, ?, ?, ?, ?, 'PENDING', ?)
        """,
        (
            aggregate_type,
            aggregate_id,
            event_type,
            _canonical_json(payload),
            task_id if isinstance(task_id, str) else None,
            _iso(now),
        ),
    )
