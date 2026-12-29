#!/usr/bin/env python3
"""Deterministic auth stub used ONLY by deploy/tests/smoke/run_smoke.sh.

It replaces oauth2-proxy inside the smoke stack and emits the same
X-Auth-Request-* response headers that a real oauth2-proxy produces for
``/oauth2/auth`` when ``--set-xauthrequest=true`` is configured:

* Cookie ``sinan_smoke=<subject>`` authenticates the request.
* Optional cookie ``sinan_smoke_groups=<comma-separated ids>`` becomes
  ``X-Auth-Request-Groups`` (and later X-Authenticated-Projects).
* Optional cookie ``sinan_smoke_roles=<comma-separated roles>`` is a TEST-ONLY
  simulation of a custom trusted auth proxy returning the trusted roles header
  (``X-Authenticated-Roles``) from ``/oauth2/auth``; the shipped oauth2-proxy /
  Keycloak stack does not emit roles and uses AC_APPROVER_SUBJECTS instead.

This is test scaffolding, not an authentication provider. It is never part of
the production compose stack.

``GET /debug/last-auth`` exposes the request headers seen by the most recent
``/oauth2/auth`` subrequest (Cookie and Authorization values redacted) so the
smoke test can prove Caddy stripped spoofed X-Actor/X-Node-Id/X-Node-Token and
identity headers before forward_auth. Test-only; never present in production.
"""

from __future__ import annotations

import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = "0.0.0.0"
PORT = 4180

_LOCK = threading.Lock()
_LAST_AUTH_HEADERS: dict[str, str] | None = None


def _cookies(header: str | None) -> dict[str, str]:
    result: dict[str, str] = {}
    for part in (header or "").split(";"):
        if "=" not in part:
            continue
        name, _, value = part.partition("=")
        result[name.strip()] = value.strip()
    return result


class Handler(BaseHTTPRequestHandler):
    server_version = "SinanSmokeAuthStub/1.0"

    def do_GET(self) -> None:  # noqa: N802
        self._handle(head=False)

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle(head=True)

    def do_POST(self) -> None:  # noqa: N802
        self._handle(head=False)

    def do_PUT(self) -> None:  # noqa: N802
        self._handle(head=False)

    def _handle(self, *, head: bool) -> None:
        global _LAST_AUTH_HEADERS
        path = urllib.parse.urlsplit(self.path).path
        if path == "/ping":
            self._send(200, b"OK", "text/plain", head=head)
            return
        if path == "/debug/last-auth":
            with _LOCK:
                payload = {"headers": _LAST_AUTH_HEADERS}
            body = json.dumps(payload).encode("utf-8")
            self._send(200, body, "application/json", head=head)
            return
        if path == "/oauth2/auth":
            seen: dict[str, str] = {}
            for name, value in self.headers.items():
                lowered = name.lower()
                if lowered in {"cookie", "authorization"}:
                    seen[lowered] = "<redacted>"
                else:
                    seen[lowered] = value
            with _LOCK:
                _LAST_AUTH_HEADERS = seen
            cookies = _cookies(self.headers.get("Cookie"))
            subject = cookies.get("sinan_smoke", "").strip()
            if not subject:
                self.send_response(401)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(202)
            self.send_header("X-Auth-Request-User", subject)
            self.send_header("X-Auth-Request-Email", subject)
            groups = cookies.get("sinan_smoke_groups", "").strip()
            if groups:
                self.send_header("X-Auth-Request-Groups", groups)
            roles = cookies.get("sinan_smoke_roles", "").strip()
            if roles:
                # Test-only: simulate a custom auth proxy returning the trusted
                # roles header. Caddy copies it only from this verified auth
                # response; client-supplied copies are stripped first.
                self.send_header("X-Authenticated-Roles", roles)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path.startswith("/oauth2/"):
            body = (
                b"<!doctype html><title>Smoke auth stub</title>"
                b"<p>Smoke auth stub: send a <code>sinan_smoke</code> cookie.</p>"
            )
            self._send(200, body, "text/html; charset=utf-8", head=head)
            return
        self._send(404, b"not found", "text/plain", head=head)

    def _send(self, status: int, body: bytes, content_type: str, *, head: bool) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
