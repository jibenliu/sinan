"""Node heartbeats, pairing and device revocation."""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from ..service.rules import LEASE_SECONDS
from ..queries.projects import project_registration
from ..service.types import (
    Conflict,
    Connection,
    Expired,
    Forbidden,
    IdGenerator,
    KeyReused,
    NotFound,
    ServiceError,
    ValidationError,
)
from ..service.values import _canonical_json, _digest, _iso, _parse_time
from .outbox import OutboxWriter


def _device_binding(row: Any) -> dict[str, Any]:
    return {
        "deviceId": row["device_id"],
        "owner": row["owner"],
        "status": row["status"],
        "bindingRev": str(row["binding_rev"]),
        "scope": json.loads(row["scope_json"]),
    }


def _parse_duration_seconds(value: str) -> int:
    match = re.fullmatch(r"(\d+)([smhd])", value.strip())
    if match is None:
        raise ValidationError("expiresIn must look like 10m or 1h")
    amount = int(match.group(1))
    if amount <= 0:
        raise ValidationError("expiresIn must be positive")
    factors = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    return amount * factors[match.group(2)]


def heartbeat(
    conn: Connection,
    *,
    node_id: str,
    device_version: str,
    capabilities: list[dict[str, Any]],
    current_lease: dict[str, Any],
    last_cursor: str,
    project_id: str | None,
    harness: str | None,
    capability_ref: str | None,
    now: datetime,
    now_text: str,
) -> dict[str, Any]:
    # A node's project binding is immutable once set. A heartbeat must never
    # re-home an existing worker (and its workspace) under another project,
    # and a registered project only accepts heartbeats from its own worker.
    existing_node = conn.execute(
        "SELECT project_id FROM nodes WHERE node_id = ?",
        (node_id,),
    ).fetchone()
    if (
        existing_node is not None
        and existing_node["project_id"]
        and project_id
        and existing_node["project_id"] != project_id
    ):
        raise Conflict(
            "NODE_PROJECT_MISMATCH",
            f"node {node_id} is bound to another project",
        )
    effective_project = (
        existing_node["project_id"]
        if existing_node is not None and existing_node["project_id"]
        else project_id
    )
    if effective_project:
        registration = project_registration(conn, effective_project)
        if registration is not None:
            if registration["removed_at"] is not None:
                raise Conflict(
                    "PROJECT_REMOVED",
                    "project has been removed and no longer accepts node heartbeats",
                )
            if registration["worker_node_id"] != node_id:
                raise Conflict(
                    "NODE_PROJECT_MISMATCH",
                    "project is bound to another worker node",
                )
    conn.execute(
        """
        INSERT INTO nodes(
            node_id, project_id, harness, capability_ref, capabilities_json,
            device_version, last_seen, last_cursor, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(node_id) DO UPDATE SET
            project_id = COALESCE(nodes.project_id, excluded.project_id),
            harness = COALESCE(excluded.harness, nodes.harness),
            capability_ref = CASE
                WHEN excluded.capability_ref != ''
                    THEN excluded.capability_ref
                ELSE nodes.capability_ref
            END,
            capabilities_json = excluded.capabilities_json,
            device_version = excluded.device_version,
            last_seen = excluded.last_seen,
            last_cursor = excluded.last_cursor,
            updated_at = excluded.updated_at
        """,
        (
            node_id,
            project_id,
            harness,
            capability_ref or "",
            _canonical_json(capabilities),
            device_version,
            now_text,
            last_cursor,
            now_text,
            now_text,
        ),
    )

    lease_renewal: dict[str, Any] = {
        "renewed": False,
        "reason": "NO_LEASE",
    }
    if current_lease:
        task_id = current_lease.get("taskId")
        run_id = current_lease.get("runId")
        epoch_raw = current_lease.get("epoch")
        if not task_id or not run_id or epoch_raw is None:
            raise ValidationError(
                "currentLease requires taskId, runId and epoch"
            )
        try:
            epoch = int(epoch_raw)
        except (TypeError, ValueError) as error:
            raise ValidationError("currentLease.epoch must be an integer") from error
        lease = conn.execute(
            "SELECT * FROM leases WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        if (
            lease is None
            or lease["holder"] != node_id
            or lease["run_id"] != run_id
            or lease["epoch"] != epoch
        ):
            raise Conflict(
                "LEASE_INVALID",
                "lease renewal does not match the node, run or epoch",
            )
        binding = conn.execute(
            "SELECT run_id, activation_ref FROM acceptance_lease_bindings WHERE task_id=?",
            (task_id,),
        ).fetchone()
        if binding and (
            binding["run_id"] != run_id or _parse_time(lease["expires_at"]) <= now
            or current_lease.get("activationRef") != binding["activation_ref"]
        ):
            raise Conflict("LEASE_INVALID", "acceptance activation is stale")
        expires_at = now + timedelta(seconds=LEASE_SECONDS)
        conn.execute(
            """
            UPDATE leases
            SET expires_at = ?, last_ack = ?, updated_at = ?
            WHERE task_id = ? AND holder = ? AND run_id = ? AND epoch = ?
            """,
            (
                _iso(expires_at),
                now_text,
                now_text,
                task_id,
                node_id,
                run_id,
                epoch,
            ),
        )
        lease_renewal = {
            "renewed": True,
            **({"activationRef": binding["activation_ref"]} if binding else {}),
            "taskId": task_id,
            "runId": run_id,
            "epoch": str(epoch),
            "expiresAt": _iso(expires_at),
        }
    node_row = conn.execute(
        "SELECT project_id FROM nodes WHERE node_id = ?",
        (node_id,),
    ).fetchone()
    revoked_devices: list[str] = []
    if node_row is not None and node_row["project_id"]:
        device_rows = conn.execute(
            """
            SELECT device_id FROM devices
            WHERE project_id = ? AND status = 'REVOKED'
            ORDER BY device_id
            """,
            (node_row["project_id"],),
        ).fetchall()
        revoked_devices = [row["device_id"] for row in device_rows]
    return {
        "serverTime": now_text,
        "revokedDevices": revoked_devices,
        "leaseRenewal": lease_renewal,
    }


@dataclass(frozen=True, kw_only=True, repr=False)
class CreatePairing:
    project_id: str
    desktop_identity: str
    idempotency_key: str
    request_digest: str
    duration: int

    def apply(
        self,
        conn: Connection,
        *,
        ids: IdGenerator,
        write_outbox: OutboxWriter,
        now: datetime,
        now_text: str,
    ) -> dict[str, Any]:
        idem = conn.execute(
            """
            SELECT request_digest, response_json
            FROM idempotency_keys
            WHERE scope = 'P0a:create_pairing' AND idempotency_key = ?
            """,
            (self.idempotency_key,),
        ).fetchone()
        if idem is not None:
            if idem["request_digest"] != self.request_digest:
                raise KeyReused()
            return json.loads(idem["response_json"])
        pairing_id = ids.new_id("pairing")
        ticket = uuid.uuid4().hex
        expires_at = now + timedelta(seconds=self.duration)
        conn.execute(
            """
            INSERT INTO pairings(
                pairing_id, project_id, desktop_identity, ticket,
                expires_at, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'PENDING', ?, ?)
            """,
            (
                pairing_id,
                self.project_id,
                self.desktop_identity,
                ticket,
                _iso(expires_at),
                now_text,
                now_text,
            ),
        )
        response = {
            "pairingId": pairing_id,
            "ticket": ticket,
            "expiresAt": _iso(expires_at),
        }
        write_outbox(
            conn,
            "pairing",
            pairing_id,
            "PairingCreated",
            {
                "pairingId": pairing_id,
                "projectId": self.project_id,
                "expiresAt": _iso(expires_at),
            },
            now,
        )
        conn.execute(
            """
            INSERT INTO idempotency_keys(
                scope, idempotency_key, request_digest, response_json,
                resource_id, created_at, updated_at
            ) VALUES ('P0a:create_pairing', ?, ?, ?, ?, ?, ?)
            """,
            (
                self.idempotency_key,
                self.request_digest,
                _canonical_json(response),
                pairing_id,
                now_text,
                now_text,
            ),
        )
        return response


def prepare_create_pairing(
    *,
    project_id: str,
    desktop_identity: str,
    expires_in: str,
    idempotency_key: str,
) -> CreatePairing:
    for name, value in {
        "projectId": project_id,
        "desktopIdentity": desktop_identity,
        "expiresIn": expires_in,
        "Idempotency-Key": idempotency_key,
    }.items():
        if not isinstance(value, str) or not value:
            raise ValidationError(f"{name} is required")
    duration = _parse_duration_seconds(expires_in)
    request_digest = _digest(
        {
            "projectId": project_id,
            "desktopIdentity": desktop_identity,
            "expiresIn": expires_in,
        }
    )
    return CreatePairing(
        project_id=project_id,
        desktop_identity=desktop_identity,
        idempotency_key=idempotency_key,
        request_digest=request_digest,
        duration=duration,
    )


@dataclass(frozen=True, kw_only=True, repr=False)
class ConfirmPairing:
    pairing_id: str
    ticket: str
    mobile_identity: str
    confirmation: dict[str, Any]
    idempotency_key: str
    request_digest: str

    def apply(
        self,
        conn: Connection,
        *,
        ids: IdGenerator,
        write_outbox: OutboxWriter,
        now: datetime,
        now_text: str,
    ) -> dict[str, Any]:
        idem = conn.execute(
            """
            SELECT request_digest, response_json
            FROM idempotency_keys
            WHERE scope = 'P0b:confirm_pairing' AND idempotency_key = ?
            """,
            (self.idempotency_key,),
        ).fetchone()
        if idem is not None:
            if idem["request_digest"] != self.request_digest:
                raise KeyReused()
            return json.loads(idem["response_json"])
        pairing = conn.execute(
            "SELECT * FROM pairings WHERE ticket = ?",
            (self.ticket,),
        ).fetchone()
        if pairing is None or pairing["pairing_id"] != self.pairing_id:
            raise NotFound("pairing not found")
        if pairing["status"] != "PENDING":
            raise Conflict("PAIRING_FINAL", "pairing was already confirmed")
        if now >= _parse_time(pairing["expires_at"]):
            raise Expired("pairing has expired")
        device_id = ids.new_id("device")
        scope = self.confirmation.get("scope", self.confirmation)
        conn.execute(
            """
            INSERT INTO devices(
                device_id, project_id, owner, status, binding_rev,
                scope_json, desktop_identity, pairing_id,
                revoked_reason, revoked_at, created_at, updated_at
            ) VALUES (?, ?, ?, 'ACTIVE', 1, ?, ?, ?, NULL, NULL, ?, ?)
            """,
            (
                device_id,
                pairing["project_id"],
                self.mobile_identity,
                _canonical_json(scope),
                pairing["desktop_identity"],
                self.pairing_id,
                now_text,
                now_text,
            ),
        )
        conn.execute(
            """
            UPDATE pairings SET status = 'CONFIRMED', updated_at = ?
            WHERE pairing_id = ? AND status = 'PENDING'
            """,
            (now_text, self.pairing_id),
        )
        device = conn.execute(
            "SELECT * FROM devices WHERE device_id = ?",
            (device_id,),
        ).fetchone()
        response = _device_binding(device)
        write_outbox(
            conn,
            "device",
            device_id,
            "DeviceBound",
            {
                "deviceId": device_id,
                "pairingId": self.pairing_id,
                "owner": self.mobile_identity,
                "bindingRev": "1",
            },
            now,
        )
        conn.execute(
            """
            INSERT INTO idempotency_keys(
                scope, idempotency_key, request_digest, response_json,
                resource_id, created_at, updated_at
            ) VALUES ('P0b:confirm_pairing', ?, ?, ?, ?, ?, ?)
            """,
            (
                self.idempotency_key,
                self.request_digest,
                _canonical_json(response),
                device_id,
                now_text,
                now_text,
            ),
        )
        return response


def prepare_confirm_pairing(
    *,
    enforce_pairing_identity: bool,
    pairing_id: str,
    ticket: str,
    mobile_identity: str,
    confirmation: dict[str, Any],
    idempotency_key: str,
    authenticated_subject: str | None,
) -> ConfirmPairing:
    for name, value in {
        "pairingId": pairing_id,
        "ticket": ticket,
        "mobileIdentity": mobile_identity,
        "Idempotency-Key": idempotency_key,
    }.items():
        if not isinstance(value, str) or not value:
            raise ValidationError(f"{name} is required")
    if not isinstance(confirmation, dict):
        raise ValidationError("confirmation must be an object")
    if enforce_pairing_identity:
        if not authenticated_subject:
            raise ServiceError(
                "UNAUTHENTICATED",
                "pairing confirmation requires an authenticated subject",
                status=401,
            )
        if mobile_identity != authenticated_subject:
            raise Forbidden(
                "mobileIdentity must match the authenticated subject"
            )
    request_digest = _digest(
        {
            "pairingId": pairing_id,
            "ticket": ticket,
            "mobileIdentity": mobile_identity,
            "confirmation": confirmation,
        }
    )
    return ConfirmPairing(
        pairing_id=pairing_id,
        ticket=ticket,
        mobile_identity=mobile_identity,
        confirmation=confirmation,
        idempotency_key=idempotency_key,
        request_digest=request_digest,
    )


@dataclass(frozen=True, kw_only=True, repr=False)
class RevokeDevice:
    device_id: str
    expected_device_rev: str
    reason: str
    actor: str
    idempotency_key: str
    request_digest: str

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
            WHERE scope = 'P0c:revoke_device' AND idempotency_key = ?
            """,
            (self.idempotency_key,),
        ).fetchone()
        if idem is not None:
            if idem["request_digest"] != self.request_digest:
                raise KeyReused()
            return json.loads(idem["response_json"])
        device = conn.execute(
            "SELECT * FROM devices WHERE device_id = ?",
            (self.device_id,),
        ).fetchone()
        if device is None:
            raise NotFound("device not found")
        if device["owner"] != self.actor:
            raise Forbidden("device is owned by another subject")
        try:
            expected = int(self.expected_device_rev)
        except ValueError as error:
            raise Conflict(
                "REV_CONFLICT",
                "expectedDeviceRev is not a revision",
            ) from error
        if expected != device["binding_rev"]:
            raise Conflict("REV_CONFLICT", "device binding revision changed")
        if device["status"] == "REVOKED":
            response = _device_binding(device)
        else:
            new_rev = device["binding_rev"] + 1
            conn.execute(
                """
                UPDATE devices
                SET status = 'REVOKED', binding_rev = ?,
                    revoked_reason = ?, revoked_at = ?, updated_at = ?
                WHERE device_id = ? AND binding_rev = ?
                """,
                (
                    new_rev,
                    self.reason,
                    now_text,
                    now_text,
                    self.device_id,
                    device["binding_rev"],
                ),
            )
            device = conn.execute(
                "SELECT * FROM devices WHERE device_id = ?",
                (self.device_id,),
            ).fetchone()
            response = _device_binding(device)
            write_outbox(
                conn,
                "device",
                self.device_id,
                "DeviceRevoked",
                {
                    "deviceId": self.device_id,
                    "bindingRev": str(new_rev),
                    "reason": self.reason,
                },
                now,
            )
        pending_approvals = conn.execute(
            """
            SELECT a.approval_id, a.task_id
            FROM approvals a
            JOIN tasks t ON t.task_id = a.task_id
            WHERE t.creator = ? AND t.project_id = ? AND a.state = 'PENDING'
            """,
            (device["owner"], device["project_id"]),
        ).fetchall()
        for approval_row in pending_approvals:
            cursor = conn.execute(
                """
                UPDATE approvals
                SET state = 'REVOKED', approval_rev = approval_rev + 1,
                    actor = ?, choice = NULL, updated_at = ?
                WHERE approval_id = ? AND state = 'PENDING'
                """,
                (
                    self.actor,
                    now_text,
                    approval_row["approval_id"],
                ),
            )
            if cursor.rowcount == 1:
                write_outbox(
                    conn,
                    "approval",
                    approval_row["approval_id"],
                    "ApprovalRevoked",
                    {
                        "approvalId": approval_row["approval_id"],
                        "taskId": approval_row["task_id"],
                        "reason": self.reason,
                    },
                    now,
                )
        conn.execute(
            """
            INSERT INTO idempotency_keys(
                scope, idempotency_key, request_digest, response_json,
                resource_id, created_at, updated_at
            ) VALUES ('P0c:revoke_device', ?, ?, ?, ?, ?, ?)
            """,
            (
                self.idempotency_key,
                self.request_digest,
                _canonical_json(response),
                self.device_id,
                now_text,
                now_text,
            ),
        )
        return response


def prepare_revoke_device(
    *,
    device_id: str,
    expected_device_rev: str,
    reason: str,
    actor: str,
    idempotency_key: str,
) -> RevokeDevice:
    for name, value in {
        "deviceId": device_id,
        "expectedDeviceRev": expected_device_rev,
        "reason": reason,
        "actor": actor,
        "Idempotency-Key": idempotency_key,
    }.items():
        if not isinstance(value, str) or not value:
            raise ValidationError(f"{name} is required")
    request_digest = _digest(
        {
            "deviceId": device_id,
            "expectedDeviceRev": expected_device_rev,
            "reason": reason,
            "actor": actor,
        }
    )
    return RevokeDevice(
        device_id=device_id,
        expected_device_rev=expected_device_rev,
        reason=reason,
        actor=actor,
        idempotency_key=idempotency_key,
        request_digest=request_digest,
    )
