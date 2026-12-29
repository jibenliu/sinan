"""Content-addressed evidence artifacts.

Q10 (``GET /v1/tasks/{taskId}/evidence-bundles``) stays a bounded summary
projection. Full assertion payloads and a canonical bundle manifest are also
stored as immutable JSON content addressed by the SHA-256 of their canonical
bytes. Q10 exposes small content references; Q13 serves the full artifact.

Storage sits behind a small port so a future filesystem/object-store backend
can replace the SQLite implementation without changing the HTTP contract or
the Q10 projection.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Mapping, Protocol

from .service.types import Connection, ServiceError, ValidationError
from .service.values import _canonical_json

EVIDENCE_CONTENT_SCHEMA_VERSION = "1"
EVIDENCE_ASSERTION_KIND = "evidence.assertion"
EVIDENCE_BUNDLE_KIND = "evidence.bundle"
EVIDENCE_MEDIA_TYPE = "application/json"
MAX_EVIDENCE_ASSERTION_BYTES = 8 * 1024 * 1024
MAX_EVIDENCE_BUNDLE_BYTES = 32 * 1024 * 1024
CONTENT_REF_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_MAX_KIND_CHARS = 64
_MAX_MEDIA_TYPE_CHARS = 128


@dataclass(frozen=True)
class EvidenceContent:
    content_ref: str
    content_digest: str
    content_kind: str
    media_type: str
    size_bytes: int
    content_json: str
    created_at: str | None = None

    def content_bytes(self) -> bytes:
        return self.content_json.encode("utf-8")

    def metadata(self) -> dict[str, Any]:
        return {
            "contentRef": self.content_ref,
            "contentDigest": self.content_digest,
            "contentSizeBytes": self.size_bytes,
            "contentKind": self.content_kind,
            "contentMediaType": self.media_type,
        }


def content_ref_for_json(value: Any) -> tuple[str, str, int, str]:
    """Return ``(ref, digest, size_bytes, canonical_json)`` for a JSON value."""
    canonical = _canonical_json(value)
    raw = canonical.encode("utf-8")
    ref = hashlib.sha256(raw).hexdigest()
    return ref, f"sha256:{ref}", len(raw), canonical


def assertion_content_object(assertion: Mapping[str, Any]) -> dict[str, Any]:
    """The immutable assertion content is the submitted assertion record."""
    return dict(assertion)


def bundle_content_object(
    *,
    bundle_id: str,
    task_id: str,
    run_id: str,
    goal_version: str,
    plan_ref: str,
    workspace_rev: str,
    bundle_ref: str,
    artifact_ref: str,
    acceptance_eligible: bool,
    digest: str,
    created_at: str,
    assertion_results: list[dict[str, Any]],
    unresolved_effects: list[str],
    missing_assertion_ids: list[str],
) -> dict[str, Any]:
    """Canonical bundle manifest content served by Q13."""
    return {
        "schemaVersion": EVIDENCE_CONTENT_SCHEMA_VERSION,
        "kind": EVIDENCE_BUNDLE_KIND,
        "bundleId": bundle_id,
        "taskId": task_id,
        "runId": run_id,
        "goalVersion": str(goal_version),
        "planRef": plan_ref,
        "workspaceRev": workspace_rev,
        "bundleRef": bundle_ref,
        "artifactRef": artifact_ref,
        "acceptanceEligible": bool(acceptance_eligible),
        "digest": digest,
        "createdAt": created_at,
        "assertionResults": list(assertion_results),
        "unresolvedEffects": list(unresolved_effects),
        "missingAssertionIds": list(missing_assertion_ids),
    }


def _row_keys(row: Any) -> set[str]:
    try:
        return set(row.keys())
    except AttributeError:
        return set()


def _row_json_list(row: Any, column: str) -> list[Any]:
    keys = _row_keys(row)
    if column not in keys:
        return []
    try:
        value = json.loads(row[column])
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def bundle_content_from_row(row: Any) -> dict[str, Any]:
    """Reconstruct the canonical bundle manifest from a legacy bundle row."""
    return bundle_content_object(
        bundle_id=row["bundle_id"],
        task_id=row["task_id"],
        run_id=row["run_id"],
        goal_version=str(row["goal_version"]),
        plan_ref=row["plan_ref"],
        workspace_rev=row["workspace_rev"],
        bundle_ref=row["bundle_ref"],
        artifact_ref=row["artifact_ref"],
        acceptance_eligible=bool(row["acceptance_eligible"]),
        digest=row["digest"],
        created_at=row["created_at"],
        assertion_results=[
            item
            for item in _row_json_list(row, "assertion_results_json")
            if isinstance(item, dict)
        ],
        unresolved_effects=[
            str(item)
            for item in _row_json_list(row, "unresolved_effects_json")
        ],
        missing_assertion_ids=[
            str(item)
            for item in _row_json_list(row, "missing_assertions_json")
        ],
    )


def _table_exists(conn: Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone()
    return row is not None


def evidence_content_tables_exist(conn: Connection) -> bool:
    return _table_exists(conn, "evidence_contents") and _table_exists(
        conn, "evidence_content_refs"
    )


class EvidenceContentStore(Protocol):
    """Storage port for immutable evidence artifacts."""

    def put_json(
        self,
        conn: Connection,
        *,
        value: Any,
        content_kind: str,
        media_type: str = EVIDENCE_MEDIA_TYPE,
        now_text: str,
    ) -> EvidenceContent: ...

    def get(
        self,
        conn: Connection,
        content_ref: str,
    ) -> EvidenceContent | None: ...


class SqliteEvidenceContentStore:
    """SQLite implementation of the content-addressed evidence store."""

    def put_json(
        self,
        conn: Connection,
        *,
        value: Any,
        content_kind: str,
        media_type: str = EVIDENCE_MEDIA_TYPE,
        now_text: str,
    ) -> EvidenceContent:
        if not isinstance(content_kind, str) or not content_kind or len(content_kind) > _MAX_KIND_CHARS:
            raise ValidationError("evidence content kind is invalid")
        if not isinstance(media_type, str) or not media_type or len(media_type) > _MAX_MEDIA_TYPE_CHARS:
            raise ValidationError("evidence media type is invalid")
        if not _table_exists(conn, "evidence_contents"):
            raise ServiceError(
                "EVIDENCE_STORAGE_MISSING",
                "evidence content storage is not initialized",
                status=500,
            )
        ref, digest, size_bytes, canonical = content_ref_for_json(value)
        limit = (
            MAX_EVIDENCE_BUNDLE_BYTES
            if content_kind == EVIDENCE_BUNDLE_KIND
            else MAX_EVIDENCE_ASSERTION_BYTES
        )
        if size_bytes > limit:
            raise ServiceError(
                "EVIDENCE_CONTENT_TOO_LARGE",
                f"{content_kind} content exceeds {limit} bytes",
                status=413,
            )
        existing = self.get(conn, ref)
        if existing is not None:
            if (
                existing.content_kind != content_kind
                or existing.media_type != media_type
                or existing.content_json != canonical
            ):
                raise ServiceError(
                    "EVIDENCE_CONTENT_CONFLICT",
                    "content-addressed evidence metadata conflicts with existing content",
                    status=500,
                )
            return existing
        conn.execute(
            """
            INSERT INTO evidence_contents(
                content_ref, content_digest, content_kind, media_type,
                size_bytes, content_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ref,
                digest,
                content_kind,
                media_type,
                size_bytes,
                canonical,
                now_text,
            ),
        )
        return EvidenceContent(
            content_ref=ref,
            content_digest=digest,
            content_kind=content_kind,
            media_type=media_type,
            size_bytes=size_bytes,
            content_json=canonical,
            created_at=now_text,
        )

    def get(
        self,
        conn: Connection,
        content_ref: str,
    ) -> EvidenceContent | None:
        if not isinstance(content_ref, str) or not CONTENT_REF_PATTERN.fullmatch(
            content_ref
        ):
            raise ValidationError("contentRef is invalid")
        if not _table_exists(conn, "evidence_contents"):
            return None
        row = conn.execute(
            "SELECT * FROM evidence_contents WHERE content_ref = ?",
            (content_ref,),
        ).fetchone()
        if row is None:
            return None
        content_json = row["content_json"]
        raw = content_json.encode("utf-8")
        ref = hashlib.sha256(raw).hexdigest()
        expected_digest = f"sha256:{ref}"
        if (
            ref != content_ref
            or row["content_ref"] != content_ref
            or row["content_digest"] != expected_digest
            or int(row["size_bytes"]) != len(raw)
        ):
            raise ServiceError(
                "EVIDENCE_CONTENT_CORRUPT",
                "stored evidence content failed digest verification",
                status=500,
            )
        if not row["content_kind"] or not row["media_type"]:
            raise ServiceError(
                "EVIDENCE_CONTENT_CORRUPT",
                "stored evidence content metadata is incomplete",
                status=500,
            )
        return EvidenceContent(
            content_ref=row["content_ref"],
            content_digest=row["content_digest"],
            content_kind=row["content_kind"],
            media_type=row["media_type"],
            size_bytes=int(row["size_bytes"]),
            content_json=content_json,
            created_at=row["created_at"],
        )


EVIDENCE_CONTENT_STORE: EvidenceContentStore = SqliteEvidenceContentStore()


def record_bundle_contents(
    conn: Connection,
    *,
    bundle_id: str,
    task_id: str,
    assertion_results: list[dict[str, Any]],
    bundle_content: Mapping[str, Any],
    now_text: str,
    store: EvidenceContentStore | None = None,
) -> None:
    """Persist bundle + assertion artifacts and task-scoped references.

    Called inside the E2 submit transaction so content, references and the
    bundle row commit or roll back together. Legacy databases without the
    migration silently keep the old row-only behavior; Q10 still computes
    deterministic content refs on the fly for those rows.
    """
    if not evidence_content_tables_exist(conn):
        return
    active = store or EVIDENCE_CONTENT_STORE
    bundle_content_record = active.put_json(
        conn,
        value=bundle_content,
        content_kind=EVIDENCE_BUNDLE_KIND,
        now_text=now_text,
    )
    conn.execute(
        """
        INSERT INTO evidence_content_refs(
            bundle_id, task_id, content_role, assertion_index,
            assertion_id, content_ref, created_at
        ) VALUES (?, ?, 'bundle', -1, NULL, ?, ?)
        """,
        (bundle_id, task_id, bundle_content_record.content_ref, now_text),
    )
    for index, assertion in enumerate(assertion_results):
        assertion_record = active.put_json(
            conn,
            value=assertion_content_object(assertion),
            content_kind=EVIDENCE_ASSERTION_KIND,
            now_text=now_text,
        )
        assertion_id = assertion.get("assertionId")
        conn.execute(
            """
            INSERT INTO evidence_content_refs(
                bundle_id, task_id, content_role, assertion_index,
                assertion_id, content_ref, created_at
            ) VALUES (?, ?, 'assertion', ?, ?, ?, ?)
            """,
            (
                bundle_id,
                task_id,
                index,
                assertion_id if isinstance(assertion_id, str) else None,
                assertion_record.content_ref,
                now_text,
            ),
        )
