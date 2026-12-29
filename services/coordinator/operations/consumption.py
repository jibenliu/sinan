"""Consume approval-bound commands exactly once against run and workspace facts."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from ..service.rules import CONSUMPTION_WINDOW_SECONDS
from ..service.types import (
    Conflict,
    Connection,
    IdGenerator,
    KeyReused,
    NotFound,
    ServiceError,
    ValidationError,
)
from ..service.values import _canonical_json, _digest, _iso
from .outbox import OutboxWriter


@dataclass(frozen=True, kw_only=True, repr=False)
class ConsumeCommand:
    command_id: str
    run_id: str
    epoch: int
    observed_workspace_rev: str
    bound_digest: str
    capability_ref: str
    idempotency_key: str
    request_digest: str

    def _approved_facts(self, conn, command):
        approval = conn.execute(
            "SELECT * FROM approvals WHERE approval_id = ?",
            (command["approval_id"],),
        ).fetchone()
        if approval is None:
            raise NotFound("approval not found")
        if approval["state"] != "DECIDED":
            raise Conflict("APPROVAL_NOT_DECIDED", "approval has not been decided")
        if approval["bound_digest"] != self.bound_digest:
            raise ServiceError(
                "BOUND_DIGEST_MISMATCH",
                "boundDigest does not match the approval",
                status=412,
            )
        return json.loads(approval["bound_facts_json"])

    def apply(
        self,
        conn: Connection,
        *,
        ids: IdGenerator,
        write_outbox: OutboxWriter,
        now: datetime,
        now_text: str,
        acceptance=None,
    ) -> dict[str, Any]:
        idem = conn.execute(
            """
            SELECT request_digest, response_json
            FROM idempotency_keys
            WHERE scope = 'A4:consume' AND idempotency_key = ?
            """,
            (self.idempotency_key,),
        ).fetchone()
        if idem is not None:
            if idem["request_digest"] != self.request_digest:
                raise KeyReused()
            return json.loads(idem["response_json"])

        command = conn.execute(
            "SELECT * FROM commands WHERE command_id = ?",
            (self.command_id,),
        ).fetchone()
        if command is None:
            raise NotFound("command not found")
        rework = command["kind"] == "REWORK_CANDIDATE" and acceptance is not None
        if command["approval_id"] is None and not rework:
            raise Conflict(
                "COMMAND_NOT_AUTHORIZED",
                "command is not bound to an approval",
            )
        if command["run_id"] != self.run_id or command["epoch"] != self.epoch:
            raise Conflict("COMMAND_BINDING", "consumption does not match command run/epoch")

        if command["consumed_at"] is not None:
            same_inputs = (
                command["consumption_observed_workspace_rev"]
                == self.observed_workspace_rev
                and command["consumption_bound_digest"] == self.bound_digest
                and command["consumption_capability_ref"] == self.capability_ref
            )
            if not same_inputs:
                raise Conflict(
                    "COMMAND_ALREADY_CONSUMED",
                    "command was already consumed with different bound facts",
                )
            response = {
                "commandId": self.command_id,
                "taskId": command["task_id"],
                "runId": command["run_id"],
                "epoch": str(command["epoch"]),
                "consumptionId": command["consumption_id"],
                "validUntil": command["consumption_valid_until"],
                "consumedAt": command["consumed_at"],
            }
            conn.execute(
                """
                INSERT INTO idempotency_keys(
                    scope, idempotency_key, request_digest, response_json,
                    resource_id, created_at, updated_at
                ) VALUES ('A4:consume', ?, ?, ?, ?, ?, ?)
                """,
                (
                    self.idempotency_key,
                    self.request_digest,
                    _canonical_json(response),
                    self.command_id,
                    now_text,
                    now_text,
                ),
            )
            return response

        if command["status"] != "ACCEPTED":
            raise Conflict("COMMAND_NOT_CLAIMED", "command must be claimed before consumption")
        if rework:
            from ..acceptance.automation import consume
            bound_facts = consume(acceptance, conn, command, self, now)
        else:
            bound_facts = self._approved_facts(conn, command)
        if bound_facts.get("workspaceRev") != self.observed_workspace_rev:
            raise ServiceError(
                "WORKSPACE_CHANGED",
                "observed workspace revision does not match the bound facts",
                status=412,
            )
        bound_capability = bound_facts.get("capabilityRef")
        if isinstance(bound_capability, str) and bound_capability != self.capability_ref:
            raise ServiceError(
                "CAPABILITY_STALE",
                "capability snapshot does not match the approval",
                status=412,
            )
        if command["capability_ref"] is not None and command["capability_ref"] != self.capability_ref:
            raise ServiceError(
                "CAPABILITY_STALE",
                "capability snapshot does not match the command",
                status=412,
            )

        consumption_id = ids.new_id("consumption")
        valid_until = now + timedelta(seconds=CONSUMPTION_WINDOW_SECONDS)
        cursor = conn.execute(
            """
            UPDATE commands
            SET consumed_at = ?, consumption_valid_until = ?, consumption_id = ?,
                consumption_observed_workspace_rev = ?,
                consumption_bound_digest = ?, consumption_capability_ref = ?,
                updated_at = ?
            WHERE command_id = ? AND consumed_at IS NULL
            """,
            (
                now_text,
                _iso(valid_until),
                consumption_id,
                self.observed_workspace_rev,
                self.bound_digest,
                self.capability_ref,
                now_text,
                self.command_id,
            ),
        )
        if cursor.rowcount != 1:
            raise Conflict("COMMAND_ALREADY_CONSUMED", "command was consumed concurrently")
        response = {
            "commandId": self.command_id,
            "taskId": command["task_id"],
            "runId": self.run_id,
            "epoch": str(self.epoch),
            "consumptionId": consumption_id,
            "validUntil": _iso(valid_until),
            "consumedAt": now_text,
        }
        write_outbox(
            conn,
            "command",
            self.command_id,
            "CommandConsumed",
            {
                "commandId": self.command_id,
                "taskId": command["task_id"],
                "runId": self.run_id,
                "epoch": self.epoch,
                "consumptionId": consumption_id,
                "validUntil": _iso(valid_until),
            },
            now,
        )
        conn.execute(
            """
            INSERT INTO idempotency_keys(
                scope, idempotency_key, request_digest, response_json,
                resource_id, created_at, updated_at
            ) VALUES ('A4:consume', ?, ?, ?, ?, ?, ?)
            """,
            (
                self.idempotency_key,
                self.request_digest,
                _canonical_json(response),
                self.command_id,
                now_text,
                now_text,
            ),
        )
        return response


def prepare_consume_command(
    *,
    command_id: str,
    run_id: str,
    epoch: int,
    observed_workspace_rev: str,
    bound_digest: str,
    capability_ref: str,
    idempotency_key: str,
) -> ConsumeCommand:
    for name, value in {
        "commandId": command_id,
        "runId": run_id,
        "observedWorkspaceRev": observed_workspace_rev,
        "boundDigest": bound_digest,
        "capabilityRef": capability_ref,
        "Idempotency-Key": idempotency_key,
    }.items():
        if not isinstance(value, str) or not value:
            raise ValidationError(f"{name} is required")

    request_digest = _digest(
        {
            "commandId": command_id,
            "runId": run_id,
            "epoch": epoch,
            "observedWorkspaceRev": observed_workspace_rev,
            "boundDigest": bound_digest,
            "capabilityRef": capability_ref,
        }
    )
    return ConsumeCommand(
        command_id=command_id,
        run_id=run_id,
        epoch=epoch,
        observed_workspace_rev=observed_workspace_rev,
        bound_digest=bound_digest,
        capability_ref=capability_ref,
        idempotency_key=idempotency_key,
        request_digest=request_digest,
    )
