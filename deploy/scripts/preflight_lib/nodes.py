"""Node token, assertion mount and host-node profile checks for preflight.

Extracted from ``deploy/scripts/preflight.py``; every historical name is
re-exported there for compatibility.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .common import (
    CONTAINER_ASSERTION_PREFIX,
    Check,
    Env,
    _mode_warning,
    deploy_dir,
    resolve_deploy_path,
)


_NODE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _node_map_token_problems(token: str) -> list[str]:
    problems: list[str] = []
    if "\n" in token or "\r" in token:
        problems.append("contains CR/LF")
    if any(char.isspace() for char in token):
        problems.append("contains whitespace")
    if len(token) < 32:
        problems.append(f"too short ({len(token)} chars; need at least 32)")
    elif len(set(token)) < 8:
        problems.append("low character diversity; use a random value")
    return problems


def _check_node_tokens(env: Env) -> list[Check]:
    """Validate the per-node token map and node-runner token consistency.

    Default per-node mode requires ``secrets/node-tokens`` (JSON object:
    ``nodeId -> token | [token, ...]``) and requires ``secrets/node-token`` to
    match one of the tokens mapped to ``AC_NODE_ID``. Legacy shared mode
    (``AC_NODE_AUTH_MODE=shared``) only warns; the map is still validated when
    present. Token values are never printed.
    """

    checks: list[Check] = []
    secrets_dir = resolve_deploy_path(env.get("AC_SECRETS_DIR") or "./secrets")
    if not secrets_dir.is_dir():
        return checks

    raw_mode = (env.get("AC_NODE_AUTH_MODE") or "per-node").strip().lower()
    if raw_mode not in {"per-node", "shared"}:
        checks.append(
            Check(
                "FAIL",
                "node auth mode",
                f"unsupported AC_NODE_AUTH_MODE {raw_mode!r}; expected 'per-node' or 'shared'",
            )
        )
        return checks
    if raw_mode == "shared":
        checks.append(
            Check(
                "WARN",
                "node auth mode",
                "legacy shared-token mode (AC_NODE_AUTH_MODE=shared); per-node isolation and rotation lists are disabled",
            )
        )
    else:
        checks.append(
            Check("PASS", "node auth mode", "per-node (AC_NODE_AUTH_MODE=per-node)")
        )

    map_path = secrets_dir / "node-tokens"
    normalized: dict[str, list[str]] | None = None
    if not map_path.is_file():
        checks.append(
            Check(
                "FAIL",
                "node token map",
                f"missing: {map_path}; generate a JSON map (nodeId -> token or rotation list), see deploy/secrets/README.md",
            )
        )
    else:
        try:
            raw = map_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            checks.append(
                Check("FAIL", "node token map", f"cannot read {map_path}: {error}")
            )
            raw = ""
        if raw:
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                checks.append(
                    Check("FAIL", "node token map", "not valid JSON (must be a JSON object)")
                )
                parsed = None
            if parsed is not None:
                if not isinstance(parsed, dict):
                    checks.append(
                        Check("FAIL", "node token map", "must be a JSON object mapping nodeId to token(s)")
                    )
                elif not parsed:
                    checks.append(
                        Check("FAIL", "node token map", "map is empty; at least one node id is required")
                    )
                else:
                    problems: list[str] = []
                    candidate_map: dict[str, list[str]] = {}
                    token_owners: dict[str, str] = {}
                    rotation_nodes: list[str] = []
                    for raw_node_id, raw_value in parsed.items():
                        node_id = raw_node_id.strip() if isinstance(raw_node_id, str) else ""
                        if not isinstance(raw_node_id, str) or not node_id:
                            problems.append("node ids must be non-empty strings")
                            continue
                        if not _NODE_ID_RE.match(node_id):
                            problems.append(
                                f"node id {node_id!r} has unsupported characters (use letters, digits, '.', '_', ':', '-')"
                            )
                            continue
                        if node_id in candidate_map:
                            problems.append(f"duplicate node id {node_id}")
                            continue
                        if isinstance(raw_value, str):
                            candidates = raw_value.split(",")
                        elif isinstance(raw_value, list):
                            candidates = raw_value
                        else:
                            problems.append(
                                f"node {node_id}: token must be a string or list of strings"
                            )
                            continue
                        tokens: list[str] = []
                        for index, candidate in enumerate(candidates):
                            if not isinstance(candidate, str):
                                problems.append(
                                    f"node {node_id}: token entry {index + 1} must be a string"
                                )
                                continue
                            token = candidate.strip()
                            if not token:
                                problems.append(
                                    f"node {node_id}: token entry {index + 1} is empty"
                                )
                                continue
                            token_problems = _node_map_token_problems(token)
                            if token_problems:
                                problems.append(
                                    f"node {node_id}: token entry {index + 1}: "
                                    + "; ".join(token_problems)
                                )
                                continue
                            if token not in tokens:
                                tokens.append(token)
                        if not tokens:
                            problems.append(f"node {node_id}: no usable token")
                            continue
                        if len(tokens) > 1:
                            rotation_nodes.append(node_id)
                        for token in tokens:
                            owner = token_owners.get(token)
                            if owner is not None and owner != node_id:
                                problems.append(
                                    f"nodes {owner} and {node_id} share a token; tokens must be unique per node"
                                )
                            token_owners[token] = node_id
                        candidate_map[node_id] = tokens
                    if problems:
                        checks.append(
                            Check(
                                "FAIL",
                                "node token map",
                                "; ".join(dict.fromkeys(problems)),
                            )
                        )
                    else:
                        normalized = candidate_map
                        rotation = (
                            f", rotation lists for {', '.join(rotation_nodes)}"
                            if rotation_nodes
                            else ""
                        )
                        checks.append(
                            Check(
                                "PASS",
                                "node token map",
                                f"{len(candidate_map)} node id(s){rotation}; values not printed",
                            )
                        )
        warning = _mode_warning(map_path)
        if warning:
            checks.append(Check("WARN", "node token map permissions", warning))

    node_token_path = secrets_dir / "node-token"
    node_token = ""
    if node_token_path.is_file():
        try:
            node_token = node_token_path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            node_token = ""
    node_id = (env.get("AC_NODE_ID") or "N3").strip()
    if raw_mode == "per-node":
        if normalized is not None:
            if node_id not in normalized:
                checks.append(
                    Check(
                        "FAIL",
                        "node token consistency",
                        f"AC_NODE_ID={node_id!r} is not a key in {map_path.name}",
                    )
                )
            elif node_token and node_token not in normalized[node_id]:
                checks.append(
                    Check(
                        "FAIL",
                        "node token consistency",
                        f"{node_token_path.name} does not match any token mapped to AC_NODE_ID={node_id!r} in {map_path.name}; update both secrets together",
                    )
                )
            elif node_token:
                rotation_note = (
                    f" (rotation list of {len(normalized[node_id])})"
                    if len(normalized[node_id]) > 1
                    else ""
                )
                checks.append(
                    Check(
                        "PASS",
                        "node token consistency",
                        f"{node_token_path.name} matches AC_NODE_ID={node_id!r}{rotation_note}; coordinator loads per-node map",
                    )
                )
    return checks


def _check_node_mounts(env: Env) -> list[Check]:
    checks: list[Check] = []

    def check_directory(key: str, label: str) -> Path | None:
        raw = env.get(key)
        if not raw or not raw.strip():
            return None  # Already reported by the required settings check.
        path = resolve_deploy_path(raw)
        if not path.is_dir():
            checks.append(Check("FAIL", label, f"not found: {path}"))
            return None
        checks.append(Check("PASS", label, str(path)))
        return path

    check_directory("AC_NODE_SOURCE_HOST_PATH", "node source directory")
    assertions_dir = check_directory("AC_NODE_ASSERTIONS_HOST_PATH", "node assertions directory")
    packs_raw = (env.get("AC_NODE_ASSERTION_PACKS") or "").replace(",", " ")
    packs = [token for token in packs_raw.split() if token]
    if not packs:
        checks.append(Check("FAIL", "node assertion packs", "AC_NODE_ASSERTION_PACKS is empty"))
        return checks
    if assertions_dir is None:
        return checks
    for pack in packs:
        if not pack.startswith(CONTAINER_ASSERTION_PREFIX):
            checks.append(
                Check(
                    "FAIL",
                    "node assertion packs",
                    f"{pack!r} must be inside {CONTAINER_ASSERTION_PREFIX} so it maps to AC_NODE_ASSERTIONS_HOST_PATH",
                )
            )
            continue
        relative = pack[len(CONTAINER_ASSERTION_PREFIX) :]
        host_path = (assertions_dir / relative).resolve()
        try:
            host_path.relative_to(assertions_dir)
        except ValueError:
            checks.append(Check("FAIL", "node assertion packs", f"path escapes assertions dir: {pack}"))
            continue
        if host_path.is_file():
            checks.append(Check("PASS", "node assertion pack", f"{pack} -> {host_path}"))
        else:
            checks.append(Check("FAIL", "node assertion pack", f"missing: {pack} ({host_path})"))
    return checks


def _check_host_node_profile(env: Env, *, host_node: bool) -> list[Check]:
    """Validate the optional host-node gateway profile configuration.

    The gateway profile is an explicit opt-in compose override
    (compose.host-node.yaml). This check is always run for the port/file
    assumptions; ``--host-node`` additionally validates the rendered compose
    config with the override. Full gateway route/network invariants are
    asserted by validate.sh and the deploy unit tests.
    """

    checks: list[Check] = []
    override = deploy_dir() / "compose.host-node.yaml"
    caddyfile = deploy_dir() / "caddy" / "host-node-gateway.Caddyfile"
    raw_port = (env.get("AC_HOST_NODE_GATEWAY_PORT") or "18087").strip()
    try:
        port = int(raw_port)
    except ValueError:
        checks.append(
            Check(
                "FAIL",
                "host-node gateway",
                f"AC_HOST_NODE_GATEWAY_PORT is not an integer: {raw_port!r}",
            )
        )
        return checks
    if not 1 <= port <= 65535:
        checks.append(
            Check(
                "FAIL",
                "host-node gateway",
                f"AC_HOST_NODE_GATEWAY_PORT out of range: {port}",
            )
        )
        return checks
    http_port = (env.get("AC_HTTP_PORT") or "80").strip()
    https_port = (env.get("AC_HTTPS_PORT") or "443").strip()
    collisions = [
        label
        for label, value in (("AC_HTTP_PORT", http_port), ("AC_HTTPS_PORT", https_port))
        if value == str(port)
    ]
    if collisions:
        checks.append(
            Check(
                "FAIL",
                "host-node gateway",
                f"AC_HOST_NODE_GATEWAY_PORT={port} collides with {', '.join(collisions)}",
            )
        )
    elif port < 1024:
        checks.append(
            Check(
                "WARN",
                "host-node gateway",
                f"AC_HOST_NODE_GATEWAY_PORT={port} is privileged (<1024); prefer a high loopback port",
            )
        )
    else:
        checks.append(
            Check(
                "PASS",
                "host-node gateway",
                f"loopback port 127.0.0.1:{port} (optional host-node profile)",
            )
        )
    if not override.is_file():
        checks.append(
            Check(
                "FAIL" if host_node else "WARN",
                "host-node gateway override",
                f"missing: {override}",
            )
        )
    else:
        text = override.read_text(encoding="utf-8", errors="replace")
        required = (
            "127.0.0.1:${AC_HOST_NODE_GATEWAY_PORT:-18087}:8080",
            "host-node-gateway",
            "read_only: true",
            "cap_drop:",
            "no-new-privileges:true",
        )
        missing = [needle for needle in required if needle not in text]
        if missing:
            checks.append(
                Check(
                    "FAIL" if host_node else "WARN",
                    "host-node gateway override",
                    "missing expected loopback/hardening settings: " + ", ".join(missing),
                )
            )
        else:
            checks.append(
                Check(
                    "PASS",
                    "host-node gateway override",
                    "loopback-only published gateway; coordinator not published",
                )
            )
    if not caddyfile.is_file():
        checks.append(
            Check(
                "FAIL" if host_node else "WARN",
                "host-node gateway Caddyfile",
                f"missing: {caddyfile}",
            )
        )
    else:
        text = caddyfile.read_text(encoding="utf-8", errors="replace")
        required = (
            "host-node gateway: path or method not allowed",
            "request_header -X-Node-Id",
            "request_header -X-Authenticated-Subject",
            "X-Node-Token delete",
        )
        missing = [needle for needle in required if needle not in text]
        if missing:
            checks.append(
                Check(
                    "FAIL" if host_node else "WARN",
                    "host-node gateway Caddyfile",
                    "missing expected allowlist/header/log settings: " + ", ".join(missing),
                )
            )
        else:
            checks.append(
                Check(
                    "PASS",
                    "host-node gateway Caddyfile",
                    "node-only allowlist, identity/X-Node-Id stripping, default 403, log redaction",
                )
            )
    return checks
