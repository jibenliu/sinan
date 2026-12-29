"""Loopback-only Host management API (authenticated by Admin token)."""

from __future__ import annotations

import hmac
import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from .errors import HostError
from .manager import HostManager

logger = logging.getLogger("agentconsistency.host")

MAX_REQUEST_BYTES = 1024 * 1024
AUTH_HEADER = "authorization"


class HostHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], manager: HostManager) -> None:
        self.manager = manager
        super().__init__(address, HostRequestHandler)


def _json_bytes(payload: Any, status: int) -> tuple[int, bytes]:
    return status, json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _error_payload(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"code": code, "message": message}
    if details:
        payload["details"] = details
    return payload


class HostRequestHandler(BaseHTTPRequestHandler):
    server_version = "SinanHost/1.0"
    protocol_version = "HTTP/1.1"

    @property
    def manager(self) -> HostManager:
        return self.server.manager  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        logger.debug("host admin: " + format, *args)

    def _send(self, status: int, payload: Any, *, raw: bytes | None = None) -> None:
        data = raw if raw is not None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _json_body(self) -> dict[str, Any]:
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length) if raw_length is not None else 0
        except ValueError as error:
            raise HostError("INVALID_REQUEST", "invalid Content-Length") from error
        if length < 0:
            raise HostError("INVALID_REQUEST", "invalid Content-Length")
        if length > MAX_REQUEST_BYTES:
            raise HostError("PAYLOAD_TOO_LARGE", "request body is too large", status=413)
        body = self.rfile.read(length) if length else b""
        if not body:
            return {}
        try:
            parsed = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise HostError("INVALID_JSON", "request body must be UTF-8 JSON") from error
        if not isinstance(parsed, dict):
            raise HostError("INVALID_REQUEST", "request body must be a JSON object")
        return parsed

    def _authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        if not isinstance(header, str) or not header.startswith("Bearer "):
            return False
        provided = header[len("Bearer ") :].strip()
        expected = self.manager.admin_token
        if not provided or not expected:
            return False
        return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))

    def _require_auth(self) -> None:
        if not self._authorized():
            raise HostError(
                "HOST_UNAUTHENTICATED",
                "a valid Host Admin bearer token is required",
                status=401,
            )

    def _parts(self) -> tuple[list[str], str]:
        parsed = urlsplit(self.path)
        raw = parsed.path
        if raw != "/" and (raw.endswith("/") or "//" in raw):
            return [], parsed.query
        parts = [unquote(part) for part in raw.split("/") if part]
        return parts, parsed.query

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def do_OPTIONS(self) -> None:
        self._send(
            204,
            None,
            raw=b"",
        )

    def _dispatch(self, method: str) -> None:
        try:
            parts, query = self._parts()
            if method == "GET" and parts == ["v1", "health"]:
                self._send(
                    200,
                    {
                        "ok": True,
                        "hostId": self.manager.host_id,
                        "hostLabel": self.manager.host_label,
                    },
                )
                return
            self._require_auth()
            if method == "GET" and parts == ["v1", "status"]:
                self._send(200, self.manager.status())
                return
            if method == "GET" and parts == ["v1", "projects"]:
                self._send(200, self.manager.list_projects())
                return
            if method == "POST" and parts == ["v1", "projects", "recheck"] and not query:
                self._send(202, self.manager.recheck_candidate(self._json_body()))
                return
            if method == "POST" and parts == ["v1", "projects", "refresh"] and not query:
                self._send(200, self.manager.refresh_project(self._json_body()))
                return
            if method == "POST" and parts == ["v1", "projects", "preview"]:
                self._send(200, self.manager.preview_project(self._json_body()))
                return
            if method == "POST" and parts == ["v1", "projects"]:
                result = self.manager.add_project(self._json_body())
                self._send(201 if result.get("created") else 200, result)
                return
            if (
                method == "POST"
                and len(parts) == 4
                and parts[:2] == ["v1", "projects"]
                and parts[3] == "output"
            ):
                self._send(
                    200,
                    self.manager.update_project_output(
                        parts[2], self._json_body()
                    ),
                )
                return
            if (
                method == "POST"
                and len(parts) == 4
                and parts[:2] == ["v1", "projects"]
                and parts[3] == "test-setup"
            ):
                self._send(
                    200,
                    self.manager.update_project_test_setup(
                        parts[2], self._json_body()
                    ),
                )
                return
            if (
                method == "POST"
                and len(parts) == 4
                and parts[:2] == ["v1", "projects"]
                and parts[3] == "reset-profile"
            ):
                self._send(
                    200,
                    self.manager.reset_project_profile(
                        parts[2], self._json_body()
                    ),
                )
                return
            if (
                method in {"GET", "DELETE"}
                and len(parts) == 3
                and parts[:2] == ["v1", "projects"]
            ):
                project_id = parts[2]
                if method == "GET":
                    self._send(200, self.manager.get_project(project_id))
                else:
                    self._send(200, self.manager.remove_project(project_id))
                return
            if method == "GET" and parts == ["v1", "fs", "directories"]:
                if query:
                    parsed = parse_qs(query, keep_blank_values=True)
                    if set(parsed) - {"path"}:
                        raise HostError(
                            "INVALID_REQUEST",
                            "only the path query parameter is supported",
                        )
                    values = parsed.get("path", [""])
                    if len(values) != 1:
                        raise HostError("INVALID_REQUEST", "path must appear once")
                    path = values[0]
                else:
                    path = None
                self._send(200, self.manager.browse(path))
                return
            if (
                len(parts) >= 2
                and parts[:2] in (["v1", "projects"], ["v1", "fs"])
            ):
                raise HostError("METHOD_NOT_ALLOWED", "method not allowed", status=405)
            raise HostError("NOT_FOUND", "route not found", status=404)
        except HostError as error:
            self._send(
                error.status,
                _error_payload(error.code, error.message, error.details),
            )
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            logger.exception("unhandled Host Admin API error")
            self._send(
                500,
                _error_payload("HOST_INTERNAL", "internal Host error"),
            )


def create_server(
    manager: HostManager,
    *,
    host: str = "127.0.0.1",
    port: int = 8787,
) -> HostHTTPServer:
    return HostHTTPServer((host, port), manager)
