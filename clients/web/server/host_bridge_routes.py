"""HTTP handler mixin for the local Host bridge (``/api/v1/host/*``).

The browser never receives the Host Admin token or base URL.  This mixin
forwards only the allowlisted project/directory operations, enforces loopback
client and same-origin/Content-Type checks, and requires trusted identity when
the web server runs in trusted-header mode.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from ..host_bridge import HostBridgeError, LOOPBACK_CLIENTS
from .routes import HOST_BRIDGE_PREFIX, _PROJECT_ROUTE_ID_RE


class HostBridgeMixin:
    """Request-handler mixin for the local Host bridge endpoints."""

    # -- Host bridge (loopback project management; token stays server-side) --

    def _host_bridge_identity_error(self) -> tuple[bool, tuple[int, dict[str, Any]] | None]:
        if self.server.identity_mode != "trusted-header":
            return True, None
        identity, error_message = self._extract_trusted_identity()
        if identity is None:
            return False, (
                401,
                {"code": "UNAUTHENTICATED", "message": error_message},
            )
        return True, None

    def _host_bridge_reject(
        self,
        status: int,
        code: str,
        message: str,
        *,
        allow: str | None = None,
    ) -> None:
        headers = {"Allow": allow} if allow else None
        self._send_json(
            status,
            {"code": code, "message": message},
            cache_control="no-store",
            extra_headers=headers,
        )

    def _host_bridge_client_allowed(self) -> bool:
        client_host = str(self.client_address[0]) if self.client_address else ""
        return client_host in LOOPBACK_CLIENTS or self.server.host_bridge_allow_remote_client

    def _host_bridge_require_origin(self) -> None:
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return
        host_header = (self.headers.get("Host") or "").strip().lower()
        try:
            origin_netloc = urlsplit(origin).netloc.lower()
        except ValueError:
            origin_netloc = ""
        if not origin_netloc or origin_netloc != host_header:
            raise HostBridgeError(
                403,
                "HOST_BRIDGE_ORIGIN_FORBIDDEN",
                "cross-origin Host bridge requests are not allowed",
            )

    def _host_bridge_require_json(self) -> None:
        content_type = (self.headers.get("Content-Type", "") or "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise HostBridgeError(
                415,
                "UNSUPPORTED_MEDIA_TYPE",
                "Host bridge POST requests require Content-Type: application/json",
            )

    def _host_bridge_json_body(self) -> dict[str, Any]:
        self._host_bridge_require_json()
        raw_length = self.headers.get("Content-Length", "0") or "0"
        try:
            length = int(raw_length)
        except ValueError as error:
            raise HostBridgeError(
                400,
                "INVALID_REQUEST",
                "invalid Content-Length",
            ) from error
        if length < 0:
            raise HostBridgeError(400, "INVALID_REQUEST", "invalid Content-Length")
        if length > 256 * 1024:
            raise HostBridgeError(
                413,
                "PAYLOAD_TOO_LARGE",
                "Host bridge request body is too large",
            )
        body = self.rfile.read(length) if length else b""
        if not body:
            return {}
        try:
            parsed = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise HostBridgeError(
                400,
                "INVALID_JSON",
                "request body must be UTF-8 JSON",
            ) from error
        if not isinstance(parsed, dict):
            raise HostBridgeError(
                400,
                "INVALID_REQUEST",
                "request body must be a JSON object",
            )
        return parsed

    def _serve_host_bridge(self, parsed: Any) -> None:
        raw_path = parsed.path
        method = self.command
        bridge = self.server.host_bridge

        def unavailable(reason: str, status: int = 503) -> None:
            if raw_path.rstrip("/") == "/api/v1/host/capabilities":
                self._send_json(
                    200,
                    {
                        "available": False,
                        "canListProjects": False,
                        "canAddProject": False,
                        "canBrowseDirectories": False,
                        "reason": reason,
                    },
                    cache_control="no-store",
                )
            else:
                self._host_bridge_reject(status, "HOST_BRIDGE_UNAVAILABLE", "local Host bridge is unavailable")

        if raw_path.endswith("/") or "//" in raw_path or "%" in raw_path:
            self._host_bridge_reject(404, "NOT_FOUND", "route not found")
            return
        identity_ok, identity_error = self._host_bridge_identity_error()
        if not identity_ok and identity_error is not None:
            self._send_json(
                identity_error[0],
                identity_error[1],
                cache_control="no-store",
            )
            return
        if not self._host_bridge_client_allowed():
            unavailable("host_bridge_not_local_only", status=403)
            return
        if bridge is None:
            unavailable(self.server.host_bridge_disabled_reason or "not_configured")
            return

        parts = [
            unquote(part)
            for part in raw_path[len(HOST_BRIDGE_PREFIX) :].split("/")
            if part
        ]
        query = parsed.query
        try:
            if method in {"POST", "DELETE"}:
                self._host_bridge_require_origin()
            if parts == ["capabilities"]:
                if method != "GET":
                    self._host_bridge_reject(
                        405,
                        "METHOD_NOT_ALLOWED",
                        "method not allowed",
                        allow="GET",
                    )
                    return
                if query:
                    self._host_bridge_reject(400, "INVALID_REQUEST", "query is not supported")
                    return
                self._send_json(
                    200,
                    bridge.capabilities(),
                    cache_control="no-store",
                )
                return
            if parts == ["projects"]:
                if query:
                    self._host_bridge_reject(400, "INVALID_REQUEST", "query is not supported")
                    return
                if method == "GET":
                    self._send_json(200, bridge.list_projects(), cache_control="no-store")
                    return
                if method == "POST":
                    added = bridge.add_project(self._host_bridge_json_body())
                    self._send_json(
                        201 if added.get("created") is True else 200,
                        added,
                        cache_control="no-store",
                    )
                    return
                self._host_bridge_reject(
                    405,
                    "METHOD_NOT_ALLOWED",
                    "method not allowed",
                    allow="GET, POST",
                )
                return
            if parts == ["projects", "recheck"]:
                if method != "POST" or query:
                    self._host_bridge_reject(400, "INVALID_REQUEST", "requires POST without query")
                    return
                self._send_json(202, bridge.recheck(self._host_bridge_json_body()), cache_control="no-store")
                return
            if parts in (["projects", "preview"], ["projects", "refresh"]):
                if method != "POST":
                    self._host_bridge_reject(
                        405,
                        "METHOD_NOT_ALLOWED",
                        "method not allowed",
                        allow="POST",
                    )
                    return
                if query:
                    self._host_bridge_reject(400, "INVALID_REQUEST", "query is not supported")
                    return
                check = bridge.preview if parts[1] == "preview" else bridge.refresh_project
                self._send_json(200, check(self._host_bridge_json_body()), cache_control="no-store")
                return
            if parts == ["fs", "directories"]:
                if method != "GET":
                    self._host_bridge_reject(
                        405,
                        "METHOD_NOT_ALLOWED",
                        "method not allowed",
                        allow="GET",
                    )
                    return
                path_value: str | None = None
                if query:
                    params = parse_qs(query, keep_blank_values=True)
                    if set(params) - {"path"}:
                        self._host_bridge_reject(
                            400,
                            "INVALID_REQUEST",
                            "only the path query parameter is supported",
                        )
                        return
                    values = params.get("path", [])
                    if len(values) != 1:
                        self._host_bridge_reject(
                            400,
                            "INVALID_REQUEST",
                            "path must appear once",
                        )
                        return
                    path_value = values[0]
                self._send_json(
                    200,
                    bridge.browse(path_value),
                    cache_control="no-store",
                )
                return
            if (
                len(parts) == 3
                and parts[0] == "projects"
                and parts[2] in {"output", "test-setup", "reset-profile"}
            ):
                project_id = parts[1]
                if method != "POST":
                    self._host_bridge_reject(
                        405,
                        "METHOD_NOT_ALLOWED",
                        "method not allowed",
                        allow="POST",
                    )
                    return
                if query:
                    self._host_bridge_reject(400, "INVALID_REQUEST", "query is not supported")
                    return
                if not _PROJECT_ROUTE_ID_RE.fullmatch(project_id):
                    self._host_bridge_reject(400, "INVALID_REQUEST", "projectId is invalid")
                    return
                if parts[2] == "output":
                    updated = bridge.update_project_output(
                        project_id, self._host_bridge_json_body()
                    )
                elif parts[2] == "test-setup":
                    updated = bridge.update_project_test_setup(
                        project_id, self._host_bridge_json_body()
                    )
                else:
                    updated = bridge.reset_project_profile(
                        project_id, self._host_bridge_json_body()
                    )
                self._send_json(200, updated, cache_control="no-store")
                return
            if (
                len(parts) == 2
                and parts[0] == "projects"
            ):
                project_id = parts[1]
                if method != "DELETE":
                    self._host_bridge_reject(
                        405,
                        "METHOD_NOT_ALLOWED",
                        "method not allowed",
                        allow="DELETE",
                    )
                    return
                if query:
                    self._host_bridge_reject(400, "INVALID_REQUEST", "query is not supported")
                    return
                if not _PROJECT_ROUTE_ID_RE.fullmatch(project_id):
                    self._host_bridge_reject(400, "INVALID_REQUEST", "projectId is invalid")
                    return
                self._send_json(
                    200,
                    bridge.remove_project(project_id),
                    cache_control="no-store",
                )
                return
            self._host_bridge_reject(404, "NOT_FOUND", "route not found")
        except HostBridgeError as error:
            self._send_json(
                error.status,
                error.to_dict(),
                cache_control="no-store",
            )
        except Exception:
            logging.exception("Host bridge request failed")
            self._send_json(
                502,
                {"code": "HOST_BRIDGE_ERROR", "message": "Host bridge request failed"},
                cache_control="no-store",
            )
