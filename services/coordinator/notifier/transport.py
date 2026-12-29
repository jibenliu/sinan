"""HTTP transport for outbound webhook delivery.

Extracted from :mod:`services.coordinator.notifier`. Redirects are never
followed; loopback targets are POSTed directly over ``http.client`` with an
ambient-proxy bypass so tests and local relays see exact header spelling.
Signing is HMAC-SHA256 over the exact serialized request body.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from .common import (
    DELIVERY_HEADER,
    EVENT_HEADER,
    MAX_RESPONSE_READ,
    SIGNATURE_HEADER,
    USER_AGENT,
)
from .config import NotifierConfig


@dataclass(frozen=True)
class SendResult:
    ok: bool
    status_code: int | None
    error: str | None


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Never follow redirects; a 3xx is a failed delivery."""

    def redirect_request(  # type: ignore[override]
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


def _is_loopback_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host in {"localhost", "127.0.0.1", "::1"} or host.endswith(
        ".localhost"
    )


def _build_opener(url: str) -> urllib.request.OpenerDirector:
    handlers: list[Any] = []
    if _is_loopback_url(url):
        # Local tests / local relays should not be intercepted by ambient
        # system HTTP proxies; external webhook targets keep normal proxy
        # behavior.
        handlers.append(urllib.request.ProxyHandler({}))
    handlers.append(_NoRedirectHandler())
    return urllib.request.build_opener(*handlers)


def _sign_body(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(
        secret.encode("utf-8"),
        body,
        hashlib.sha256,
    ).hexdigest()


def _send_payload(
    config: NotifierConfig,
    payload: dict[str, Any],
    *,
    event: str,
    delivery_id: str,
    opener: urllib.request.OpenerDirector | None = None,
) -> SendResult:
    assert config.webhook_url is not None
    body = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        EVENT_HEADER: event,
        DELIVERY_HEADER: delivery_id,
    }
    if config.secret:
        headers[SIGNATURE_HEADER] = _sign_body(config.secret, body)
    request = urllib.request.Request(
        config.webhook_url,
        data=body,
        headers=headers,
        method="POST",
    )
    if opener is None and _is_loopback_url(config.webhook_url):
        return _send_direct_loopback(
            config,
            body=body,
            headers=headers,
        )
    active_opener = opener or _build_opener(config.webhook_url)
    try:
        response = active_opener.open(
            request,
            timeout=config.timeout_seconds,
        )
    except urllib.error.HTTPError as error:
        code = error.code
        try:
            error.close()
        except Exception:
            pass
        return SendResult(
            ok=False,
            status_code=code,
            error=f"http {code}",
        )
    except (TimeoutError, OSError) as error:
        # socket.timeout is a TimeoutError/OSError subclass; never surface
        # exception text (which may contain URLs or proxy details).
        if isinstance(error, TimeoutError) or "timed out" in str(error).lower():
            return SendResult(ok=False, status_code=None, error="timeout")
        return SendResult(ok=False, status_code=None, error="network error")
    except Exception:
        return SendResult(ok=False, status_code=None, error="network error")
    try:
        status_code = int(response.status)
        try:
            response.read(MAX_RESPONSE_READ)
        except Exception:
            pass
    except Exception:
        return SendResult(ok=False, status_code=None, error="network error")
    finally:
        try:
            response.close()
        except Exception:
            pass
    if 200 <= status_code < 300:
        return SendResult(ok=True, status_code=status_code, error=None)
    return SendResult(
        ok=False,
        status_code=status_code,
        error=f"http {status_code}",
    )


def _send_direct_loopback(
    config: NotifierConfig,
    *,
    body: bytes,
    headers: dict[str, str],
) -> SendResult:
    """POST directly over http.client so header spelling is preserved exactly.

    Only used for loopback targets (local tests / local relays) where ambient
    proxy bypass is also desired.  External webhook targets still use urllib
    proxy/redirect handling above.  Redirects are never followed here either.
    """
    assert config.webhook_url is not None
    parsed = urllib.parse.urlsplit(config.webhook_url)
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    host = parsed.hostname or ""
    port = parsed.port
    try:
        if parsed.scheme.lower() == "https":
            connection: http.client.HTTPConnection = (
                http.client.HTTPSConnection(
                    host,
                    port or 443,
                    timeout=config.timeout_seconds,
                )
            )
        else:
            connection = http.client.HTTPConnection(
                host,
                port or 80,
                timeout=config.timeout_seconds,
            )
        try:
            connection.request(
                "POST",
                target,
                body=body,
                headers=headers,
            )
            response = connection.getresponse()
            status_code = int(response.status)
            try:
                response.read(MAX_RESPONSE_READ)
            except Exception:
                pass
        finally:
            try:
                connection.close()
            except Exception:
                pass
    except TimeoutError:
        return SendResult(ok=False, status_code=None, error="timeout")
    except OSError as error:
        if "timed out" in str(error).lower():
            return SendResult(ok=False, status_code=None, error="timeout")
        return SendResult(ok=False, status_code=None, error="network error")
    except http.client.HTTPException:
        return SendResult(ok=False, status_code=None, error="network error")
    except Exception:
        return SendResult(ok=False, status_code=None, error="network error")
    if 200 <= status_code < 300:
        return SendResult(ok=True, status_code=status_code, error=None)
    return SendResult(
        ok=False,
        status_code=status_code,
        error=f"http {status_code}",
    )
