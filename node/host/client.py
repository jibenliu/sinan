"""Small standard-library client for the local Host Admin API."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import ProxyHandler, Request, build_opener

from .errors import HostError
from .registry import TOKEN_ENV

_DIRECT_OPENER = build_opener(ProxyHandler({}))


def _read_token(token: str | None, token_file: str | os.PathLike[str] | None) -> str | None:
    if isinstance(token, str) and token.strip():
        return token.strip()
    if token_file is not None:
        path = Path(token_file).expanduser()
        try:
            value = path.read_text(encoding="utf-8").strip()
        except OSError as error:
            raise HostError(
                "HOST_TOKEN_UNREADABLE",
                f"cannot read Host Admin token file: {error}",
                status=500,
            ) from error
        if value:
            return value
    env = os.environ.get(TOKEN_ENV)
    if isinstance(env, str) and env.strip():
        return env.strip()
    return None


class HostAdminClient:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8787",
        *,
        token: str | None = None,
        token_file: str | os.PathLike[str] | None = None,
        timeout: float | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = _read_token(token, token_file)
        self.timeout = timeout

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        query: dict[str, Any] | None = None,
        auth: bool = True,
    ) -> dict[str, Any]:
        url = self.base_url + path
        if query:
            filtered = {key: value for key, value in query.items() if value is not None}
            if filtered:
                url += "?" + urlencode(filtered)
        headers: dict[str, str] = {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if auth:
            if not self.token:
                raise HostError(
                    "HOST_TOKEN_MISSING",
                    "Host Admin token is required (pass --token-file or set AC_HOST_TOKEN)",
                    status=401,
                )
            headers["Authorization"] = f"Bearer {self.token}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = Request(url, data=data, method=method, headers=headers)
        timeout = self.timeout
        if timeout is None:
            # Each confirmed module has its own 30-second probe budget.
            peers = body.get("relatedRevisions") if body and "validateCodeDraft" in body else None
            timeout = 35.0 + (30.0 * min(3, len(peers)) if isinstance(peers, list) else 0)
        try:
            with _DIRECT_OPENER.open(request, timeout=timeout) as response:
                raw = response.read()
                return json.loads(raw) if raw else {}
        except HTTPError as error:
            try:
                raw = error.read()
            finally:
                error.close()
            try:
                payload = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                payload = {"message": raw.decode("utf-8", errors="replace")}
            raise HostError(
                str(payload.get("code") or f"HTTP_{error.code}"),
                str(payload.get("message") or error.reason),
                status=error.code,
                details=(
                    payload.get("details")
                    if isinstance(payload.get("details"), dict)
                    else {}
                ),
            ) from error
        except URLError as error:
            raise HostError(
                "HOST_UNAVAILABLE",
                f"cannot reach Host management API: {error.reason}",
                status=503,
            ) from error

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/v1/health", auth=False)

    def status(self) -> dict[str, Any]:
        return self._request("GET", "/v1/status")

    def list_projects(self) -> dict[str, Any]:
        return self._request("GET", "/v1/projects")

    def get_project(self, project_id: str) -> dict[str, Any]:
        return self._request(
            "GET",
            f"/v1/projects/{quote(project_id, safe='')}",
        )

    def browse(self, path: str | None = None) -> dict[str, Any]:
        return self._request(
            "GET",
            "/v1/fs/directories",
            query={"path": path} if path is not None else None,
        )

    def preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/v1/projects/preview", body=payload)

    def refresh_project(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/v1/projects/refresh", body=payload)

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
        )

    def remove_project(self, project_id: str) -> dict[str, Any]:
        return self._request(
            "DELETE",
            f"/v1/projects/{quote(project_id, safe='')}",
        )
