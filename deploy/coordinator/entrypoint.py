#!/usr/bin/env python3
"""Container entrypoint for the coordinator.

Responsibilities that are deployment concerns rather than API semantics:

1. ``services.coordinator.api.main()`` binds ``127.0.0.1`` by default, which is
   correct for local development but unreachable from other containers. The
   deploy stack runs the coordinator only on the internal ``backend`` Docker
   network with no published ports, so this wrapper overrides the bind address
   to ``0.0.0.0`` (or ``AC_COORDINATOR_HOST``).

2. Node protocol authentication is wired from Docker secrets before calling
   ``api.main()``:

   - **per-node mode (default, ``AC_NODE_AUTH_MODE=per-node``)**: the JSON map
     of ``nodeId -> token | [token, ...]`` is delivered as a Docker secret at
     ``/run/secrets/node_tokens`` and exposed to ``api.main()`` through
     ``AC_NODE_TOKENS_FILE``. A legacy ``AC_NODE_TOKEN`` value is not loaded
     (and is ignored/rejected by the coordinator in per-node mode).
   - **shared mode (legacy, ``AC_NODE_AUTH_MODE=shared``)**: the shared token
     secret at ``/run/secrets/node_token`` is loaded into ``AC_NODE_TOKEN``
     (an explicit non-empty ``AC_NODE_TOKEN`` environment value still wins for
     one-off ``docker compose run -e`` usage).

   Identity mode, project claims, device scope, SQLite path and logging stay
   entirely in ``api.main()``.

The token value is never printed or passed on the command line.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Mapping

# Running a script file puts /usr/local/bin (not /app) on sys.path; add the
# application directory explicitly so the packaged services/node modules import.
APP_DIR = os.environ.get("AC_APP_DIR", "/app")
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

DEFAULT_NODE_TOKEN_FILE = "/run/secrets/node_token"
DEFAULT_NODE_TOKENS_FILE = "/run/secrets/node_tokens"
NODE_AUTH_MODE_ENV = "AC_NODE_AUTH_MODE"
PER_NODE_MODE = "per-node"
SHARED_MODE = "shared"


def _clean_token(raw: str, source: str) -> str:
    token = raw.strip()
    if not token:
        raise SystemExit(f"node protocol token is empty ({source})")
    if "\n" in token or "\r" in token:
        raise SystemExit(
            f"node protocol token must be a single line without CR/LF ({source})"
        )
    return token


def load_node_token(
    environ: Mapping[str, str] | None = None,
    *,
    token_file: str | Path | None = None,
) -> str | None:
    """Resolve the node protocol token from env override or Docker secret.

    Returns ``None`` when neither is configured (local/dev token-less mode).
    An existing but empty or multi-line secret file is a configuration error.
    """

    env = os.environ if environ is None else environ
    override = env.get("AC_NODE_TOKEN")
    if override is not None and override.strip():
        return _clean_token(override, "AC_NODE_TOKEN")
    path = Path(
        token_file
        or env.get("AC_NODE_TOKEN_FILE")
        or DEFAULT_NODE_TOKEN_FILE
    )
    if path.is_file():
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError as error:
            raise SystemExit(f"cannot read node protocol token secret {path}: {error}") from error
        if not raw.strip():
            raise SystemExit(f"node protocol token secret is empty: {path}")
        return _clean_token(raw, str(path))
    return None


def resolve_node_auth_mode(
    environ: Mapping[str, str] | None = None,
    *,
    tokens_file: str | Path | None = None,
) -> str:
    """Resolve ``per-node`` vs legacy ``shared`` node auth mode.

    An explicit ``AC_NODE_AUTH_MODE`` wins. Otherwise per-node mode is selected
    when ``AC_NODE_TOKENS``/``AC_NODE_TOKENS_FILE`` is configured or the default
    per-node secret file is present; local/dev runs without the map keep the
    legacy shared-token (or token-less) behavior.
    """

    env = os.environ if environ is None else environ
    raw_mode = (env.get(NODE_AUTH_MODE_ENV) or "").strip().lower()
    if raw_mode:
        if raw_mode not in {PER_NODE_MODE, SHARED_MODE}:
            raise SystemExit(
                f"unsupported {NODE_AUTH_MODE_ENV}: {raw_mode!r} "
                f"(expected {PER_NODE_MODE!r} or {SHARED_MODE!r})"
            )
        return raw_mode
    if (env.get("AC_NODE_TOKENS") or "").strip() or (
        env.get("AC_NODE_TOKENS_FILE") or ""
    ).strip():
        return PER_NODE_MODE
    path = Path(tokens_file or DEFAULT_NODE_TOKENS_FILE)
    if path.is_file():
        return PER_NODE_MODE
    return SHARED_MODE


def load_node_tokens_config(
    environ: Mapping[str, str] | None = None,
    *,
    tokens_file: str | Path | None = None,
) -> str:
    """Validate the per-node token map source and return a descriptor.

    Returns ``"AC_NODE_TOKENS"`` for an inline JSON map or the path to the map
    file. The coordinator API performs the full JSON/token validation and
    fails fast on malformed content; this wrapper only verifies that the
    configured secret file exists, is readable and non-empty before startup.
    Values are never printed.
    """

    env = os.environ if environ is None else environ
    if (env.get("AC_NODE_TOKENS") or "").strip():
        return "AC_NODE_TOKENS"
    raw_path = (env.get("AC_NODE_TOKENS_FILE") or "").strip()
    path = Path(raw_path or tokens_file or DEFAULT_NODE_TOKENS_FILE)
    if not path.is_file():
        raise SystemExit(
            f"per-node node token map secret not found: {path}; "
            f"mount a JSON map (nodeId -> token or rotation list) or set "
            f"AC_NODE_TOKENS/AC_NODE_TOKENS_FILE"
        )
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as error:
        raise SystemExit(
            f"cannot read per-node node token map secret {path}: {error}"
        ) from error
    if not raw.strip():
        raise SystemExit(f"per-node node token map secret is empty: {path}")
    return str(path)


def main() -> None:
    host = (os.environ.get("AC_COORDINATOR_HOST") or "0.0.0.0").strip()
    if not host:
        host = "0.0.0.0"
    raw_port = (os.environ.get("AC_COORDINATOR_PORT") or "8080").strip()
    try:
        port = int(raw_port)
    except ValueError as error:
        raise SystemExit(f"invalid AC_COORDINATOR_PORT: {raw_port!r}") from error
    if not 1 <= port <= 65535:
        raise SystemExit(f"AC_COORDINATOR_PORT out of range: {port}")

    node_auth_mode = resolve_node_auth_mode()
    if node_auth_mode == PER_NODE_MODE:
        map_source = load_node_tokens_config()
        if map_source != "AC_NODE_TOKENS":
            os.environ["AC_NODE_TOKENS_FILE"] = map_source
        print(
            "coordinator-entrypoint: per-node node protocol authentication enabled "
            f"(map source: {map_source}; values not printed)",
            file=sys.stderr,
            flush=True,
        )
        if (os.environ.get("AC_NODE_TOKEN") or "").strip():
            print(
                "coordinator-entrypoint: per-node mode active; any AC_NODE_TOKEN "
                "shared token is ignored/rejected for node routes",
                file=sys.stderr,
                flush=True,
            )
    else:
        node_token = load_node_token()
        if node_token is None:
            print(
                "coordinator-entrypoint: warning: no node protocol token configured; "
                "node protocol calls are unauthenticated (dev behavior)",
                file=sys.stderr,
                flush=True,
            )
        else:
            os.environ["AC_NODE_TOKEN"] = node_token
            print(
                "coordinator-entrypoint: shared node protocol token authentication "
                "enabled (legacy shared mode; token value not printed)",
                file=sys.stderr,
                flush=True,
            )

    from services.coordinator import api

    original_create_server = api.create_server

    def create_server(app, host: str = host, port: int = port):
        return original_create_server(app, host=host, port=port)

    api.create_server = create_server  # type: ignore[assignment]
    api.main()


if __name__ == "__main__":
    sys.exit(main())
