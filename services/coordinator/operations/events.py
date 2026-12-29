"""Ingest E1 run events and report gaps and late epochs."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..service.types import Conflict, Connection, KeyReused, NotFound, ValidationError
from ..service.values import _canonical_json, _digest
from .outbox import OutboxWriter


def _stream_state(seqs: list[int]) -> tuple[str, list[dict[str, str]]]:
    if not seqs:
        return "0", []
    present = set(seqs)
    max_seq = max(present)
    missing_ranges: list[dict[str, str]] = []
    start: int | None = None
    for seq in range(0, max_seq + 1):
        if seq not in present:
            if start is None:
                start = seq
        elif start is not None:
            missing_ranges.append({"from": str(start), "to": str(seq - 1)})
            start = None
    if start is not None:
        missing_ranges.append({"from": str(start), "to": str(max_seq)})
    contiguous = -1
    while contiguous + 1 in present:
        contiguous += 1
    return str(max(contiguous, 0)), missing_ranges


@dataclass(frozen=True, kw_only=True, repr=False)
class IngestEvents:
    run_id: str
    stream_id: str
    events: list[dict[str, Any]]
    idempotency_key: str
    request_digest: str
    request_epoch: int

    def apply(
        self,
        conn: Connection,
        *,
        write_outbox: OutboxWriter,
        now: datetime,
        now_text: str,
    ) -> dict[str, Any]:
        idem = conn.execute(
            """
            SELECT request_digest, response_json
            FROM idempotency_keys
            WHERE scope = 'E1:ingest_events' AND idempotency_key = ?
            """,
            (self.idempotency_key,),
        ).fetchone()
        if idem is not None:
            if idem["request_digest"] != self.request_digest:
                raise KeyReused()
            return json.loads(idem["response_json"])

        run = conn.execute(
            "SELECT * FROM runs WHERE run_id = ?",
            (self.run_id,),
        ).fetchone()
        if run is None:
            raise NotFound("run not found")
        task_row = conn.execute(
            "SELECT * FROM tasks WHERE task_id = ?",
            (run["task_id"],),
        ).fetchone()
        if task_row is None:
            raise NotFound("task not found")
        late = self.request_epoch != run["epoch"]
        duplicate_ids: list[str] = []

        for event in self.events:
            if not isinstance(event, dict):
                raise ValidationError("each event must be an object")
            for key in (
                "schemaVersion",
                "eventId",
                "kind",
                "taskId",
                "runId",
                "goalVersion",
                "streamId",
                "seq",
                "observedAt",
            ):
                if key not in event:
                    raise ValidationError(f"event.{key} is required")
            if event["schemaVersion"] != "1":
                raise ValidationError("event.schemaVersion must be '1'")
            for key in (
                "eventId",
                "kind",
                "taskId",
                "runId",
                "goalVersion",
                "streamId",
                "observedAt",
            ):
                if not isinstance(event[key], str) or not event[key]:
                    raise ValidationError(f"event.{key} must be a non-empty string")
            if event["taskId"] != run["task_id"]:
                raise ValidationError("event.taskId does not match the run")
            if event["runId"] != self.run_id:
                raise ValidationError("event.runId does not match the run")
            if event["streamId"] != self.stream_id:
                raise ValidationError("event.streamId does not match the request")
            if "epoch" in event:
                try:
                    event_epoch = int(event["epoch"])
                except (TypeError, ValueError) as error:
                    raise ValidationError("event.epoch must be an integer") from error
                if event_epoch != self.request_epoch:
                    raise ValidationError("event.epoch does not match the request")
            try:
                seq = int(event["seq"])
            except (TypeError, ValueError) as error:
                raise ValidationError("event.seq must be an integer") from error
            if seq < 0:
                raise ValidationError("event.seq must be non-negative")
            if event.get("effect") not in {
                None,
                "NONE_CONFIRMED",
                "CHANGED",
                "UNKNOWN",
            }:
                raise ValidationError("event.effect is invalid")

            content = dict(event)
            content.pop("receivedAt", None)
            content_digest = _digest(content)
            existing = conn.execute(
                "SELECT event_id, content_digest FROM run_events WHERE event_id = ?",
                (event["eventId"],),
            ).fetchone()
            if existing is not None:
                if existing["content_digest"] != content_digest:
                    raise Conflict(
                        "EVENT_ID_CONFLICT",
                        "eventId already exists with different content",
                    )
                duplicate_ids.append(event["eventId"])
                continue
            existing_seq = conn.execute(
                """
                SELECT event_id, content_digest FROM run_events
                WHERE run_id = ? AND epoch = ? AND stream_id = ? AND seq = ?
                """,
                (self.run_id, self.request_epoch, self.stream_id, seq),
            ).fetchone()
            if existing_seq is not None:
                if (
                    existing_seq["event_id"] != event["eventId"]
                    or existing_seq["content_digest"] != content_digest
                ):
                    raise Conflict(
                        "EVENT_SEQ_CONFLICT",
                        "same streamId and seq must not carry different content",
                    )
                duplicate_ids.append(event["eventId"])
                continue

            stored = dict(event)
            stored["receivedAt"] = now_text
            conn.execute(
                """
                INSERT INTO run_events(
                    event_id, run_id, task_id, epoch, goal_version,
                    stream_id, seq, kind, effect, call_id, content_digest,
                    payload_json, observed_at, received_at, late
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event["eventId"],
                    self.run_id,
                    task_row["task_id"],
                    self.request_epoch,
                    event["goalVersion"],
                    self.stream_id,
                    seq,
                    event["kind"],
                    event.get("effect"),
                    (
                        event.get("callId")
                        if isinstance(event.get("callId"), str)
                        else None
                    ),
                    content_digest,
                    _canonical_json(stored),
                    event["observedAt"],
                    now_text,
                    1 if late else 0,
                ),
            )

        stream_rows = conn.execute(
            """
            SELECT seq FROM run_events
            WHERE run_id = ? AND epoch = ? AND stream_id = ?
            ORDER BY seq ASC
            """,
            (self.run_id, self.request_epoch, self.stream_id),
        ).fetchall()
        contiguous_seq, missing_ranges = _stream_state(
            [int(row["seq"]) for row in stream_rows]
        )
        response: dict[str, Any] = {
            "contiguousSeq": contiguous_seq,
            "missingRanges": missing_ranges,
            "duplicateIds": duplicate_ids,
        }
        if late:
            response["late"] = True
        write_outbox(
            conn,
            "run",
            self.run_id,
            "EventsIngested",
            {
                "taskId": task_row["task_id"],
                "runId": self.run_id,
                "streamId": self.stream_id,
                "epoch": self.request_epoch,
                "late": late,
                "eventCount": len(self.events),
                "contiguousSeq": contiguous_seq,
            },
            now,
        )
        conn.execute(
            """
            INSERT INTO idempotency_keys(
                scope, idempotency_key, request_digest, response_json,
                resource_id, created_at, updated_at
            ) VALUES ('E1:ingest_events', ?, ?, ?, ?, ?, ?)
            """,
            (
                self.idempotency_key,
                self.request_digest,
                _canonical_json(response),
                self.run_id,
                now_text,
                now_text,
            ),
        )
        return response


def prepare_ingest_events(
    *,
    run_id: str,
    epoch: str,
    stream_id: str,
    events: list[dict[str, Any]],
    idempotency_key: str,
) -> IngestEvents:
    for name, value in {
        "runId": run_id,
        "epoch": epoch,
        "streamId": stream_id,
        "Idempotency-Key": idempotency_key,
    }.items():
        if not isinstance(value, str) or not value:
            raise ValidationError(f"{name} is required")
    if not isinstance(events, list) or not events:
        raise ValidationError("events must be a non-empty array")
    try:
        request_epoch = int(epoch)
    except ValueError as error:
        raise ValidationError("epoch must be an integer") from error
    if request_epoch < 0:
        raise ValidationError("epoch must be non-negative")

    request_digest = _digest(
        {
            "runId": run_id,
            "epoch": request_epoch,
            "streamId": stream_id,
            "events": events,
        }
    )
    return IngestEvents(
        run_id=run_id,
        stream_id=stream_id,
        events=events,
        idempotency_key=idempotency_key,
        request_digest=request_digest,
        request_epoch=request_epoch,
    )
