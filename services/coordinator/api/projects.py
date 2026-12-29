"""Project directory, node project registration and development session handlers."""

from __future__ import annotations

from typing import Any

from .helpers import (
    _as_int,
    _json_object,
    _query_value,
    _require_idempotency,
)
from .node_auth import _has_node_marker
from ..service import ServiceError


class ProjectsMixin:
    """Project overview/listing and development session reads."""

    def _project_overview(
        self,
        project_id: str,
        headers: dict[str, str],
    ) -> tuple[int, dict[str, Any]]:
        if _has_node_marker(headers):
            raise ServiceError(
                "NODE_FORBIDDEN",
                "project overview is a user endpoint; node headers/tokens are not accepted",
                status=403,
            )
        principal = self._principal(headers)
        return 200, self.service.project_overview(
            project_id,
            principal=principal,
        )

    def _list_projects(
        self,
        headers: dict[str, str],
    ) -> tuple[int, dict[str, Any]]:
        if _has_node_marker(headers):
            raise ServiceError(
                "NODE_FORBIDDEN",
                "project listing is a user endpoint; node headers/tokens are not accepted",
                status=403,
            )
        return 200, self.service.list_projects(
            principal=self._principal(headers),
        )

    def _get_project(
        self,
        project_id: str,
        headers: dict[str, str],
    ) -> tuple[int, dict[str, Any]]:
        if _has_node_marker(headers):
            raise ServiceError(
                "NODE_FORBIDDEN",
                "project reads are a user endpoint; node headers/tokens are not accepted",
                status=403,
            )
        return 200, self.service.get_project(
            project_id,
            principal=self._principal(headers),
        )

    def _register_node_project(
        self,
        node_id: str,
        headers: dict[str, str],
        body: bytes,
    ) -> tuple[int, dict[str, Any]]:
        _require_idempotency(headers)
        result = self.service.register_project(
            node_id,
            _json_object(body),
        )
        return (201 if result["created"] else 200), result

    def _remove_node_project(
        self,
        node_id: str,
        project_id: str,
        headers: dict[str, str],
    ) -> tuple[int, dict[str, Any]]:
        _require_idempotency(headers)
        return 200, self.service.remove_project(node_id, project_id)

    def _list_development_sessions(
        self,
        project_id: str,
        path: str,
        headers: dict[str, str],
    ) -> tuple[int, dict[str, Any]]:
        if _has_node_marker(headers):
            raise ServiceError(
                "NODE_FORBIDDEN",
                "development sessions are a user endpoint; node headers/tokens are not accepted",
                status=403,
            )
        principal = self._principal(headers)
        limit = _as_int(
            _query_value(path, "limit", "50") or "50",
            "limit",
        )
        result = self.service.list_development_sessions(
            project_id,
            node_id=_query_value(path, "nodeId"),
            state=_query_value(path, "state"),
            limit=limit,
            principal=principal,
        )
        return 200, result

    def _get_development_session(
        self,
        project_id: str,
        session_id: str,
        headers: dict[str, str],
    ) -> tuple[int, dict[str, Any]]:
        if _has_node_marker(headers):
            raise ServiceError(
                "NODE_FORBIDDEN",
                "development sessions are a user endpoint; node headers/tokens are not accepted",
                status=403,
            )
        principal = self._principal(headers)
        return 200, self.service.get_development_session(
            project_id,
            session_id,
            principal=principal,
        )
