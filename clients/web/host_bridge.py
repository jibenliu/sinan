"""Server-side bridge to a local Sinan Host Admin API.

The browser never receives the Host Admin token or the Host base URL. It calls
specific /api/v1/host/* routes on the web server; this module forwards only
those allowlisted operations, and only when the web server is explicitly
configured for the bridge and the browser request is authorized.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
LOOPBACK_CLIENTS = frozenset({"127.0.0.1", "::1", "localhost"})
_DIRECT_OPENER = build_opener(ProxyHandler({}))
TOKEN_ENV = "AC_HOST_TOKEN"


class HostBridgeError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            payload["details"] = self.details
        return payload


def validate_host_bridge_url(raw: str, *, allow_remote: bool = False) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("host bridge URL must be a non-empty URL")
    value = raw.strip()
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("host bridge URL must use http or https")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("host bridge URL must not contain credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("host bridge URL must not contain a query or fragment")
    if parsed.path not in {"", "/"}:
        raise ValueError("host bridge URL must not contain a path prefix")
    hostname = parsed.hostname
    if not hostname:
        raise ValueError("host bridge URL must include a hostname")
    if not allow_remote and hostname not in LOOPBACK_HOSTS:
        raise ValueError(
            "host bridge URL must be loopback unless remote Host bridges are "
            "explicitly enabled"
        )
    return value.rstrip("/")


class HostBridge:
    def __init__(
        self,
        base_url: str,
        *,
        token: str | None = None,
        token_file: str | os.PathLike[str] | None = None,
        allow_remote: bool = False,
        timeout: float = 35.0,
        probe_timeout: float = 2.0,
    ) -> None:
        self.base_url = validate_host_bridge_url(base_url, allow_remote=allow_remote)
        self._token = token.strip() if isinstance(token, str) and token.strip() else None
        self._token_file = (
            Path(token_file).expanduser().resolve() if token_file is not None else None
        )
        self.timeout = timeout
        self.probe_timeout = probe_timeout
        self._lock = threading.Lock()

    def token(self) -> str:
        with self._lock:
            if self._token:
                return self._token
            if self._token_file is not None:
                try:
                    value = self._token_file.read_text(encoding="utf-8").strip()
                except OSError as error:
                    raise HostBridgeError(
                        503,
                        "HOST_BRIDGE_TOKEN_UNAVAILABLE",
                        "Host Admin token file is not readable",
                    ) from error
                if value:
                    return value
            env = os.environ.get(TOKEN_ENV)
            if isinstance(env, str) and env.strip():
                return env.strip()
        raise HostBridgeError(
            503,
            "HOST_BRIDGE_TOKEN_UNAVAILABLE",
            "Host Admin token is not configured for the web bridge",
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        query: dict[str, str] | None = None,
        auth: bool = True,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        url = self.base_url + path
        if query:
            filtered = {key: value for key, value in query.items() if value is not None}
            if filtered:
                url += "?" + urlencode(filtered)
        headers: dict[str, str] = {"Accept": "application/json"}
        if auth:
            headers["Authorization"] = f"Bearer {self.token()}"
        if body is not None:
            headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = Request(url, data=data, method=method, headers=headers)
        try:
            with _DIRECT_OPENER.open(
                request,
                timeout=self.timeout if timeout is None else timeout,
            ) as response:
                raw = response.read()
                parsed = json.loads(raw) if raw else {}
                return parsed if isinstance(parsed, dict) else {"result": parsed}
        except HTTPError as error:
            try:
                raw = error.read()
            finally:
                error.close()
            try:
                payload = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                payload = {"message": raw.decode("utf-8", errors="replace")}
            raise HostBridgeError(
                error.code,
                str(payload.get("code") or f"HOST_HTTP_{error.code}"),
                str(payload.get("message") or error.reason),
                payload.get("details")
                if isinstance(payload.get("details"), dict)
                else None,
            ) from error
        except (URLError, TimeoutError, OSError) as error:
            raise HostBridgeError(
                503,
                "HOST_BRIDGE_UNAVAILABLE",
                "local Host Admin API is unreachable",
            ) from error

    def health(self) -> dict[str, Any]:
        return self._request(
            "GET",
            "/v1/health",
            auth=False,
            timeout=self.probe_timeout,
        )

    def capabilities(self) -> dict[str, Any]:
        base: dict[str, Any] = {
            "available": False,
            "canListProjects": False,
            "canAddProject": False,
            "canBrowseDirectories": False,
        }
        try:
            self.token()
        except HostBridgeError as error:
            base["reason"] = error.code
            return base
        try:
            # An authenticated status call proves the stored token works;
            # /v1/health itself is intentionally unauthenticated.
            info = self.status()
        except HostBridgeError as error:
            base["reason"] = error.code
            return base
        base.update(
            {
                "available": True,
                "canListProjects": True,
                "canAddProject": True,
                "canBrowseDirectories": True,
                "hostId": info.get("hostId"),
                "hostLabel": info.get("hostLabel"),
            }
        )
        return base

    def status(self) -> dict[str, Any]:
        return self._request("GET", "/v1/status")

    def list_projects(self) -> dict[str, Any]:
        return self._request("GET", "/v1/projects")

    def preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/v1/projects/preview", body=payload)

    def add_project(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/v1/projects", body=payload)

    def remove_project(self, project_id: str) -> dict[str, Any]:
        return self._request("DELETE", f"/v1/projects/{project_id}")

    def browse(self, path: str | None) -> dict[str, Any]:
        return self._request(
            "GET",
            "/v1/fs/directories",
            query={"path": path} if path is not None else None,
        )
