"""Server-side bridge to a local Sinan Host Admin API.

The browser never receives the Host Admin token or the Host base URL. It calls
specific /api/v1/host/* routes on the web server; this module forwards only
those allowlisted operations, and only when the web server is explicitly
configured for the bridge and the browser request is authorized.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
LOOPBACK_CLIENTS = frozenset({"127.0.0.1", "::1", "localhost"})
TOKEN_ENV = "AC_HOST_TOKEN"


class _NoHostRedirect(HTTPRedirectHandler):
    # An Admin token and a local filesystem binding belong to this Host only.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_DIRECT_OPENER = build_opener(ProxyHandler({}), _NoHostRedirect())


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
            if not isinstance(payload, dict):
                payload = {}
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

    def local_project_root(self, project_id: str) -> Path:
        """Look up one registered project without accepting a browser path."""
        if urlsplit(self.base_url).hostname not in LOOPBACK_HOSTS:
            raise HostBridgeError(
                403, "MATERIALS_HOST_NOT_LOCAL",
                "local files require a Host on the web server's machine",
            )
        # Match the Host registry's project id syntax before building a URL.
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]{0,63}", project_id):
            raise HostBridgeError(422, "MATERIALS_INVALID", "projectId is invalid")
        try:
            result = self._request(
                "GET", f"/v1/projects/{project_id}", timeout=self.probe_timeout
            )
        except HostBridgeError as error:
            # Never expose Host details or paths in a material response.
            if error.status == 404:
                raise HostBridgeError(
                    404, "PROJECT_NOT_FOUND", "project is not registered on this Host"
                ) from error
            raise HostBridgeError(
                503, "HOST_BRIDGE_UNAVAILABLE", "cannot query the local Host"
            ) from error
        except ValueError as error:
            raise HostBridgeError(
                502, "HOST_BRIDGE_ERROR", "invalid Host project response"
            ) from error
        project = result.get("project")
        if (
            not isinstance(project, dict)
            or project.get("projectId") != project_id
            or not isinstance(project.get("worker"), dict)
            or not isinstance(project["worker"].get("state"), str)
        ):
            raise HostBridgeError(
                502, "HOST_BRIDGE_ERROR", "Host returned an unexpected project"
            )

        source = project.get("sourcePath")
        if isinstance(source, str) and project["worker"]["state"] not in {
            "degraded", "failed", "stopped", "unknown",
        }:
            # Host registrations are canonical. A replaced directory may now
            # be a link to another project, even when all its files exist.
            root = Path(source)
            try:
                if (
                    root.is_absolute()
                    and root.resolve(strict=True) == root
                    and root.is_dir()
                    and not Path.home().resolve().is_relative_to(root)
                ):
                    return root
            except (OSError, ValueError, RuntimeError):
                pass
        raise HostBridgeError(
            409, "MATERIALS_PROJECT_UNAVAILABLE",
            "the local project directory is unavailable or its registration changed",
        )

    def recheck(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/v1/projects/recheck", body=payload)

    def _check_timeout(self, payload: dict[str, Any]) -> float:
        # Each selected module can run for 30s. Keep inspection and apply
        # requests on the normal deadline and cap the extension at 3 modules.
        related = payload.get("relatedRevisions")
        if payload.get("confirmTestRun") is True and isinstance(related, list):
            return self.timeout * (1 + min(len(related), 3))
        return self.timeout

    def preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request(
            "POST", "/v1/projects/preview", body=payload, timeout=self._check_timeout(payload)
        )

    def refresh_project(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request(
            "POST", "/v1/projects/refresh", body=payload, timeout=self._check_timeout(payload)
        )

    def add_project(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/v1/projects", body=payload)

    def update_project_output(
        self, project_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/v1/projects/{quote(project_id, safe='')}/output",
            body=payload,
        )

    def update_project_test_setup(
        self, project_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/v1/projects/{quote(project_id, safe='')}/test-setup",
            body=payload,
        )

    def reset_project_profile(
        self, project_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/v1/projects/{quote(project_id, safe='')}/reset-profile",
            body=payload,
            timeout=140,
        )

    def remove_project(self, project_id: str) -> dict[str, Any]:
        return self._request("DELETE", f"/v1/projects/{project_id}")

    def browse(self, path: str | None) -> dict[str, Any]:
        return self._request(
            "GET",
            "/v1/fs/directories",
            query={"path": path} if path is not None else None,
        )
