"""Command-line entrypoint and bind/coordinator resolution for the web client.

``build_parser``/``main`` implement ``python -m clients.web.server`` and keep
all CLI flags and environment variables backwards compatible.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from typing import Mapping

from ..host_bridge import validate_host_bridge_url
from .http_server import (
    DEFAULT_COORDINATOR_URL,
    DEFAULT_HOST,
    DEFAULT_PORT,
    WebClientServer,
)
from .identity import (
    DEFAULT_IDENTITY_HEADER,
    DEFAULT_IDENTITY_ROLES_HEADER,
    DEFAULT_PROJECT_CLAIMS_HEADER,
    resolve_identity_config,
)


def resolve_bind_config(
    host: str | None = None,
    port: str | int | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[str, int]:
    """Resolve the listen host/port from CLI values or ``AC_WEB_*`` env vars."""

    environment = os.environ if env is None else env
    resolved_host = (
        host if host is not None else environment.get("AC_WEB_HOST", DEFAULT_HOST)
    )
    if not isinstance(resolved_host, str) or not resolved_host.strip():
        raise ValueError("web host must not be empty")
    raw_port = port if port is not None else environment.get("AC_WEB_PORT", DEFAULT_PORT)
    try:
        resolved_port = int(raw_port)
    except (TypeError, ValueError) as error:
        raise ValueError(f"invalid web port {raw_port!r}") from error
    if resolved_port < 1 or resolved_port > 65535:
        raise ValueError("web port must be between 1 and 65535")
    return resolved_host.strip(), resolved_port


def resolve_coordinator_url(
    coordinator: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    environment = os.environ if env is None else env
    value = (
        coordinator
        if coordinator is not None
        else environment.get("AC_COORDINATOR_URL", DEFAULT_COORDINATOR_URL)
    )
    if not isinstance(value, str) or not value.strip():
        raise ValueError("coordinator URL must not be empty")
    return value.strip().rstrip("/")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Serve the Sinan browser client and API proxy."
    )
    parser.add_argument(
        "--coordinator",
        default=None,
        help=(
            "coordinator base URL (env AC_COORDINATOR_URL; default "
            f"{DEFAULT_COORDINATOR_URL})"
        ),
    )
    parser.add_argument(
        "--host",
        default=None,
        help=f"listen host (env AC_WEB_HOST; default {DEFAULT_HOST})",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=f"listen port (env AC_WEB_PORT; default {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--identity-mode",
        default=None,
        help=(
            "dev or trusted-header (env AC_WEB_IDENTITY_MODE; default dev). "
            "trusted-header requires an authenticating reverse proxy."
        ),
    )
    parser.add_argument(
        "--identity-header",
        default=None,
        help=(
            "trusted upstream identity header (env AC_WEB_IDENTITY_HEADER; "
            f"default {DEFAULT_IDENTITY_HEADER}); only valid in trusted-header mode"
        ),
    )
    parser.add_argument(
        "--project-claims-header",
        default=None,
        help=(
            "optional trusted upstream project-claims header "
            "(env AC_WEB_PROJECT_CLAIMS_HEADER; "
            f"default {DEFAULT_PROJECT_CLAIMS_HEADER}); comma-separated project "
            "ids; only valid in trusted-header mode"
        ),
    )
    parser.add_argument(
        "--identity-roles-header",
        default=None,
        help=(
            "optional trusted upstream roles header "
            "(env AC_WEB_IDENTITY_ROLES_HEADER; "
            f"default {DEFAULT_IDENTITY_ROLES_HEADER}; '-' or empty disables); "
            "only valid in trusted-header mode; dev mode never trusts roles"
        ),
    )
    parser.add_argument(
        "--group-role-prefix",
        default=None,
        help=(
            "trusted project-claims group prefix for OIDC group-to-roles "
            "mapping (env AC_WEB_GROUP_ROLE_PREFIX; default role:; empty "
            "string disables extraction); tokens starting with the prefix are "
            "extracted as roles and never forwarded as project claims; only "
            "used in trusted-header mode"
        ),
    )
    parser.add_argument(
        "--host-bridge",
        default=None,
        help=(
            "optional local Sinan Host Admin URL for project directory "
            "selection (env AC_WEB_HOST_BRIDGE); loopback only unless remote "
            "management is explicitly enabled"
        ),
    )
    parser.add_argument(
        "--host-bridge-token-file",
        default=None,
        help=(
            "file containing the Host Admin bearer token (env "
            "AC_WEB_HOST_TOKEN_FILE); the token is never sent to the browser"
        ),
    )
    parser.add_argument(
        "--host-bridge-allow-trusted",
        action="store_true",
        help=(
            "explicitly allow the Host bridge in trusted-header mode (off by "
            "default); every bridge request still requires trusted identity"
        ),
    )
    parser.add_argument(
        "--host-bridge-allow-remote",
        action="store_true",
        help="allow a non-loopback Host Admin URL (explicit opt-in)",
    )
    parser.add_argument(
        "--host-bridge-allow-remote-client",
        action="store_true",
        help=(
            "allow non-loopback browser clients to call the Host bridge "
            "(local dev/LAN only; explicit opt-in)"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        identity = resolve_identity_config(
            args.identity_mode,
            args.identity_header,
            os.environ,
            project_claims_header=args.project_claims_header,
            roles_header=args.identity_roles_header,
            group_role_prefix=args.group_role_prefix,
        )
        host, port = resolve_bind_config(args.host, args.port, os.environ)
        coordinator_url = resolve_coordinator_url(args.coordinator, os.environ)
        def _flag(value: bool, env_name: str) -> bool:
            raw = os.environ.get(env_name, "").strip().lower()
            return bool(value) or raw in {"1", "true", "yes", "on"}

        host_bridge_url = (
            args.host_bridge
            or os.environ.get("AC_WEB_HOST_BRIDGE", "").strip()
            or None
        )
        host_bridge_token_file = (
            args.host_bridge_token_file
            or os.environ.get("AC_WEB_HOST_TOKEN_FILE", "").strip()
            or None
        )
        host_bridge_allow_trusted = _flag(
            args.host_bridge_allow_trusted,
            "AC_WEB_HOST_BRIDGE_ALLOW_TRUSTED",
        )
        host_bridge_allow_remote = _flag(
            args.host_bridge_allow_remote,
            "AC_WEB_HOST_BRIDGE_ALLOW_REMOTE",
        )
        host_bridge_allow_remote_client = _flag(
            args.host_bridge_allow_remote_client,
            "AC_WEB_HOST_BRIDGE_ALLOW_REMOTE_CLIENT",
        )
        if host_bridge_url:
            validate_host_bridge_url(
                host_bridge_url,
                allow_remote=host_bridge_allow_remote,
            )
    except ValueError as error:
        parser.error(str(error))

    logging.basicConfig(level=logging.INFO)
    server = WebClientServer(
        (host, port),
        coordinator_url,
        identity_mode=identity.mode,
        identity_header=identity.identity_header,
        project_claims_header=identity.project_claims_header,
        roles_header=(
            identity.roles_header
            if identity.roles_header is not None
            else ("-" if identity.mode == "trusted-header" else None)
        ),
        group_role_prefix=identity.group_role_prefix,
        host_bridge_url=host_bridge_url,
        host_bridge_token_file=host_bridge_token_file,
        host_bridge_allow_trusted=host_bridge_allow_trusted,
        host_bridge_allow_remote=host_bridge_allow_remote,
        host_bridge_allow_remote_client=host_bridge_allow_remote_client,
    )
    bind_host, bind_port = server.server_address[:2]
    print(
        f"Minimal client: http://{bind_host}:{bind_port} ({identity.mode})",
        flush=True,
    )
    print(f"Coordinator: {coordinator_url}", flush=True)
    if host_bridge_url:
        if identity.mode == "trusted-header" and not host_bridge_allow_trusted:
            print(
                "Host bridge: disabled in trusted-header mode (set "
                "AC_WEB_HOST_BRIDGE_ALLOW_TRUSTED=1 to opt in explicitly)",
                flush=True,
            )
        else:
            print(
                f"Host bridge: {host_bridge_url} (token stays server-side)",
                flush=True,
            )
    if identity.mode == "trusted-header":
        print(
            "Trusted identity header: "
            f"{identity.identity_header} (the upstream auth proxy must inject it "
            "and strip client-supplied copies)",
            flush=True,
        )
        print(
            "Trusted project claims header: "
            f"{identity.project_claims_header} (optional comma-separated project "
            "ids; the upstream auth proxy must strip client copies)",
            flush=True,
        )
        if identity.roles_header:
            print(
                "Trusted roles header: "
                f"{identity.roles_header} (optional roles for approver "
                "authorization; the upstream auth proxy must strip client "
                "copies and inject roles-only values)",
                flush=True,
            )
        else:
            print(
                "Trusted roles header: disabled (roles-derived approver "
                "authorization unavailable from this proxy)",
                flush=True,
            )
        if identity.group_role_prefix:
            print(
                "OIDC group-to-roles prefix: "
                f"{identity.group_role_prefix!r} (groups in the project-claims "
                "header starting with this prefix become role tokens and are "
                "never forwarded as projects; e.g. role:P9:approver, "
                "role:approver)",
                flush=True,
            )
        else:
            print(
                "OIDC group-to-roles prefix: disabled (role:... groups are "
                "treated as project claims as before)",
                flush=True,
            )
    elif bind_host not in {"127.0.0.1", "localhost", "::1"}:
        print(
            "WARNING: dev identity mode forwards browser-supplied X-Actor; "
            "use trusted-header mode in production.",
            file=sys.stderr,
        )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
