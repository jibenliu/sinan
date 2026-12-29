"""HTTP transport, error summaries and status guidance for pilot_check.

Loopback requests bypass ambient proxies, redirects are never followed, and
responses are bounded before JSON parsing. Guidance never includes tokens.
"""

from __future__ import annotations

import json
import socket
from dataclasses import dataclass
from typing import Any, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
    build_opener,
)

from .config import Options


MAX_RESPONSE_BYTES = 4 * 1024 * 1024
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_MESSAGE_CHARS = 240


@dataclass
class HttpResponse:
    status: int | None
    json_body: Any = None
    json_error: str | None = None
    network_error: str | None = None
    body_bytes: int = 0

    @property
    def reached(self) -> bool:
        return self.status is not None


class _NoRedirectHandler(HTTPRedirectHandler):
    """Never follow redirects (auth-proxy redirects should be visible)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def _opener_for(base_url: str):
    host = (urlsplit(base_url).hostname or "").lower()
    handlers: list[Any] = []
    if host in LOOPBACK_HOSTS or host.endswith(".localhost"):
        handlers.append(ProxyHandler({}))
    handlers.append(_NoRedirectHandler())
    return build_opener(*handlers)


def _http_get(
    base_url: str,
    path: str,
    headers: Mapping[str, str],
    timeout: float,
) -> HttpResponse:
    url = base_url + path
    request = Request(url, headers=dict(headers), method="GET")
    opener = _opener_for(base_url)
    try:
        with opener.open(request, timeout=timeout) as response:
            status = int(response.status)
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as error:
        status = int(error.code)
        try:
            raw = error.read(MAX_RESPONSE_BYTES + 1)
        except Exception:
            raw = b""
        finally:
            try:
                error.close()
            except Exception:
                pass
    except (TimeoutError, socket.timeout):
        return HttpResponse(status=None, network_error="timeout")
    except URLError as error:
        reason = error.reason
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return HttpResponse(status=None, network_error="timeout")
        text = str(reason).lower()
        if "timed out" in text or "timeout" in text:
            return HttpResponse(status=None, network_error="timeout")
        return HttpResponse(status=None, network_error="network error")
    except OSError:
        return HttpResponse(status=None, network_error="network error")
    except Exception:
        return HttpResponse(status=None, network_error="network error")
    too_large = len(raw) > MAX_RESPONSE_BYTES
    if too_large:
        raw = raw[:MAX_RESPONSE_BYTES]
    parsed: Any = None
    json_error: str | None = None
    if too_large:
        json_error = "response too large"
    elif raw:
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            json_error = "response is not valid JSON"
    return HttpResponse(
        status=status,
        json_body=parsed,
        json_error=json_error,
        body_bytes=len(raw),
    )


def _redact_message(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = " ".join(value.split())
    if len(cleaned) > MAX_MESSAGE_CHARS:
        cleaned = cleaned[: MAX_MESSAGE_CHARS - 1] + "…"
    return cleaned


def _error_summary(response: HttpResponse) -> str:
    if response.network_error:
        if response.network_error == "timeout":
            return "request timed out"
        return "network error (coordinator unreachable or connection failed)"
    if response.status is None:
        return "request failed"
    body = response.json_body
    if isinstance(body, dict):
        code = _redact_message(body.get("code"))
        message = _redact_message(body.get("message"))
        if code and message:
            return f"HTTP {response.status} {code}: {message}"
        if code:
            return f"HTTP {response.status} {code}"
        if message:
            return f"HTTP {response.status}: {message}"
    return f"HTTP {response.status}"


def _auth_guidance(options: Options) -> str:
    if options.dev:
        return (
            "pass --actor <subject> for a dev stack (X-Actor), or remove "
            "--dev and supply trusted --actor/--projects/--roles"
        )
    return (
        "pass --actor <subject> and --projects (defaults to --project; must "
        "include the project) for a trusted-header stack, or use --dev "
        "--actor for a local dev stack. --token only works behind a "
        "bearer-accepting front proxy; node tokens are not user credentials"
    )


def _guidance_for_status(
    status: int | None,
    body: Any,
    options: Options,
    *,
    check: str,
) -> str:
    code = body.get("code") if isinstance(body, dict) else None
    if status is None:
        return (
            "check that --coordinator points to a directly reachable "
            "coordinator and that the host/network allows the connection"
        )
    if status == 401:
        return _auth_guidance(options)
    if status == 403:
        if code == "NODE_FORBIDDEN":
            return (
                "the overview/user checks reject node markers or node tokens; "
                "use a read-only user identity (--actor/--projects/--roles or "
                "--dev --actor) and do not pass node tokens"
            )
        if check in {"overview", "project_overview"}:
            return (
                f"project access is required for {options.project!r}; ensure "
                "--projects includes the project and the subject has project "
                "claims/device access or an approver allowlist entry "
                "(AC_APPROVER_SUBJECTS or trusted roles)"
            )
        return (
            "identity is not authorized for this read-only check; verify the "
            "subject/project claims and coordinator identity mode"
        )
    if status == 404 and check in {"overview", "project_overview"}:
        return (
            "project overview endpoint is missing (legacy coordinator or "
            "wrong URL); pilot_check expects GET "
            f"/v1/projects/{options.project}/overview on the direct "
            "coordinator URL. Unknown-but-authorized projects return 200 zeros, "
            "so 404 means the route is unavailable"
        )
    if status == 400:
        return (
            "coordinator rejected the request (check the project id and "
            "query); project id must match [A-Za-z0-9][A-Za-z0-9._:-]{0,127}"
        )
    if 300 <= status < 400:
        return (
            "unexpected redirect; pilot_check does not follow redirects. Use "
            "the direct coordinator URL (the shipped deploy keeps it off "
            "public ingress) and trusted headers"
        )
    if status >= 500:
        return (
            "coordinator returned a server error; inspect coordinator logs and "
            "retry after it is healthy"
        )
    return "inspect the coordinator logs/configuration and retry"
