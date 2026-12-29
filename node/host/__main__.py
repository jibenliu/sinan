"""Command line entry point for the generic Sinan local Host."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
from pathlib import Path
from typing import Any

from node.adapters.sync.http import resolve_node_token

from .client import HostAdminClient
from .errors import HostError
from .manager import (
    DEFAULT_COORDINATOR,
    DEFAULT_HOST_BIND,
    DEFAULT_HOST_PORT,
    HostManager,
)
from .registry import TOKEN_FILE
from .server import create_server


def _default_data_dir() -> Path:
    raw = os.environ.get("AC_HOST_DATA_DIR", "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return (Path.home() / ".sinan" / "host").resolve()


def _token_file(data_dir: str | os.PathLike[str] | None) -> Path:
    return (Path(data_dir).expanduser().resolve() if data_dir else _default_data_dir()) / TOKEN_FILE


def _load_node_token_map(path: str | None) -> dict[str, str] | None:
    if not path:
        return None
    source = Path(path).expanduser()
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SystemExit(f"error: cannot read node token map: {error}") from error
    if not isinstance(raw, dict):
        raise SystemExit("error: node token map must be a JSON object")
    result: dict[str, str] = {}
    for node_id, value in raw.items():
        if not isinstance(node_id, str) or not node_id.strip():
            raise SystemExit("error: node token map keys must be non-empty node ids")
        token = ""
        if isinstance(value, str):
            token = value.split(",", 1)[0].strip()
        elif isinstance(value, list) and value and isinstance(value[0], str):
            token = value[0].strip()
        if not token:
            raise SystemExit(f"error: node token map entry for {node_id} is empty")
        result[node_id.strip()] = token
    return result


def _print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _client(args: argparse.Namespace) -> HostAdminClient:
    token_file = getattr(args, "token_file", None) or _token_file(
        getattr(args, "data_dir", None)
    )
    return HostAdminClient(
        getattr(args, "url", None) or f"http://127.0.0.1:{DEFAULT_HOST_PORT}",
        token_file=token_file,
    )


def _add_common_client_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--url", default=f"http://127.0.0.1:{DEFAULT_HOST_PORT}")
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--token-file", default=None)


def _cmd_run(args: argparse.Namespace) -> int:
    bind_host = args.bind.strip()
    if bind_host not in {"127.0.0.1", "localhost", "::1"} and not args.allow_remote_admin:
        raise SystemExit(
            "error: Host Admin API binds to loopback by default; pass "
            "--allow-remote-admin only for a trusted, firewalled management network"
        )
    try:
        shared_token = resolve_node_token(
            None,
            token_file=args.node_token_file,
        )
    except ValueError as error:
        raise SystemExit(f"error: {error}") from error
    node_tokens = _load_node_token_map(args.node_tokens_file)
    admin_token = None
    if args.admin_token_file:
        try:
            admin_token = Path(args.admin_token_file).expanduser().read_text(
                encoding="utf-8"
            ).strip()
        except OSError as error:
            raise SystemExit(f"error: cannot read admin token file: {error}") from error
    try:
        manager = HostManager(
            coordinator_url=args.coordinator,
            data_dir=args.data_dir or str(_default_data_dir()),
            harness=args.harness,
            adapter_manifests=args.adapter_manifest,
            code_adapters=args.code_adapters,
            host_id=args.host_id,
            host_label=args.host_label,
            capability_ref=args.capability_ref,
            admin_token=admin_token,
            shared_node_token=shared_token,
            node_tokens=node_tokens,
            repo_root=args.repo_root,
            poll_seconds=args.poll_seconds,
            heartbeat_seconds=args.heartbeat_seconds,
            turn_timeout=args.turn_timeout,
            codex_approval_policy=args.codex_approval_policy,
            codex_sandbox=args.codex_sandbox,
            claude_permission_mode=args.claude_permission_mode,
            model=args.model,
        )
        server = create_server(manager, host=bind_host, port=args.port)
    except HostError as error:
        print(f"error: {error.code}: {error.message}", file=sys.stderr)
        return 1
    host, port = server.server_address[:2]
    print(f"Sinan Host {manager.host_id} ({manager.host_label})", flush=True)
    print(f"Coordinator: {manager.coordinator_url}", flush=True)
    print(f"Admin API: http://{host}:{port} (token file: {Path(manager.data_dir) / TOKEN_FILE})", flush=True)
    print(f"Data directory: {manager.data_dir}", flush=True)
    print(f"Node token mode: {manager.status()['nodeTokenMode']}", flush=True)
    stop = threading.Event()

    def _request_stop(signum: int, _frame: Any) -> None:
        stop.set()

    signal.signal(signal.SIGINT, _request_stop)
    signal.signal(signal.SIGTERM, _request_stop)
    server.timeout = 0.5
    try:
        while not stop.is_set():
            server.handle_request()
    finally:
        server.server_close()
        manager.close()
        print("Sinan Host stopped.", flush=True)
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    try:
        _print_json(_client(args).status())
    except HostError as error:
        print(f"error: {error.code}: {error.message}", file=sys.stderr)
        return 1
    return 0


def _cmd_project_list(args: argparse.Namespace) -> int:
    try:
        _print_json(_client(args).list_projects())
    except HostError as error:
        print(f"error: {error.code}: {error.message}", file=sys.stderr)
        return 1
    return 0


def _cmd_project_add(args: argparse.Namespace) -> int:
    profile = Path(args.profile).expanduser()
    if not profile.is_absolute():
        profile = (Path.cwd() / profile).resolve()
    path = Path(args.path).expanduser()
    if not path.is_absolute():
        path = (Path.cwd() / path).resolve()
    payload: dict[str, Any] = {
        "path": str(path),
        "profilePath": str(profile),
    }
    for flag, field in (
        ("project_id", "projectId"),
        ("display_name", "displayName"),
        ("kind", "kind"),
        ("node_id", "nodeId"),
    ):
        value = getattr(args, flag, None)
        if value:
            payload[field] = value
    try:
        _print_json(_client(args).add_project(payload))
    except HostError as error:
        print(f"error: {error.code}: {error.message}", file=sys.stderr)
        if error.details:
            print(json.dumps(error.details, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    return 0


def _cmd_project_remove(args: argparse.Namespace) -> int:
    try:
        _print_json(_client(args).remove_project(args.project_id))
    except HostError as error:
        print(f"error: {error.code}: {error.message}", file=sys.stderr)
        return 1
    return 0


def _cmd_project_test_setup(args: argparse.Namespace) -> int:
    if args.disable:
        if args.command:
            raise SystemExit(
                "error: --disable cannot be combined with --command"
            )
        payload: dict[str, Any] = {
            "enabled": False,
            "command": None,
            "timeoutSeconds": args.timeout,
            "confirmSetup": False,
        }
    else:
        if not args.confirm:
            raise SystemExit(
                "error: enabling a test setup requires --confirm after you "
                "review the command and its Host-user permissions"
            )
        if not isinstance(args.command, str) or not args.command.strip():
            raise SystemExit(
                "error: --command is required unless --disable is used"
            )
        if not 1 <= args.timeout <= 600:
            raise SystemExit("error: --timeout must be an integer in 1..600")
        payload = {
            "enabled": True,
            "command": args.command,
            "timeoutSeconds": args.timeout,
            "confirmSetup": True,
        }
    try:
        _print_json(
            _client(args).update_project_test_setup(args.project_id, payload)
        )
    except HostError as error:
        print(f"error: {error.code}: {error.message}", file=sys.stderr)
        if error.details:
            print(
                json.dumps(error.details, ensure_ascii=False, indent=2),
                file=sys.stderr,
            )
        return 1
    return 0


def _cmd_project_reset_profile(args: argparse.Namespace) -> int:
    if not args.confirm:
        raise SystemExit(
            "error: resetting a project profile requires --confirm; this "
            "removes reviewed code tests and test setup while keeping Output "
            "settings"
        )
    try:
        _print_json(
            _client(args).reset_project_profile(
                args.project_id, {"confirmReset": True}
            )
        )
    except HostError as error:
        print(f"error: {error.code}: {error.message}", file=sys.stderr)
        if error.details:
            print(
                json.dumps(error.details, ensure_ascii=False, indent=2),
                file=sys.stderr,
            )
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m node.host",
        description=(
            "Run one generic Sinan Host for many local projects, or manage "
            "projects through its loopback Admin API."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser("run", help="run the Host daemon")
    run.add_argument("--coordinator", default=os.environ.get("AC_COORDINATOR_URL", DEFAULT_COORDINATOR))
    run.add_argument("--data-dir", default=None, help=f"default: AC_HOST_DATA_DIR or ~/.sinan/host")
    run.add_argument("--host-id", default=None)
    run.add_argument("--host-label", default=None)
    run.add_argument("--code-adapters", metavar="PATH", help="Host-owned registry of trusted test adapters.")
    run.add_argument(
        "--harness", required=True,
        help="Select codex, claude, or an explicitly registered external harness.",
    )
    run.add_argument(
        "--adapter-manifest", action="append", metavar="PATH",
        help=(
            "Register a trusted local harness manifest for the workers "
            "(repeatable, overrides AC_HARNESS_MANIFESTS)."
        ),
    )
    run.add_argument("--capability-ref", default="K1")
    run.add_argument("--bind", default=DEFAULT_HOST_BIND)
    run.add_argument("--port", type=int, default=DEFAULT_HOST_PORT)
    run.add_argument("--allow-remote-admin", action="store_true")
    run.add_argument("--repo-root", default=None)
    run.add_argument("--poll-seconds", type=int, default=2)
    run.add_argument("--heartbeat-seconds", type=float, default=15.0)
    run.add_argument("--turn-timeout", type=float, default=300.0)
    run.add_argument("--codex-approval-policy", default="never")
    run.add_argument("--codex-sandbox", default="workspace-write", choices=["read-only", "workspace-write", "danger-full-access"])
    run.add_argument("--claude-permission-mode", default="acceptEdits")
    run.add_argument("--model", default=None)
    run.add_argument("--admin-token-file", default=None)
    run.add_argument("--node-token-file", default=None)
    run.add_argument("--node-tokens-file", default=None)
    run.set_defaults(handler=_cmd_run)

    status = subparsers.add_parser("status", help="show Host status")
    _add_common_client_flags(status)
    status.set_defaults(handler=_cmd_status)

    project = subparsers.add_parser("project", help="manage Host projects")
    project_sub = project.add_subparsers(dest="project_command", required=True)
    listing = project_sub.add_parser("list", help="list local projects")
    _add_common_client_flags(listing)
    listing.set_defaults(handler=_cmd_project_list)
    add = project_sub.add_parser("add", help="register a project directory")
    add.add_argument("path")
    add.add_argument("--profile", required=True, help="explicit project-profile JSON")
    add.add_argument("--project-id", default=None)
    add.add_argument("--display-name", default=None)
    add.add_argument("--kind", choices=["git", "folder"], default=None)
    add.add_argument("--node-id", default=None)
    _add_common_client_flags(add)
    add.set_defaults(handler=_cmd_project_add)
    remove = project_sub.add_parser("remove", help="stop and unregister a project")
    remove.add_argument("project_id")
    _add_common_client_flags(remove)
    remove.set_defaults(handler=_cmd_project_remove)
    setup = project_sub.add_parser(
        "test-setup",
        help="configure the reviewed dependency/build setup command",
    )
    setup.add_argument("project_id")
    setup.add_argument(
        "--command",
        default=None,
        help="trusted setup command; parsed locally by the Host without a shell",
    )
    setup.add_argument(
        "--timeout",
        type=int,
        default=300,
        help="setup timeout in seconds, 1..600 (default: 300)",
    )
    setup.add_argument(
        "--disable",
        action="store_true",
        help="remove the configured setup command",
    )
    setup.add_argument(
        "--confirm",
        action="store_true",
        help="confirm you reviewed the command and trust its Host-user permissions",
    )
    _add_common_client_flags(setup)
    setup.set_defaults(handler=_cmd_project_test_setup)
    reset = project_sub.add_parser(
        "reset-profile",
        help="remove reviewed tests or switch to the general workspace",
    )
    reset.add_argument("project_id")
    reset.add_argument(
        "--confirm",
        action="store_true",
        help="confirm removing reviewed tests and test setup; Output settings stay",
    )
    _add_common_client_flags(reset)
    reset.set_defaults(handler=_cmd_project_reset_profile)
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=getattr(logging, os.environ.get("AC_LOG_LEVEL", "INFO").upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
