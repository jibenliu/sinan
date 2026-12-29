"""Read-only evidence bundle and context manifest pages."""

from __future__ import annotations

import json
from typing import Any

from ..evidence_content import (
    CONTENT_REF_PATTERN,
    EVIDENCE_ASSERTION_KIND,
    EVIDENCE_BUNDLE_KIND,
    EVIDENCE_CONTENT_STORE,
    EVIDENCE_MEDIA_TYPE,
    MAX_EVIDENCE_ASSERTION_BYTES,
    MAX_EVIDENCE_BUNDLE_BYTES,
    EvidenceContent,
    assertion_content_object,
    bundle_content_from_row,
    content_ref_for_json,
)
from ..service.types import Connection, NotFound, Reader, ServiceError, ValidationError
from ..service.values import _canonical_json
from .lookups import _select_projection_run, _table_exists

MAX_LEGACY_BUNDLE_SCAN = 100


def _bounded_projection_text(
    value: Any,
    max_chars: int = 500,
) -> tuple[str, bool]:
    """Bound projection text, preserving newlines/tabs safely.

    Returns ``(text, truncated)``. CRLF/CR are normalized to LF, tabs and
    newlines are preserved, and other control characters are removed. The
    caller exposes truncation explicitly instead of silently dropping it.
    """
    if value is None:
        return "", False
    if not isinstance(value, str):
        try:
            value = _canonical_json(value)
        except (TypeError, ValueError):
            value = str(value)
    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = "".join(
        ch
        if ch in {"\n", "\t"}
        else ("" if (ord(ch) < 32 or 127 <= ord(ch) <= 159) else ch)
        for ch in normalized
    )
    return cleaned[:max_chars], len(cleaned) > max_chars


def _json_projection_list(raw: Any) -> list[Any]:
    if not isinstance(raw, str) or not raw:
        return []
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return []
    return value if isinstance(value, list) else []


def _stored_content_metadata(row: Any) -> dict[str, Any]:
    return {
        "contentRef": row["content_ref"],
        "contentDigest": row["content_digest"],
        "contentSizeBytes": int(row["size_bytes"]),
        "contentKind": row["content_kind"],
        "contentMediaType": row["media_type"],
    }


def _computed_content_metadata(
    value: Any,
    *,
    content_kind: str,
) -> dict[str, Any]:
    ref, digest, size_bytes, _canonical = content_ref_for_json(value)
    return {
        "contentRef": ref,
        "contentDigest": digest,
        "contentSizeBytes": size_bytes,
        "contentKind": content_kind,
        "contentMediaType": EVIDENCE_MEDIA_TYPE,
    }


def _load_content_maps(
    conn: Connection,
    bundle_ids: list[str],
) -> dict[str, dict[tuple[str, int], dict[str, Any]]]:
    if not bundle_ids:
        return {}
    if not (
        _table_exists(conn, "evidence_contents")
        and _table_exists(conn, "evidence_content_refs")
    ):
        return {}
    placeholders = ", ".join("?" for _ in bundle_ids)
    rows = conn.execute(
        f"""
        SELECT r.bundle_id, r.content_role, r.assertion_index,
               c.content_ref, c.content_digest, c.size_bytes,
               c.content_kind, c.media_type
        FROM evidence_content_refs AS r
        JOIN evidence_contents AS c ON c.content_ref = r.content_ref
        WHERE r.bundle_id IN ({placeholders})
        """,
        tuple(bundle_ids),
    ).fetchall()
    result: dict[str, dict[tuple[str, int], dict[str, Any]]] = {}
    for item in rows:
        result.setdefault(item["bundle_id"], {})[
            (item["content_role"], int(item["assertion_index"]))
        ] = _stored_content_metadata(item)
    return result


def _evidence_bundle_projection(
    row: Any,
    *,
    content_map: dict[tuple[str, int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    content_map = content_map or {}
    raw_assertions = _json_projection_list(row["assertion_results_json"])
    assertions_truncated = len(raw_assertions) > 100
    truncated_any = assertions_truncated
    assertions: list[dict[str, Any]] = []
    for index, item in enumerate(raw_assertions[:100]):
        if not isinstance(item, dict):
            continue
        status = item.get("status")
        if status not in {"PASS", "FAIL", "UNKNOWN"}:
            status = "UNKNOWN"
        field_names = (
            "assertionId",
            "expected",
            "actual",
            "source",
            "evidenceRef",
            "verifierVersion",
        )
        truncated_fields: list[str] = []
        values: dict[str, str] = {}
        for field_name in field_names:
            text, was_truncated = _bounded_projection_text(
                item.get(field_name)
            )
            values[field_name] = text
            if was_truncated:
                truncated_fields.append(field_name)
        if truncated_fields:
            truncated_any = True
        content_metadata = content_map.get(
            ("assertion", index)
        ) or _computed_content_metadata(
            assertion_content_object(item),
            content_kind=EVIDENCE_ASSERTION_KIND,
        )
        assertions.append(
            {
                "assertionId": values["assertionId"],
                "status": status,
                "expected": values["expected"],
                "actual": values["actual"],
                "source": values["source"],
                "evidenceRef": values["evidenceRef"],
                "verifierVersion": values["verifierVersion"],
                **content_metadata,
                "truncatedFields": truncated_fields,
            }
        )
    raw_unresolved = _json_projection_list(row["unresolved_effects_json"])
    unresolved_truncated = len(raw_unresolved) > 100
    unresolved: list[str] = []
    for item in raw_unresolved[:100]:
        text, was_truncated = _bounded_projection_text(item)
        unresolved.append(text)
        if was_truncated:
            unresolved_truncated = True
    raw_missing = _json_projection_list(row["missing_assertions_json"])
    missing_truncated = len(raw_missing) > 100
    missing: list[str] = []
    for item in raw_missing[:100]:
        text, was_truncated = _bounded_projection_text(item)
        missing.append(text)
        if was_truncated:
            missing_truncated = True
    if unresolved_truncated or missing_truncated:
        truncated_any = True
    bundle_content = content_map.get(
        ("bundle", -1)
    ) or _computed_content_metadata(
        bundle_content_from_row(row),
        content_kind=EVIDENCE_BUNDLE_KIND,
    )
    return {
        "bundleId": row["bundle_id"],
        "runId": row["run_id"],
        "goalVersion": str(row["goal_version"]),
        "planRef": row["plan_ref"],
        "workspaceRev": row["workspace_rev"],
        "bundleRef": row["bundle_ref"],
        "artifactRef": row["artifact_ref"],
        "acceptanceEligible": bool(row["acceptance_eligible"]),
        "digest": row["digest"],
        "createdAt": row["created_at"],
        "assertions": assertions,
        "unresolvedEffects": unresolved,
        "missingAssertions": missing,
        **bundle_content,
        "projectionTruncated": truncated_any,
        "assertionsTruncated": assertions_truncated,
        "unresolvedEffectsTruncated": unresolved_truncated,
        "missingAssertionsTruncated": missing_truncated,
    }


def list_evidence_bundles(
    conn: Connection,
    *,
    task_id: str,
    run_id: str | None,
    limit: int,
    task_row: Any,
) -> dict[str, Any]:
    selected_run = _select_projection_run(
        conn,
        task_row,
        run_id,
    )
    if selected_run is None:
        return {
            "schemaVersion": "1",
            "taskId": task_id,
            "taskRev": str(task_row["rev"]),
            "runId": None,
            "bundles": [],
            "truncated": False,
            "contentTruncated": False,
        }
    if not _table_exists(conn, "evidence_bundles"):
        return {
            "schemaVersion": "1",
            "taskId": task_id,
            "taskRev": str(task_row["rev"]),
            "runId": selected_run["run_id"],
            "bundles": [],
            "truncated": False,
            "contentTruncated": False,
        }
    rows = conn.execute(
        """
        SELECT rowid AS _rowid, * FROM evidence_bundles
        WHERE task_id = ? AND run_id = ? AND goal_version = ?
        ORDER BY created_at DESC, _rowid DESC
        """,
        (
            task_id,
            selected_run["run_id"],
            selected_run["goal_version"],
        ),
    ).fetchall()
    truncated = len(rows) > limit
    rows = rows[:limit]
    content_maps = _load_content_maps(conn, [row["bundle_id"] for row in rows])
    bundles = [
        _evidence_bundle_projection(
            row,
            content_map=content_maps.get(row["bundle_id"]),
        )
        for row in rows
    ]
    return {
        "schemaVersion": "1",
        "taskId": task_id,
        "taskRev": str(task_row["rev"]),
        "runId": selected_run["run_id"],
        "bundles": bundles,
        "truncated": truncated,
        "contentTruncated": any(
            bool(bundle["projectionTruncated"])
            for bundle in bundles
        ),
    }


def _content_byte_limit(content_kind: str) -> int:
    return (
        MAX_EVIDENCE_BUNDLE_BYTES
        if content_kind == EVIDENCE_BUNDLE_KIND
        else MAX_EVIDENCE_ASSERTION_BYTES
    )


def read_evidence_content(
    conn: Connection,
    *,
    task_id: str,
    content_ref: str,
) -> EvidenceContent:
    """Read one immutable evidence artifact scoped to a task.

    New bundles resolve through the content store and task-scoped reference
    table. Legacy bundles (written before migration 024) are reconstructed
    deterministically from their stored bundle row, bounded to the newest
    ``MAX_LEGACY_BUNDLE_SCAN`` bundles of the task.
    """
    if not isinstance(content_ref, str) or not CONTENT_REF_PATTERN.fullmatch(
        content_ref
    ):
        raise ValidationError("contentRef is invalid")
    if (
        _table_exists(conn, "evidence_contents")
        and _table_exists(conn, "evidence_content_refs")
    ):
        authorized = conn.execute(
            """
            SELECT 1 AS found FROM evidence_content_refs
            WHERE task_id = ? AND content_ref = ?
            LIMIT 1
            """,
            (task_id, content_ref),
        ).fetchone()
        if authorized is not None:
            content = EVIDENCE_CONTENT_STORE.get(conn, content_ref)
            if content is None:
                raise ServiceError(
                    "EVIDENCE_CONTENT_MISSING",
                    "evidence content reference has no stored artifact",
                    status=500,
                )
            if content.size_bytes > _content_byte_limit(content.content_kind):
                raise ServiceError(
                    "EVIDENCE_CONTENT_TOO_LARGE",
                    "evidence content exceeds the read size limit",
                    status=413,
                )
            return content
    if not _table_exists(conn, "evidence_bundles"):
        raise NotFound("evidence content not found")
    rows = conn.execute(
        """
        SELECT * FROM evidence_bundles
        WHERE task_id = ?
        ORDER BY created_at DESC, rowid DESC
        LIMIT ?
        """,
        (task_id, MAX_LEGACY_BUNDLE_SCAN),
    ).fetchall()
    for row in rows:
        manifest = bundle_content_from_row(row)
        ref, digest, size_bytes, canonical = content_ref_for_json(manifest)
        if ref == content_ref:
            if size_bytes > MAX_EVIDENCE_BUNDLE_BYTES:
                raise ServiceError(
                    "EVIDENCE_CONTENT_TOO_LARGE",
                    "evidence content exceeds the read size limit",
                    status=413,
                )
            return EvidenceContent(
                content_ref=ref,
                content_digest=digest,
                content_kind=EVIDENCE_BUNDLE_KIND,
                media_type=EVIDENCE_MEDIA_TYPE,
                size_bytes=size_bytes,
                content_json=canonical,
                created_at=row["created_at"],
            )
        for item in _json_projection_list(row["assertion_results_json"]):
            if not isinstance(item, dict):
                continue
            ref, digest, size_bytes, canonical = content_ref_for_json(
                assertion_content_object(item)
            )
            if ref == content_ref:
                if size_bytes > MAX_EVIDENCE_ASSERTION_BYTES:
                    raise ServiceError(
                        "EVIDENCE_CONTENT_TOO_LARGE",
                        "evidence content exceeds the read size limit",
                        status=413,
                    )
                return EvidenceContent(
                    content_ref=ref,
                    content_digest=digest,
                    content_kind=EVIDENCE_ASSERTION_KIND,
                    media_type=EVIDENCE_MEDIA_TYPE,
                    size_bytes=size_bytes,
                    content_json=canonical,
                    created_at=row["created_at"],
                )
    raise NotFound("evidence content not found")


def list_context_manifests(
    reader: Reader,
    *,
    task_id: str,
    run_id: str | None,
    limit: int,
    cursor: int,
) -> dict[str, Any]:
    task_row = reader.query_one(
        "SELECT * FROM tasks WHERE task_id = ?",
        (task_id,),
    )
    if task_row is None:
        raise NotFound("task not found")

    query = """
        SELECT rowid AS manifest_seq, * FROM context_manifests
        WHERE task_id = ? AND rowid > ?
    """
    parameters: list[Any] = [task_id, cursor]
    if run_id:
        query += " AND run_id = ?"
        parameters.append(run_id)
    query += " ORDER BY rowid ASC LIMIT ?"
    parameters.append(limit + 1)
    rows = reader.query_all(query, tuple(parameters))
    has_more = len(rows) > limit
    rows = rows[:limit]
    items = [
        {
            "manifestId": row["manifest_id"],
            "taskId": row["task_id"],
            "runId": row["run_id"],
            "commandId": row["command_id"],
            "goalVersion": row["goal_version"],
            "p0Digest": row["p0_digest"],
            "manifestDigest": row["manifest_digest"],
            "createdAt": row["created_at"],
            "manifest": json.loads(row["manifest_json"]),
        }
        for row in rows
    ]
    next_cursor = (
        str(rows[-1]["manifest_seq"]) if rows else str(cursor)
    )
    return {
        "items": items,
        "nextCursor": next_cursor,
        "hasMore": has_more,
    }
