#!/usr/bin/env python3
"""Deterministic test-only OIDC Provider for the live-OIDC smoke test.

This is NOT an identity provider for production. It is a minimal, self-contained
OpenID Connect provider used only by ``deploy/tests/smoke/run_oidc_smoke.sh`` so
the real Caddy -> oauth2-proxy -> web -> coordinator chain can be exercised
with real OIDC discovery, authorization-code exchange, RS256 ID tokens, JWKS
validation, userinfo claims and OIDC groups mapped to project claims.

Test users (selected with the ``oidc_test_user`` cookie, default alice):

    alice@smoke.test  groups ["P9"]
    carol@smoke.test  groups ["P9", "role:P9:approver"]
    grace@smoke.test  groups ["P9", "role:approver"]
    frank@smoke.test  groups ["role:P9:approver"]
    badrole@smoke.test groups ["P9", "role:bad role"]  (malformed role group)
    dave@smoke.test   groups ["P10"]
    bob@smoke.test    groups []

Signing: an RSA key (generated per smoke run on the host with
``openssl genrsa -traditional``) is mounted at ``OIDC_KEY_FILE``; RS256
signatures are produced with the ``openssl`` binary present in
python:3.12-slim. The JWKS modulus/exponent are derived from the same key.

Environment:
    OIDC_ISSUER                 issuer URL as seen by oauth2-proxy/browser
                                (default http://oidc-idp:8090)
    OIDC_PORT                   listen port (default: port in OIDC_ISSUER or 8090)
    OIDC_CLIENT_ID              expected OAuth client id (default sinan-smoke)
    OIDC_CLIENT_SECRET_FILE     file containing the client secret
    OIDC_KEY_FILE               RSA private key (PKCS#1 PEM)
    OIDC_REDIRECT_URI           expected redirect URI
    OIDC_DEFAULT_USER           default test user when no cookie is present
"""

from __future__ import annotations

import base64
import hmac
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ISSUER = os.environ.get("OIDC_ISSUER", "http://oidc-idp:8090").rstrip("/")
PARSED_ISSUER = urllib.parse.urlsplit(ISSUER)
PORT = int(os.environ.get("OIDC_PORT") or PARSED_ISSUER.port or 8090)
CLIENT_ID = os.environ.get("OIDC_CLIENT_ID", "sinan-smoke")
CLIENT_SECRET_FILE = os.environ.get(
    "OIDC_CLIENT_SECRET_FILE", "/run/secrets/oauth2_client_secret"
)
KEY_FILE = os.environ.get("OIDC_KEY_FILE", "/certs/oidc-key.pem")
REDIRECT_URI = os.environ.get(
    "OIDC_REDIRECT_URI", "https://sinan.smoke.test/oauth2/callback"
)
DEFAULT_USER = os.environ.get("OIDC_DEFAULT_USER", "alice@smoke.test")
KID = "smoke-key"

USERS: dict[str, dict] = {
    "alice@smoke.test": {
        "sub": "alice@smoke.test",
        "email": "alice@smoke.test",
        "name": "Alice Pilot",
        "groups": ["P9"],
    },
    "carol@smoke.test": {
        "sub": "carol@smoke.test",
        "email": "carol@smoke.test",
        "name": "Carol Pilot",
        "groups": ["P9", "role:P9:approver"],
    },
    "grace@smoke.test": {
        "sub": "grace@smoke.test",
        "email": "grace@smoke.test",
        "name": "Grace Pilot",
        "groups": ["P9", "role:approver"],
    },
    "frank@smoke.test": {
        "sub": "frank@smoke.test",
        "email": "frank@smoke.test",
        "name": "Frank Pilot",
        "groups": ["role:P9:approver"],
    },
    "badrole@smoke.test": {
        "sub": "badrole@smoke.test",
        "email": "badrole@smoke.test",
        "name": "Badrole Pilot",
        "groups": ["P9", "role:bad role"],
    },
    "dave@smoke.test": {
        "sub": "dave@smoke.test",
        "email": "dave@smoke.test",
        "name": "Dave Pilot",
        "groups": ["P10"],
    },
    "bob@smoke.test": {
        "sub": "bob@smoke.test",
        "email": "bob@smoke.test",
        "name": "Bob Pilot",
        "groups": [],
    },
}

_LOCK = threading.Lock()
_AUTH_CODES: dict[str, dict] = {}
_ACCESS_TOKENS: dict[str, str] = {}


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _int_b64url(value: int) -> str:
    return _b64url(value.to_bytes((value.bit_length() + 7) // 8, "big"))


def _client_secret() -> str:
    with open(CLIENT_SECRET_FILE, "r", encoding="utf-8") as handle:
        return handle.read().strip()


def _jwks() -> dict:
    result = subprocess.run(
        ["openssl", "rsa", "-in", KEY_FILE, "-noout", "-modulus"],
        capture_output=True,
        text=True,
        check=True,
    )
    line = [part for part in result.stdout.splitlines() if part.startswith("Modulus=")][-1]
    modulus = int(line.split("=", 1)[1], 16)
    return {
        "keys": [
            {
                "kty": "RSA",
                "use": "sig",
                "alg": "RS256",
                "kid": KID,
                "n": _int_b64url(modulus),
                "e": _int_b64url(65537),
            }
        ]
    }


def _sign_jwt(claims: dict) -> str:
    header = {"alg": "RS256", "typ": "JWT", "kid": KID}
    signing_input = (
        _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        + "."
        + _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    )
    result = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", KEY_FILE],
        input=signing_input.encode("ascii"),
        capture_output=True,
        check=True,
    )
    return signing_input + "." + _b64url(result.stdout)


def _discovery() -> dict:
    return {
        "issuer": ISSUER,
        "authorization_endpoint": f"{ISSUER}/authorize",
        "token_endpoint": f"{ISSUER}/token",
        "userinfo_endpoint": f"{ISSUER}/userinfo",
        "jwks_uri": f"{ISSUER}/jwks",
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code"],
        "subject_types_supported": ["public"],
        "id_token_signing_alg_values_supported": ["RS256"],
        "scopes_supported": ["openid", "email", "profile", "groups"],
        "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"],
        "claims_supported": [
            "iss",
            "sub",
            "aud",
            "exp",
            "iat",
            "nonce",
            "email",
            "email_verified",
            "name",
            "groups",
        ],
    }


def _cookies(header: str | None) -> dict[str, str]:
    result: dict[str, str] = {}
    for part in (header or "").split(";"):
        if "=" not in part:
            continue
        name, _, value = part.partition("=")
        result[name.strip()] = value.strip()
    return result


def _claims_for(user: dict) -> dict:
    return {
        "sub": user["sub"],
        "email": user["email"],
        "email_verified": True,
        "name": user["name"],
        "groups": list(user["groups"]),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "SinanTestOIDC/1.0"

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)
        if path == "/healthz":
            self._json(200, {"status": "ok"})
            return
        if path == "/.well-known/openid-configuration":
            self._json(200, _discovery())
            return
        if path == "/jwks":
            self._json(200, _jwks())
            return
        if path == "/authorize":
            self._authorize(query)
            return
        if path == "/userinfo":
            self._userinfo()
            return
        self._json(404, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/token":
            self._token()
            return
        self._json(404, {"error": "not_found"})

    # -- endpoints ---------------------------------------------------------

    def _authorize(self, query: dict[str, list[str]]) -> None:
        client_id = (query.get("client_id") or [""])[0]
        redirect_uri = (query.get("redirect_uri") or [""])[0]
        response_type = (query.get("response_type") or [""])[0]
        state = (query.get("state") or [""])[0]
        nonce = (query.get("nonce") or [""])[0]
        if client_id != CLIENT_ID:
            self._json(400, {"error": "invalid_client"})
            return
        if redirect_uri != REDIRECT_URI:
            self._json(400, {"error": "invalid_redirect_uri"})
            return
        if response_type != "code":
            self._json(400, {"error": "unsupported_response_type"})
            return
        if not state:
            self._json(400, {"error": "invalid_request", "error_description": "state required"})
            return
        cookies = _cookies(self.headers.get("Cookie"))
        username = cookies.get("oidc_test_user") or DEFAULT_USER
        user = USERS.get(username)
        if user is None:
            self._json(400, {"error": "invalid_request", "error_description": "unknown test user"})
            return
        code = secrets.token_urlsafe(24)
        with _LOCK:
            _AUTH_CODES[code] = {
                "user": username,
                "nonce": nonce,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "issued_at": time.time(),
            }
        location = redirect_uri + "?" + urllib.parse.urlencode({"code": code, "state": state})
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _token(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length else b""
        form = urllib.parse.parse_qs(raw.decode("utf-8"), keep_blank_values=True)
        client_id = (form.get("client_id") or [""])[0]
        client_secret = (form.get("client_secret") or [""])[0]
        auth_header = self.headers.get("Authorization", "")
        if auth_header.lower().startswith("basic "):
            try:
                decoded = base64.b64decode(auth_header.split(" ", 1)[1]).decode("utf-8")
            except Exception:  # noqa: BLE001 - malformed basic auth
                self._json(401, {"error": "invalid_client"})
                return
            basic_id, _, basic_secret = decoded.partition(":")
            client_id = basic_id or client_id
            client_secret = basic_secret or client_secret
        expected_secret = _client_secret()
        if client_id != CLIENT_ID or not hmac.compare_digest(client_secret, expected_secret):
            self._json(401, {"error": "invalid_client"})
            return
        if (form.get("grant_type") or [""])[0] != "authorization_code":
            self._json(400, {"error": "unsupported_grant_type"})
            return
        code = (form.get("code") or [""])[0]
        with _LOCK:
            record = _AUTH_CODES.pop(code, None)
        if record is None:
            self._json(400, {"error": "invalid_grant"})
            return
        redirect_uri = (form.get("redirect_uri") or [record["redirect_uri"]])[0]
        if redirect_uri != record["redirect_uri"]:
            self._json(400, {"error": "invalid_grant", "error_description": "redirect_uri mismatch"})
            return
        user = USERS[record["user"]]
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "sub": user["sub"],
            "aud": CLIENT_ID,
            "iat": now,
            "exp": now + 600,
            "nonce": record["nonce"],
            **_claims_for(user),
        }
        id_token = _sign_jwt(claims)
        access_token = secrets.token_urlsafe(32)
        with _LOCK:
            _ACCESS_TOKENS[access_token] = record["user"]
        self._json(
            200,
            {
                "access_token": access_token,
                "token_type": "Bearer",
                "expires_in": 600,
                "scope": "openid email profile",
                "id_token": id_token,
            },
        )

    def _userinfo(self) -> None:
        auth = self.headers.get("Authorization", "")
        token = auth.split(" ", 1)[1].strip() if auth.lower().startswith("bearer ") else ""
        with _LOCK:
            username = _ACCESS_TOKENS.get(token)
        if username is None:
            self._json(401, {"error": "invalid_token"})
            return
        user = USERS[username]
        self._json(200, _claims_for(user))

    # -- helpers -----------------------------------------------------------

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        # Do not log query strings, codes, tokens or cookies.
        path = urllib.parse.urlsplit(self.path).path
        print(f"oidc-stub: {self.command} {path}", file=sys.stderr, flush=True)


def main() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(
        f"oidc-stub: listening on :{PORT} issuer={ISSUER} client_id={CLIENT_ID}",
        file=sys.stderr,
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
