"""Compose-render check and full check collection for preflight.

Extracted from ``deploy/scripts/preflight.py``; every historical name is
re-exported there for compatibility.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from .common import (
    REQUIRED_KEYS,
    Check,
    ComposeContext,
    DeployError,
    Env,
    deploy_dir,
    parse_env_file,
)
from .nodes import (
    _check_host_node_profile,
    _check_node_mounts,
    _check_node_tokens,
)
from .public import (
    _check_placeholders,
    _check_public_edge,
    _check_secrets,
    _check_tls,
)


def _check_compose_config(
    env_file: Path,
    compose_files: list[str] | None,
    project_name: str | None,
    docker_bin: str,
) -> list[Check]:
    try:
        ctx = ComposeContext.create(
            compose_files=compose_files,
            env_file=env_file,
            project_name=project_name,
            docker_bin=docker_bin,
        )
    except DeployError as error:
        return [Check("FAIL", "compose config", str(error))]
    if shutil.which(docker_bin) is None:
        return [Check("FAIL", "compose config", f"docker executable not found: {docker_bin}")]
    result = ctx.run(["config", "--quiet"], timeout=90, check=False)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        summary = detail[-1] if detail else f"exit {result.returncode}"
        return [Check("FAIL", "compose config", summary)]
    return [Check("PASS", "compose config", "docker compose config accepted the stack and env file")]


def collect_checks(
    *,
    env_file: Path,
    allow_example: bool = False,
    compose_files: list[str] | None = None,
    project_name: str | None = None,
    docker_bin: str = "docker",
    openssl_bin: str | None = None,
    host_node: bool = False,
) -> list[Check]:
    values = parse_env_file(env_file)
    env = Env(values, env_file)
    openssl = openssl_bin if openssl_bin is not None else shutil.which("openssl")
    checks: list[Check] = []
    missing = [key for key in REQUIRED_KEYS if not (env.get(key) or "").strip()]
    if missing:
        checks.append(Check("FAIL", "required settings", f"missing: {', '.join(missing)}"))
    else:
        checks.append(Check("PASS", "required settings", "all required settings are present"))
    checks += _check_placeholders(env, allow_example=allow_example)
    checks += _check_public_edge(env)
    checks += _check_tls(env, openssl=openssl, allow_example=allow_example)
    checks += _check_secrets(env)
    checks += _check_node_tokens(env)
    checks += _check_node_mounts(env)
    checks += _check_host_node_profile(env, host_node=host_node)
    effective_compose_files = compose_files
    if host_node:
        override = str(deploy_dir() / "compose.host-node.yaml")
        if not effective_compose_files:
            effective_compose_files = [
                str(deploy_dir() / "compose.yaml"),
                override,
            ]
        elif override not in effective_compose_files:
            effective_compose_files = [*effective_compose_files, override]
    checks += _check_compose_config(
        env_file, effective_compose_files, project_name, docker_bin
    )
    return checks
