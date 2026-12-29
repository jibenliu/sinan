"""SOP catalog, task SOP/evidence-bundle reads and content-addressed evidence artifacts."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

from .helpers import EvidenceContentResponse, _as_int, _error
from .node_auth import NODE_ID_HEADER, _has_node_marker
from ..evidence_content import CONTENT_REF_PATTERN, EvidenceContent
from ..identity import Principal
from ..service import ServiceError, ValidationError


class SopMixin:
    """SOP catalog, task SOP/evidence-bundle listing and evidence artifact reads."""

    def _sop_principal(self, headers: dict[str, str]) -> Principal:
        if _has_node_marker(headers):
            raise ServiceError(
                "NODE_FORBIDDEN",
                "SOP catalog endpoints are user-only; node headers/tokens are not accepted",
                status=403,
            )
        return self._principal(headers)

    def _sop_query(
        self,
        path: str,
        allowed: set[str],
    ) -> dict[str, str]:
        values = parse_qs(
            urlsplit(path).query,
            keep_blank_values=True,
        )
        result: dict[str, str] = {}
        for key, entries in values.items():
            if key not in allowed or len(entries) != 1:
                raise ValidationError(
                    "unsupported or duplicate query parameter"
                )
            result[key] = entries[0]
        return result

    def _sop_route(
        self,
        method: str,
        path: str,
        parts: list[str],
        headers: dict[str, str],
    ) -> tuple[int, dict[str, Any]]:
        raw = urlsplit(path)
        raw_path = raw.path
        if "%" in raw_path:
            return _error(
                400,
                "INVALID_REQUEST",
                "percent-encoded path segments are not allowed",
            )
        if parts == ["sops"]:
            if raw_path != "/v1/sops":
                return _error(404, "NOT_FOUND", "route not found")
            if method != "GET":
                return _error(405, "METHOD_NOT_ALLOWED", "method not allowed")
            if raw.query:
                return _error(
                    400,
                    "INVALID_REQUEST",
                    "unsupported query parameters",
                )
            self._sop_principal(headers)
            return 200, self.service.list_sops()
        if (
            len(parts) == 4
            and parts[0] == "sops"
            and parts[2] == "versions"
        ):
            sop_id, version = parts[1], parts[3]
            if raw_path != f"/v1/sops/{sop_id}/versions/{version}":
                return _error(404, "NOT_FOUND", "route not found")
            if method != "GET":
                return _error(405, "METHOD_NOT_ALLOWED", "method not allowed")
            if raw.query:
                return _error(
                    400,
                    "INVALID_REQUEST",
                    "unsupported query parameters",
                )
            self._sop_principal(headers)
            result = self.service.get_sop_definition(sop_id, version)
            if result is None:
                raise ServiceError(
                    "NOT_FOUND",
                    "SOP definition not found",
                    status=404,
                )
            return 200, result
        if (
            len(parts) == 3
            and parts[0] == "tasks"
            and parts[2] in {"sop", "evidence-bundles"}
        ):
            task_id = parts[1]
            kind = parts[2]
            if raw_path != f"/v1/tasks/{task_id}/{kind}":
                return _error(404, "NOT_FOUND", "route not found")
            if method != "GET":
                return _error(405, "METHOD_NOT_ALLOWED", "method not allowed")
            if kind == "sop":
                query = self._sop_query(path, {"runId"})
                run_id = query.get("runId")
                if self.service.enforce_device_scope:
                    node_id = headers.get(NODE_ID_HEADER, "").strip()
                    if node_id:
                        result = self.service.get_task_sop(
                            task_id,
                            run_id=run_id,
                            node_id=node_id,
                        )
                    else:
                        principal = self._principal(headers)
                        result = self.service.get_task_sop(
                            task_id,
                            run_id=run_id,
                            principal=principal,
                        )
                else:
                    result = self.service.get_task_sop(
                        task_id,
                        run_id=run_id,
                    )
                return 200, result
            query = self._sop_query(path, {"runId", "limit"})
            run_id = query.get("runId")
            if "limit" in query:
                if not query["limit"]:
                    raise ValidationError(
                        "limit must be between 1 and 20"
                    )
                limit = _as_int(query["limit"], "limit")
            else:
                limit = 10
            if self.service.enforce_device_scope:
                node_id = headers.get(NODE_ID_HEADER, "").strip()
                if node_id:
                    result = self.service.list_evidence_bundles(
                        task_id,
                        run_id=run_id,
                        limit=limit,
                        node_id=node_id,
                    )
                else:
                    principal = self._principal(headers)
                    result = self.service.list_evidence_bundles(
                        task_id,
                        run_id=run_id,
                        limit=limit,
                        principal=principal,
                    )
            else:
                result = self.service.list_evidence_bundles(
                    task_id,
                    run_id=run_id,
                    limit=limit,
                )
            return 200, result
        if (
            len(parts) == 4
            and parts[0] == "tasks"
            and parts[2] == "evidence-artifacts"
        ):
            task_id, content_ref = parts[1], parts[3]
            if raw_path != f"/v1/tasks/{task_id}/evidence-artifacts/{content_ref}":
                return _error(404, "NOT_FOUND", "route not found")
            if method != "GET":
                return _error(405, "METHOD_NOT_ALLOWED", "method not allowed")
            if raw.query:
                return _error(
                    400,
                    "INVALID_REQUEST",
                    "unsupported query parameters",
                )
            if not CONTENT_REF_PATTERN.fullmatch(content_ref):
                return _error(
                    400,
                    "INVALID_REQUEST",
                    "contentRef must be 64 lowercase hex characters",
                )
            if self.service.enforce_device_scope:
                node_id = headers.get(NODE_ID_HEADER, "").strip()
                if node_id:
                    content: EvidenceContent = self.service.read_evidence_content(
                        task_id,
                        content_ref,
                        node_id=node_id,
                    )
                else:
                    principal = self._principal(headers)
                    content = self.service.read_evidence_content(
                        task_id,
                        content_ref,
                        principal=principal,
                    )
            else:
                content = self.service.read_evidence_content(
                    task_id,
                    content_ref,
                )
            body = content.content_bytes()
            media_type = content.media_type
            if media_type.startswith("application/json") and "charset=" not in media_type:
                media_type = f"{media_type}; charset=utf-8"
            etag = f'"sha256:{content.content_ref}"'
            if_none_match = headers.get("if-none-match", "").strip()
            if if_none_match:
                tokens = [
                    token.strip()
                    for token in if_none_match.split(",")
                    if token.strip()
                ]
                if "*" in tokens or etag in tokens or f"W/{etag}" in tokens:
                    return EvidenceContentResponse(
                        status=304,
                        body=b"",
                        media_type=media_type,
                        headers=(
                            ("ETag", etag),
                            ("X-Content-Digest", content.content_digest),
                            ("X-Content-Kind", content.content_kind),
                            ("Cache-Control", "no-store"),
                        ),
                    )
            return EvidenceContentResponse(
                status=200,
                body=body,
                media_type=media_type,
                headers=(
                    ("ETag", etag),
                    ("X-Content-Digest", content.content_digest),
                    ("X-Content-Kind", content.content_kind),
                    ("Cache-Control", "no-store"),
                    ("Content-Length", str(len(body))),
                ),
            )
        return _error(404, "NOT_FOUND", "route not found")
