"""HTTP request dispatch and response framing for the Sinan web client.

``WebClientHandler`` composes the local-route, Host-bridge and coordinator
proxy mixins and owns URL dispatch plus JSON/bytes responses and logging.
"""

from __future__ import annotations

import json
import logging
from http.server import BaseHTTPRequestHandler
from typing import Any, Mapping
from urllib.parse import urlsplit

from .host_bridge_routes import HostBridgeMixin
from .local_routes import LocalRoutesMixin
from .proxy import ProxyMixin
from .routes import (
    DELIVERY_PROFILES_PATH,
    GOAL_DRAFT_PATH,
    HOST_BRIDGE_PREFIX,
    MATERIALS_PATH,
    REQUIREMENT_CHECKS_PATH,
    STATIC_ROUTES,
)


class WebClientHandler(
    LocalRoutesMixin,
    HostBridgeMixin,
    ProxyMixin,
    BaseHTTPRequestHandler,
):
    """HTTP handler for the Sinan static assets and API proxy."""

    server_version = "AgentConsistencyWebClient/0.2"

    def do_GET(self) -> None:
        self._dispatch()

    def do_POST(self) -> None:
        self._dispatch()

    def do_PUT(self) -> None:
        self._dispatch()

    def do_DELETE(self) -> None:
        # DELETE is exposed only for the local Host bridge; coordinator
        # routes keep their historical unsupported-method behavior.
        if urlsplit(self.path).path.startswith(HOST_BRIDGE_PREFIX):
            self._dispatch()
            return
        self._send_json(
            501,
            {"code": "NOT_IMPLEMENTED", "message": "method not implemented"},
            cache_control="no-store",
        )

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Allow", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _dispatch(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path == "/healthz":
            if self.command == "GET":
                self._serve_healthz()
            else:
                self._send_method_not_allowed("GET")
            return
        if parsed.path == "/identity":
            if self.command == "GET":
                self._serve_identity()
            else:
                self._send_method_not_allowed("GET")
            return
        if parsed.path == REQUIREMENT_CHECKS_PATH:
            if self.command == "POST":
                if self._check_acceptance_request(parsed.path):
                    self._handle_requirement_checks()
            else:
                self._send_method_not_allowed("POST")
            return
        if parsed.path == GOAL_DRAFT_PATH:
            if self.command == "POST":
                self._handle_goal_draft()
            else:
                self._send_method_not_allowed("POST")
            return
        if parsed.path == MATERIALS_PATH:
            if self.command == "POST":
                self._handle_materials_resolve()
            else:
                self._send_method_not_allowed("POST")
            return
        if parsed.path == DELIVERY_PROFILES_PATH:
            if self.command == "GET":
                self._serve_delivery_profiles()
            else:
                self._send_method_not_allowed("GET")
            return
        if parsed.path.startswith(HOST_BRIDGE_PREFIX):
            self._serve_host_bridge(parsed)
            return
        if parsed.path in STATIC_ROUTES:
            if self.command == "GET":
                self._serve_static(parsed.path)
            else:
                self._send_method_not_allowed("GET")
            return
        if parsed.path.startswith("/api/"):
            self._proxy(parsed)
            return
        self._send_json(
            404,
            {"code": "NOT_FOUND", "message": "not found"},
            cache_control="no-store",
        )

    def _send_method_not_allowed(self, allow: str) -> None:
        self._send_json(
            405,
            {"code": "METHOD_NOT_ALLOWED", "message": "method not allowed"},
            cache_control="no-store",
            extra_headers={"Allow": allow},
        )

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        cache_control: str | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        self._send_bytes(
            status,
            json.dumps(payload).encode("utf-8"),
            "application/json",
            cache_control=cache_control,
            extra_headers=extra_headers,
        )

    def _send_bytes(
        self,
        status: int,
        payload: bytes,
        content_type: str,
        *,
        cache_control: str | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        if cache_control:
            self.send_header("Cache-Control", cache_control)
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: Any) -> None:
        logging.debug("web-client: " + format, *args)
