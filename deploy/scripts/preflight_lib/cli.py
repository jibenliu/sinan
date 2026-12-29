"""Pre-deployment checks for the Sinan pilot stack (formerly AgentConsistency).

Reads deploy/.env (or --env-file), validates configuration, TLS material,
OIDC/cookie secrets, node source/assertion mounts and renders the compose
configuration. It never prints secret values, never starts containers and
never modifies files.

Exit codes: 0 = all checks passed (warnings allowed), 1 = at least one failure.

Examples:

    python3 deploy/scripts/preflight.py
    python3 deploy/scripts/preflight.py --allow-example  # template validation
    python3 deploy/scripts/preflight.py --env-file /etc/sinan/pilot.env
"""

# The module docstring above is the historical preflight ``--help`` epilog
# (``argparse`` uses it via ``epilog=__doc__``); keep it aligned with
# preflight.py, which re-exports this CLI.

from __future__ import annotations

import argparse
import os
import sys

from .common import DeployError, canonical, deploy_dir
from .compose import collect_checks


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate the Sinan pilot deployment (formerly AgentConsistency) before starting it.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="Environment file to validate (default: deploy/.env).",
    )
    parser.add_argument(
        "--allow-example",
        action="store_true",
        help="Permit the placeholder example values from deploy/.env.example.",
    )
    parser.add_argument(
        "--host-node",
        action="store_true",
        help=(
            "Validate the optional host-node gateway profile: check the loopback "
            "gateway config and render compose with compose.host-node.yaml."
        ),
    )
    parser.add_argument(
        "--compose-file",
        action="append",
        default=None,
        help="Compose file to use; repeat for overrides.",
    )
    parser.add_argument(
        "--project-name",
        default=None,
        help="Compose project name.",
    )
    parser.add_argument(
        "--docker-bin",
        default=None,
        help="Docker executable (default: docker).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    env_file = (
        canonical(args.env_file)
        if args.env_file
        else (deploy_dir() / ".env").resolve()
    )
    if not env_file.is_file():
        if args.allow_example and not args.env_file:
            env_file = (deploy_dir() / ".env.example").resolve()
        else:
            print(
                f"error: environment file not found: {env_file}\n"
                "copy deploy/.env.example to deploy/.env and fill in real values "
                "(or pass --env-file)",
                file=sys.stderr,
            )
            return 1
    docker_bin = args.docker_bin or os.environ.get("AC_DOCKER_BIN") or "docker"
    try:
        checks = collect_checks(
            env_file=env_file,
            allow_example=args.allow_example,
            compose_files=args.compose_file,
            project_name=args.project_name,
            docker_bin=docker_bin,
            host_node=args.host_node,
        )
    except DeployError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"Sinan pilot preflight: {env_file}")
    for check in checks:
        print(f"  [{check.level}] {check.name}: {check.detail}")
    failures = [check for check in checks if check.level == "FAIL"]
    warnings = [check for check in checks if check.level == "WARN"]
    print("")
    if failures:
        print(f"preflight failed: {len(failures)} failure(s), {len(warnings)} warning(s)")
        return 1
    print(f"preflight passed: {len(checks)} check(s), {len(warnings)} warning(s)")
    return 0
