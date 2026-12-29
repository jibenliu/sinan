"""Validate and register context manifests against the current run."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from ..queries.lookups import _expected_run_plan_ref
from ..service.rules import (
    CONTEXT_MANIFEST_ALLOWED_FIELDS,
    CONTEXT_MANIFEST_INCLUDED_KINDS,
    CONTEXT_MANIFEST_OMISSION_REASONS,
    CONTEXT_MANIFEST_REQUIRED_FIELDS,
)
from ..service.types import (
    Conflict,
    Connection,
    IdGenerator,
    KeyReused,
    NotFound,
    ValidationError,
)
from ..service.values import _canonical_json, _digest, _parse_time


def _context_manifest_digest(manifest: dict[str, Any]) -> str:
    """Canonical digest of a ContextManifest, excluding ``createdAt``.

    Matches the node ContextPolicy ``manifest_digest`` algorithm so a node can
    compare its locally computed digest with the coordinator's stored value.
    """
    return _digest(
        {
            key: value
            for key, value in manifest.items()
            if key != "createdAt"
        }
    )


def _validate_context_manifest(manifest: Any) -> None:
    """Validate the shared ContextManifest v1 contract shape.

    Mirrors ``contracts/context/v1/manifest.schema.json`` and the node
    policy's stdlib self-check: P0 is required (non-empty ``p0Digest`` and
    at least one included evidence entry), renderer/tokenEstimate have
    exact shapes, and unknown properties are rejected rather than silently
    dropped.
    """
    if not isinstance(manifest, dict):
        raise ValidationError("manifest must be an object")
    unknown = sorted(set(manifest) - CONTEXT_MANIFEST_ALLOWED_FIELDS)
    if unknown:
        raise ValidationError(
            "manifest has unknown properties: " + ", ".join(unknown)
        )
    missing = [
        key
        for key in CONTEXT_MANIFEST_REQUIRED_FIELDS
        if key not in manifest
    ]
    if missing:
        raise ValidationError(
            "manifest missing properties: " + ", ".join(missing)
        )
    for key in ("goalVersion", "planRef", "p0Digest"):
        value = manifest[key]
        if not isinstance(value, str) or not value.strip():
            raise ValidationError(
                f"manifest.{key} must be a non-empty string"
            )

    included = manifest["includedEvidence"]
    if not isinstance(included, list) or not included:
        raise ValidationError(
            "manifest.includedEvidence must be a non-empty array"
        )
    for index, entry in enumerate(included):
        if not isinstance(entry, dict):
            raise ValidationError(
                f"manifest.includedEvidence[{index}] must be an object"
            )
        extra = set(entry) - {"kind", "ref", "digest"}
        if extra:
            raise ValidationError(
                f"manifest.includedEvidence[{index}] has unknown properties"
            )
        if entry.get("kind") not in CONTEXT_MANIFEST_INCLUDED_KINDS:
            raise ValidationError(
                f"manifest.includedEvidence[{index}].kind is invalid"
            )
        if (
            not isinstance(entry.get("ref"), str)
            or not entry["ref"].strip()
        ):
            raise ValidationError(
                f"manifest.includedEvidence[{index}].ref is required"
            )
        if "digest" in entry and (
            not isinstance(entry["digest"], str)
            or not entry["digest"].strip()
        ):
            raise ValidationError(
                f"manifest.includedEvidence[{index}].digest must be non-empty"
            )

    omitted = manifest["omittedEntries"]
    if not isinstance(omitted, list):
        raise ValidationError("manifest.omittedEntries must be an array")
    for index, entry in enumerate(omitted):
        if not isinstance(entry, dict):
            raise ValidationError(
                f"manifest.omittedEntries[{index}] must be an object"
            )
        extra = set(entry) - {"ref", "reason"}
        if extra:
            raise ValidationError(
                f"manifest.omittedEntries[{index}] has unknown properties"
            )
        if (
            not isinstance(entry.get("ref"), str)
            or not entry["ref"].strip()
        ):
            raise ValidationError(
                f"manifest.omittedEntries[{index}].ref is required"
            )
        if entry.get("reason") not in CONTEXT_MANIFEST_OMISSION_REASONS:
            raise ValidationError(
                f"manifest.omittedEntries[{index}].reason is invalid"
            )

    summaries = manifest["summarySources"]
    if not isinstance(summaries, list):
        raise ValidationError("manifest.summarySources must be an array")
    for index, entry in enumerate(summaries):
        if not isinstance(entry, dict):
            raise ValidationError(
                f"manifest.summarySources[{index}] must be an object"
            )
        extra = set(entry) - {"ref", "digest"}
        if extra:
            raise ValidationError(
                f"manifest.summarySources[{index}] has unknown properties"
            )
        if (
            not isinstance(entry.get("ref"), str)
            or not entry["ref"].strip()
        ):
            raise ValidationError(
                f"manifest.summarySources[{index}].ref is required"
            )
        if "digest" in entry and (
            not isinstance(entry["digest"], str)
            or not entry["digest"].strip()
        ):
            raise ValidationError(
                f"manifest.summarySources[{index}].digest must be non-empty"
            )

    renderer = manifest["renderer"]
    if not isinstance(renderer, dict) or set(renderer) != {"name", "version"}:
        raise ValidationError(
            "manifest.renderer must contain name and version"
        )
    for key in ("name", "version"):
        if (
            not isinstance(renderer[key], str)
            or not renderer[key].strip()
        ):
            raise ValidationError(
                f"manifest.renderer.{key} must be a non-empty string"
            )

    estimate = manifest["tokenEstimate"]
    if not isinstance(estimate, dict) or set(estimate) != {"method", "value"}:
        raise ValidationError(
            "manifest.tokenEstimate must contain method and value"
        )
    if (
        not isinstance(estimate["method"], str)
        or not estimate["method"].strip()
    ):
        raise ValidationError(
            "manifest.tokenEstimate.method must be a non-empty string"
        )
    value = estimate["value"]
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValidationError(
            "manifest.tokenEstimate.value must be a non-negative integer"
        )

    if "createdAt" in manifest:
        created = manifest["createdAt"]
        if not isinstance(created, str) or not created.strip():
            raise ValidationError(
                "manifest.createdAt must be a non-empty string"
            )
        if "T" not in created:
            raise ValidationError(
                "manifest.createdAt must be an ISO date-time"
            )
        try:
            parsed = _parse_time(created)
        except ValueError as error:
            raise ValidationError(
                "manifest.createdAt must be an ISO date-time"
            ) from error
        if parsed.tzinfo is None:
            raise ValidationError(
                "manifest.createdAt must include a timezone"
            )


@dataclass(frozen=True, kw_only=True, repr=False)
class StoreContextManifest:
    run_id: str
    manifest: dict[str, Any]
    idempotency_key: str
    command_id: str | None
    request_digest: str
    manifest_digest: str
    goal_version: str
    p0_digest: str

    def apply(self, conn: Connection, *, ids: IdGenerator, now_text: str) -> dict[str, Any]:
        idem = conn.execute(
            """
            SELECT request_digest, response_json
            FROM idempotency_keys
            WHERE scope = 'E3:store_context_manifest'
              AND idempotency_key = ?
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
        if self.goal_version != run["goal_version"]:
            raise Conflict(
                "GOAL_VERSION_CONFLICT",
                "manifest goalVersion does not match the run",
            )
        expected_plan_ref = _expected_run_plan_ref(
            conn,
            task_row,
            run,
        )
        if (
            expected_plan_ref is not None
            and self.manifest["planRef"] != expected_plan_ref
        ):
            raise Conflict(
                "PLAN_REF_MISMATCH",
                "manifest planRef does not match the run plan",
            )

        manifest_id = ids.new_id("manifest")
        conn.execute(
            """
            INSERT INTO context_manifests(
                manifest_id, run_id, task_id, command_id, goal_version,
                manifest_json, p0_digest, manifest_digest, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                manifest_id,
                self.run_id,
                task_row["task_id"],
                self.command_id,
                self.goal_version,
                _canonical_json(self.manifest),
                self.p0_digest,
                self.manifest_digest,
                now_text,
            ),
        )
        response = {
            "manifestId": manifest_id,
            "taskId": task_row["task_id"],
            "runId": self.run_id,
            "commandId": self.command_id,
            "goalVersion": self.goal_version,
            "p0Digest": self.p0_digest,
            "manifestDigest": self.manifest_digest,
            "createdAt": now_text,
        }
        conn.execute(
            """
            INSERT INTO idempotency_keys(
                scope, idempotency_key, request_digest, response_json,
                resource_id, created_at, updated_at
            ) VALUES ('E3:store_context_manifest', ?, ?, ?, ?, ?, ?)
            """,
            (
                self.idempotency_key,
                self.request_digest,
                _canonical_json(response),
                manifest_id,
                now_text,
                now_text,
            ),
        )
        return response


def prepare_store_context_manifest(
    *,
    run_id: str,
    manifest: dict[str, Any],
    idempotency_key: str,
    command_id: str | None,
) -> StoreContextManifest:
    for name, value in {
        "runId": run_id,
        "Idempotency-Key": idempotency_key,
    }.items():
        if not isinstance(value, str) or not value:
            raise ValidationError(f"{name} is required")
    if command_id is not None and (
        not isinstance(command_id, str) or not command_id.strip()
    ):
        raise ValidationError("commandId must be a non-empty string")
    _validate_context_manifest(manifest)

    manifest_digest = _context_manifest_digest(manifest)
    # manifest.createdAt is wall-clock metadata excluded from
    # manifestDigest; exclude it from the idempotency payload digest too so
    # a retry that rebuilds the same semantic manifest replays the stored
    # row instead of tripping KEY_REUSED.
    request_digest = _digest(
        {
            "runId": run_id,
            "commandId": command_id,
            "manifest": {
                key: value
                for key, value in manifest.items()
                if key != "createdAt"
            },
        }
    )
    goal_version = manifest["goalVersion"]
    p0_digest = manifest["p0Digest"]
    return StoreContextManifest(
        run_id=run_id,
        manifest=manifest,
        idempotency_key=idempotency_key,
        command_id=command_id,
        request_digest=request_digest,
        manifest_digest=manifest_digest,
        goal_version=goal_version,
        p0_digest=p0_digest,
    )
