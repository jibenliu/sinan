"""Transfer a bounded workspace bundle between authorized takeover nodes."""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from node.core.domain.model import TaskPhase

from ..service.types import (
    Conflict,
    Connection,
    IdGenerator,
    NotFound,
    ServiceError,
    ValidationError,
)
from ..service.values import _digest
from .outbox import OutboxWriter


@dataclass(frozen=True, kw_only=True, repr=False)
class UploadTakeoverBundle:
    takeover_id: str
    format: str
    digest: str
    size: int
    node_id: str
    archive: bytes

    def apply(
        self,
        conn: Connection,
        *,
        ids: IdGenerator,
        write_outbox: OutboxWriter,
        now: datetime,
        now_text: str,
    ) -> dict[str, Any]:
        takeover = conn.execute(
            "SELECT * FROM takeover_requests WHERE takeover_id = ?",
            (self.takeover_id,),
        ).fetchone()
        if takeover is None:
            raise NotFound("takeover not found")
        if takeover["source_node_id"] != self.node_id:
            raise ServiceError(
                "NODE_FORBIDDEN",
                "workspace bundle upload is only allowed for the source node",
                status=403,
            )
        if takeover["state"] != "EXPORT_PENDING":
            raise Conflict(
                "TAKEOVER_STATE",
                f"takeover state is {takeover['state']}; upload requires EXPORT_PENDING",
                status=409,
            )
        task_row = conn.execute(
            "SELECT * FROM tasks WHERE task_id = ?",
            (takeover["task_id"],),
        ).fetchone()
        if task_row is None:
            raise NotFound("task not found")
        target_row = conn.execute(
            "SELECT * FROM nodes WHERE node_id = ?",
            (takeover["target_node_id"],),
        ).fetchone()
        if (
            target_row is None
            or target_row["project_id"] != task_row["project_id"]
        ):
            raise Conflict(
                "TARGET_NODE_UNAVAILABLE",
                "target node is unavailable for this project",
            )
        prior_start = conn.execute(
            """
            SELECT * FROM commands
            WHERE task_id = ? AND run_id = ? AND kind = 'START_RUN'
            ORDER BY rowid DESC
            LIMIT 1
            """,
            (takeover["task_id"], takeover["from_run_id"]),
        ).fetchone()
        start_command_id = ids.new_id("cmd")
        start_digest = _digest(
            {
                "taskId": takeover["task_id"],
                "goalVersion": task_row["goal_version"],
                "takeoverFromRunId": takeover["from_run_id"],
                "takeoverId": self.takeover_id,
                "reason": takeover["reason"],
            }
        )
        conn.execute(
            """
            INSERT INTO commands(
                command_id, task_id, run_id, epoch, kind, expected_phase,
                target_node_id, capability_ref, harness, mode, sop_ref,
                payload_digest, instruction, takeover_from_run_id,
                takeover_id, status, created_at, updated_at
            ) VALUES (?, ?, NULL, NULL, 'START_RUN', ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, 'PENDING', ?, ?)
            """,
            (
                start_command_id,
                takeover["task_id"],
                TaskPhase.QUEUED.value,
                takeover["target_node_id"],
                target_row["capability_ref"] or None,
                target_row["harness"] or None,
                prior_start["mode"] if prior_start else None,
                prior_start["sop_ref"] if prior_start else None,
                start_digest,
                takeover["from_run_id"],
                self.takeover_id,
                now_text,
                now_text,
            ),
        )
        conn.execute(
            """
            INSERT INTO takeover_bundles(
                takeover_id, format, digest, size, archive, created_at,
                cleared_at
            ) VALUES (?, ?, ?, ?, ?, ?, NULL)
            """,
            (
                self.takeover_id,
                self.format,
                self.digest,
                self.size,
                self.archive,
                now_text,
            ),
        )
        cursor = conn.execute(
            """
            UPDATE takeover_requests
            SET state = 'READY', start_command_id = ?,
                bundle_digest = ?, bundle_size = ?, error = NULL,
                updated_at = ?
            WHERE takeover_id = ? AND state = 'EXPORT_PENDING'
            """,
            (
                start_command_id,
                self.digest,
                self.size,
                now_text,
                self.takeover_id,
            ),
        )
        if cursor.rowcount != 1:
            raise Conflict(
                "TAKEOVER_STATE",
                "takeover state changed during upload",
                status=409,
            )
        write_outbox(
            conn,
            "takeover",
            self.takeover_id,
            "TakeoverBundleUploaded",
            {
                "takeoverId": self.takeover_id,
                "taskId": takeover["task_id"],
                "state": "READY",
                "sourceNodeId": takeover["source_node_id"],
                "targetNodeId": takeover["target_node_id"],
                "exportCommandId": takeover["export_command_id"],
                "startCommandId": start_command_id,
                "bundleDigest": self.digest,
                "bundleSize": self.size,
            },
            now,
        )
        write_outbox(
            conn,
            "command",
            start_command_id,
            "CommandQueued",
            {
                "commandId": start_command_id,
                "taskId": takeover["task_id"],
                "kind": "START_RUN",
                "targetNodeId": takeover["target_node_id"],
                "goalVersion": task_row["goal_version"],
                "takeoverFromRunId": takeover["from_run_id"],
                "takeoverId": self.takeover_id,
            },
            now,
        )
        return {
            "takeoverId": self.takeover_id,
            "state": "READY",
            "targetNodeId": takeover["target_node_id"],
            "startCommandId": start_command_id,
            "bundleDigest": self.digest,
            "bundleSize": self.size,
        }


def prepare_upload_takeover_bundle(
    *,
    takeover_bundle_max_bytes: int,
    takeover_id: str,
    format: str,
    digest: str,
    size: int,
    archive_base64: str,
    node_id: str,
) -> UploadTakeoverBundle:
    for name, value in {
        "takeoverId": takeover_id,
        "nodeId": node_id,
        "format": format,
        "digest": digest,
        "archiveBase64": archive_base64,
    }.items():
        if not isinstance(value, str) or not value:
            raise ValidationError(f"{name} is required")
    if format != "tar.gz":
        raise ValidationError("format must be tar.gz")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValidationError("digest must be sha256:<64 lowercase hex>")
    if (
        isinstance(size, bool)
        or not isinstance(size, int)
        or size < 0
    ):
        raise ValidationError("size must be a non-negative integer")
    if size > takeover_bundle_max_bytes:
        raise ValidationError(
            "bundle exceeds maximum allowed size "
            f"({takeover_bundle_max_bytes} bytes)"
        )
    max_base64_chars = ((takeover_bundle_max_bytes + 2) // 3) * 4
    if len(archive_base64) > max_base64_chars + 4:
        raise ValidationError(
            "archiveBase64 exceeds maximum allowed size"
        )
    try:
        archive = base64.b64decode(archive_base64, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValidationError("archiveBase64 must be valid base64") from error
    if len(archive) != size:
        raise ValidationError("size does not match decoded archive")
    if size > takeover_bundle_max_bytes:
        raise ValidationError(
            "bundle exceeds maximum allowed size "
            f"({takeover_bundle_max_bytes} bytes)"
        )
    computed_digest = "sha256:" + hashlib.sha256(archive).hexdigest()
    if digest != computed_digest:
        raise ValidationError("digest does not match archive")
    return UploadTakeoverBundle(
        takeover_id=takeover_id,
        format=format,
        digest=digest,
        size=size,
        node_id=node_id,
        archive=archive,
    )


def download_takeover_bundle(
    conn: Connection,
    *,
    takeover_id: str,
    node_id: str,
) -> dict[str, Any]:
    takeover = conn.execute(
        "SELECT * FROM takeover_requests WHERE takeover_id = ?",
        (takeover_id,),
    ).fetchone()
    if takeover is None:
        raise NotFound("takeover not found")
    if takeover["target_node_id"] != node_id:
        raise ServiceError(
            "NODE_FORBIDDEN",
            "workspace bundle download is only allowed for the target node",
            status=403,
        )
    if takeover["state"] not in {"READY", "CLAIMED"}:
        raise Conflict(
            "TAKEOVER_STATE",
            f"takeover state is {takeover['state']}; bundle download requires READY or CLAIMED",
            status=409,
        )
    bundle = conn.execute(
        "SELECT * FROM takeover_bundles WHERE takeover_id = ?",
        (takeover_id,),
    ).fetchone()
    if bundle is None or bundle["archive"] is None:
        raise Conflict(
            "TAKEOVER_BUNDLE_UNAVAILABLE",
            "workspace bundle archive is no longer available",
            status=409,
        )
    archive = bytes(bundle["archive"])
    return {
        "format": bundle["format"],
        "digest": bundle["digest"],
        "size": bundle["size"],
        "archiveBase64": base64.b64encode(archive).decode("ascii"),
    }
