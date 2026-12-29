"""Public edge, placeholder, TLS and secret-file checks for preflight.

Extracted from ``deploy/scripts/preflight.py``; every historical name is
re-exported there for compatibility.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from .common import (
    CONTAINER_CERT_PREFIX,
    HOST_PATTERN,
    PLACEHOLDER_PATTERN,
    Check,
    Env,
    _mode_warning,
    resolve_deploy_path,
)


def _check_public_edge(env: Env) -> list[Check]:
    checks: list[Check] = []
    host = (env.get("AC_PUBLIC_HOST") or "").strip()
    url = (env.get("AC_PUBLIC_URL") or "").strip()
    host_ok = bool(host) and bool(HOST_PATTERN.match(host)) and "://" not in host
    if host_ok and "_" in host:
        checks.append(Check("WARN", "AC_PUBLIC_HOST", f"{host!r} contains '_' which some TLS stacks reject"))
    checks.append(
        Check(
            "PASS" if host_ok else "FAIL",
            "AC_PUBLIC_HOST",
            host if host_ok else f"invalid public hostname: {host!r}",
        )
    )
    parsed = urlsplit(url)
    url_ok = parsed.scheme == "https" and bool(parsed.hostname)
    if not url_ok:
        checks.append(Check("FAIL", "AC_PUBLIC_URL", f"must be an https:// URL, got {url!r}"))
    else:
        if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            checks.append(Check("FAIL", "AC_PUBLIC_URL", "must not contain a path, query or fragment"))
        elif host_ok and parsed.hostname != host:
            checks.append(
                Check(
                    "FAIL",
                    "AC_PUBLIC_URL",
                    f"host {parsed.hostname!r} does not match AC_PUBLIC_HOST {host!r}",
                )
            )
        else:
            checks.append(Check("PASS", "AC_PUBLIC_URL", url))
        if parsed.port and parsed.port != 443:
            checks.append(
                Check(
                    "WARN",
                    "AC_PUBLIC_URL",
                    f"non-default port {parsed.port}; make sure the port mapping and OIDC redirect URI match",
                )
            )
    for key in ("AC_HTTP_PORT", "AC_HTTPS_PORT"):
        raw = env.get(key)
        if raw is None:
            continue
        try:
            port = int(raw)
        except ValueError:
            checks.append(Check("FAIL", key, f"must be an integer, got {raw!r}"))
            continue
        checks.append(
            Check(
                "PASS" if 1 <= port <= 65535 else "FAIL",
                key,
                str(port) if 1 <= port <= 65535 else f"out of range: {port}",
            )
        )
    issuer = (env.get("AC_OIDC_ISSUER_URL") or "").strip()
    issuer_parsed = urlsplit(issuer)
    issuer_ok = issuer_parsed.scheme == "https" and bool(issuer_parsed.hostname)
    checks.append(
        Check(
            "PASS" if issuer_ok else "FAIL",
            "AC_OIDC_ISSUER_URL",
            issuer if issuer_ok else f"must be an https:// OIDC issuer URL, got {issuer!r}",
        )
    )
    domains = (env.get("AC_OIDC_EMAIL_DOMAINS") or "").strip()
    if not domains:
        checks.append(Check("FAIL", "AC_OIDC_EMAIL_DOMAINS", "at least one email domain is required"))
    elif "*" in domains:
        checks.append(
            Check(
                "WARN",
                "AC_OIDC_EMAIL_DOMAINS",
                "contains '*': every account in the IdP may access the pilot; restrict it for production",
            )
        )
    else:
        checks.append(Check("PASS", "AC_OIDC_EMAIL_DOMAINS", domains))
    for key in ("AC_ENFORCE_DEVICE_SCOPE", "AC_ENFORCE_PAIRING_IDENTITY"):
        raw = env.get(key)
        if raw is None:
            continue
        if raw not in {"0", "1"}:
            checks.append(Check("FAIL", key, f"must be 0 or 1, got {raw!r}"))
        elif raw == "0":
            checks.append(
                Check(
                    "WARN",
                    key,
                    "disabled: the phase-1 device-binding / pairing-identity boundary is relaxed",
                )
            )
        else:
            checks.append(Check("PASS", key, "enabled"))
    return checks


def _check_placeholders(env: Env, *, allow_example: bool) -> list[Check]:
    hits: list[str] = []
    for key in sorted(
        {
            "AC_PUBLIC_HOST",
            "AC_PUBLIC_URL",
            "AC_OIDC_ISSUER_URL",
            "AC_OIDC_CLIENT_ID",
            "AC_OIDC_EMAIL_DOMAINS",
            "AC_NODE_SOURCE_HOST_PATH",
            "AC_NODE_ASSERTIONS_HOST_PATH",
        }
    ):
        value = env.get(key) or ""
        if PLACEHOLDER_PATTERN.search(value):
            hits.append(key)
    if not hits:
        return [Check("PASS", "placeholders", "no example/placeholder values in required settings")]
    if allow_example:
        return [Check("WARN", "placeholders", f"example values present for {', '.join(hits)} (allowed by --allow-example)")]
    return [
        Check(
            "FAIL",
            "placeholders",
            f"example/placeholder values present for {', '.join(hits)}; set real production values or pass --allow-example for template validation",
        )
    ]


def _check_tls(
    env: Env, *, openssl: str | None, allow_example: bool = False
) -> list[Check]:
    checks: list[Check] = []
    cert_dir = resolve_deploy_path(env.get("AC_TLS_CERT_DIR") or "./certs")
    if not cert_dir.is_dir():
        return [Check("FAIL", "TLS directory", f"certificate directory not found: {cert_dir}")]
    checks.append(Check("PASS", "TLS directory", str(cert_dir)))
    cert_file = (env.get("AC_TLS_CERT_FILE") or "").strip()
    key_file = (env.get("AC_TLS_KEY_FILE") or "").strip()
    host_files: dict[str, Path] = {}
    for label, container_path in (("certificate", cert_file), ("private key", key_file)):
        if not container_path.startswith(CONTAINER_CERT_PREFIX):
            checks.append(
                Check(
                    "FAIL",
                    f"TLS {label}",
                    f"{container_path!r} must live under {CONTAINER_CERT_PREFIX} so it maps into AC_TLS_CERT_DIR",
                )
            )
            continue
        relative = container_path[len(CONTAINER_CERT_PREFIX) :]
        host_path = (cert_dir / relative).resolve()
        try:
            host_path.relative_to(cert_dir)
        except ValueError:
            checks.append(Check("FAIL", f"TLS {label}", f"path escapes AC_TLS_CERT_DIR: {container_path}"))
            continue
        if not host_path.is_file() or host_path.stat().st_size == 0:
            checks.append(Check("FAIL", f"TLS {label}", f"missing or empty: {host_path}"))
            continue
        host_files[label] = host_path
        checks.append(Check("PASS", f"TLS {label}", str(host_path)))
    key_path = host_files.get("private key")
    if key_path is not None:
        warning = _mode_warning(key_path)
        if warning:
            checks.append(Check("WARN", "TLS private key permissions", warning))
    cert_path = host_files.get("certificate")
    if cert_path is None or key_path is None:
        return checks
    if not openssl:
        checks.append(
            Check("WARN", "TLS certificate validation", "openssl not found; skipped expiry/host/key checks")
        )
        return checks
    host = (env.get("AC_PUBLIC_HOST") or "").strip()

    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [openssl, *args], capture_output=True, text=True, timeout=20, check=False
        )

    expiry = run("x509", "-in", str(cert_path), "-noout", "-checkend", "0")
    checks.append(
        Check(
            "PASS" if expiry.returncode == 0 else "FAIL",
            "TLS certificate expiry",
            "certificate is currently valid" if expiry.returncode == 0 else "certificate is expired or unreadable",
        )
    )
    if host:
        host_check = run("x509", "-in", str(cert_path), "-noout", "-checkhost", host)
        hostname_placeholder = bool(PLACEHOLDER_PATTERN.search(host))
        if host_check.returncode != 0 and allow_example and hostname_placeholder:
            checks.append(
                Check(
                    "WARN",
                    "TLS certificate hostname",
                    f"certificate does not cover placeholder host {host} (allowed by --allow-example)",
                )
            )
        else:
            checks.append(
                Check(
                    "PASS" if host_check.returncode == 0 else "FAIL",
                    "TLS certificate hostname",
                    f"certificate covers {host}" if host_check.returncode == 0 else f"certificate does not cover {host}: {host_check.stderr.strip() or host_check.stdout.strip()}",
                )
            )
    cert_pub = run("x509", "-in", str(cert_path), "-noout", "-pubkey")
    key_pub = run("pkey", "-in", str(key_path), "-pubout")
    keys_match = cert_pub.returncode == 0 and key_pub.returncode == 0 and cert_pub.stdout == key_pub.stdout
    checks.append(
        Check(
            "PASS" if keys_match else "FAIL",
            "TLS key pair",
            "certificate and private key match" if keys_match else "certificate and private key do not match (or key is unreadable/encrypted)",
        )
    )
    return checks


def _check_secrets(env: Env) -> list[Check]:
    checks: list[Check] = []
    secrets_dir = resolve_deploy_path(env.get("AC_SECRETS_DIR") or "./secrets")
    if not secrets_dir.is_dir():
        return [Check("FAIL", "secrets directory", f"not found: {secrets_dir}")]
    checks.append(Check("PASS", "secrets directory", str(secrets_dir)))
    dir_warning = _mode_warning(secrets_dir, expected_max=0o700)
    if dir_warning:
        checks.append(Check("WARN", "secrets directory permissions", dir_warning))

    client_secret = secrets_dir / "oauth2-client-secret"
    if not client_secret.is_file():
        checks.append(Check("FAIL", "OIDC client secret", f"missing: {client_secret}"))
    else:
        raw = client_secret.read_bytes()
        if not raw:
            checks.append(Check("FAIL", "OIDC client secret", "file is empty"))
        elif b"\n" in raw or b"\r" in raw:
            checks.append(
                Check(
                    "FAIL",
                    "OIDC client secret",
                    "must contain the secret only with no trailing newline",
                )
            )
        else:
            checks.append(Check("PASS", "OIDC client secret", f"{len(raw)} bytes, no trailing newline"))
        warning = _mode_warning(client_secret)
        if warning:
            checks.append(Check("WARN", "OIDC client secret permissions", warning))

    cookie_secret = secrets_dir / "oauth2-cookie-secret"
    if not cookie_secret.is_file():
        checks.append(Check("FAIL", "cookie secret", f"missing: {cookie_secret}"))
    else:
        size = cookie_secret.stat().st_size
        if size not in {16, 24, 32}:
            checks.append(
                Check(
                    "FAIL",
                    "cookie secret",
                    f"must be 16, 24 or 32 raw bytes, got {size}; generate with: openssl rand 32 > {cookie_secret}",
                )
            )
        else:
            checks.append(Check("PASS", "cookie secret", f"{size} raw bytes"))
        warning = _mode_warning(cookie_secret)
        if warning:
            checks.append(Check("WARN", "cookie secret permissions", warning))

    node_token = secrets_dir / "node-token"
    if not node_token.is_file():
        checks.append(
            Check(
                "FAIL",
                "node protocol token",
                f"missing: {node_token}; generate with: openssl rand -hex 32 > {node_token}",
            )
        )
    else:
        raw = node_token.read_bytes()
        problems: list[str] = []
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = ""
            problems.append("not valid UTF-8")
        token = text.strip() if text else ""
        if not token and not problems:
            problems.append("file is empty")
        if token:
            if "\n" in token or "\r" in token:
                problems.append("must be a single line (no CR/LF inside the token)")
            if any(char.isspace() for char in token):
                problems.append("must not contain whitespace")
            if "," in token:
                problems.append(
                    "must be a single token (comma lists are coordinator-only rotation config and would be sent literally by the node)"
                )
            if len(token) < 32:
                problems.append(f"too short ({len(token)} chars; need at least 32)")
            elif len(set(token)) < 8:
                problems.append("low character diversity; use a random value")
        if problems:
            checks.append(
                Check(
                    "FAIL",
                    "node protocol token",
                    "; ".join(problems),
                )
            )
        else:
            checks.append(
                Check(
                    "PASS",
                    "node protocol token",
                    f"{len(token)} chars, single token, loaded by node-runner as its own token (per-node mode) or shared token (legacy mode)",
                )
            )
        warning = _mode_warning(node_token)
        if warning:
            checks.append(Check("WARN", "node protocol token permissions", warning))

    env_node_token = env.get("AC_NODE_TOKEN")
    if env_node_token and env_node_token.strip():
        checks.append(
            Check(
                "WARN",
                "AC_NODE_TOKEN override",
                "AC_NODE_TOKEN is set in the environment/env file, but default compose does not pass it to the coordinator; "
                "the stack loads secrets/node-tokens (per-node map) and secrets/node-token (node-runner). "
                "Remove it, or use it only for one-off `docker compose run -e AC_NODE_TOKEN=...` overrides.",
            )
        )

    extra_env = env.get("AC_OAUTH2_PROXY_ENV_FILE")
    if extra_env:
        extra_path = resolve_deploy_path(extra_env)
        if extra_path.is_file():
            warning = _mode_warning(extra_path)
            if warning:
                checks.append(Check("WARN", "oauth2-proxy env file permissions", warning))
            checks.append(Check("PASS", "oauth2-proxy env file", str(extra_path)))
        else:
            checks.append(Check("PASS", "oauth2-proxy env file", "not present (optional)"))

    node_env = env.get("AC_NODE_ENV_FILE")
    # Harness is an explicit operator choice; never fall back to codex.
    harness = (env.get("AC_NODE_HARNESS") or "").strip()
    if harness in {"codex", "claude"}:
        checks.append(Check("PASS", "node harness", f"explicit {harness}"))
    elif not harness:
        checks.append(
            Check(
                "FAIL",
                "node harness",
                "AC_NODE_HARNESS is required and must be set explicitly to codex or claude (no default)",
            )
        )
    else:
        checks.append(
            Check(
                "FAIL",
                "node harness",
                f"AC_NODE_HARNESS must be codex or claude (got: {harness!r}); no default is applied",
            )
        )
    if node_env:
        node_env_path = resolve_deploy_path(node_env)
        if node_env_path.is_file():
            warning = _mode_warning(node_env_path)
            if warning:
                checks.append(Check("WARN", "node env file permissions", warning))
            text = node_env_path.read_text(encoding="utf-8", errors="replace")
            keys = {
                line.split("=", 1)[0].strip()
                for line in text.splitlines()
                if "=" in line and not line.strip().startswith("#")
            }
            if harness in {"codex", "claude"}:
                expected = "OPENAI_API_KEY" if harness == "codex" else "ANTHROPIC_API_KEY"
                if expected in keys:
                    checks.append(Check("PASS", "node harness credentials", f"{expected} present in {node_env_path.name}"))
                else:
                    checks.append(
                        Check(
                            "WARN",
                            "node harness credentials",
                            f"{expected} not found in {node_env_path.name}; ensure the {harness} CLI is logged in inside the node_data volume",
                        )
                    )
        else:
            checks.append(
                Check(
                    "WARN",
                    "node harness credentials",
                    f"optional {node_env_path} not present; rely on CLI login persisted in the node_data volume",
                )
            )
    return checks
