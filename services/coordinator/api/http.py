"""stdlib HTTP server, request handler and CLI entrypoint for the coordinator API."""

from __future__ import annotations

import json
import logging
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from ..acceptance.boundary import read as read_acceptance_config
from .helpers import EvidenceContentResponse, _error_body, _path_parts
from .node_auth import (
    NODE_TOKENS_ENV,
    NODE_TOKENS_FILE_ENV,
    _load_node_token_map,
    _parse_node_tokens,
    _read_node_token_map_file,
)
from ..client_version import (
    ClientVersionConfigError,
    ClientVersionGate,
    MIN_CLIENT_VERSIONS_ENV,
)
from ..github_intake import GitHubIntakeConfigError, load_github_intake_config
from ..identity import (
    DEFAULT_IDENTITY_HEADER,
    DEFAULT_PROJECT_CLAIMS_HEADER,
    DEFAULT_ROLES_HEADER,
    trusted_header_actor_resolver,
)
from ..service import (
    DEFAULT_NODE_ONLINE_WINDOW_SECONDS,
    DEFAULT_TAKEOVER_BUNDLE_MAX_BYTES,
    TaskService,
    parse_approver_subjects,
)
from ..store import SqliteStore

if TYPE_CHECKING:
    from . import CoordinatorApp


class CoordinatorHTTPServer(ThreadingHTTPServer):
    # Parallel browser/UI requests (list + detail cache + overview) can burst
    # above the stdlib default listen backlog of 5; queue them instead of
    # resetting connections. Handler threads are daemons so shutdown does not
    # wait on idle keep-alive/long-poll handlers.
    request_queue_size = 128
    daemon_threads = True

    def __init__(self, address: tuple[str, int], app: CoordinatorApp):
        super().__init__(address, _RequestHandler)
        self.app = app


class _RequestHandler(BaseHTTPRequestHandler):
    server_version = "AgentConsistencyCoordinator/0.1"

    def do_GET(self) -> None:
        self._dispatch()

    def do_POST(self) -> None:
        self._dispatch()

    def do_PUT(self) -> None:
        self._dispatch()

    def do_PATCH(self) -> None:
        self._dispatch()

    def do_DELETE(self) -> None:
        self._dispatch()

    def do_OPTIONS(self) -> None:
        self._dispatch()

    def do_HEAD(self) -> None:
        self._dispatch()

    def _dispatch(self) -> None:
        length_header = self.headers.get("Content-Length")
        length = int(length_header) if length_header else 0
        parts = _path_parts(self.path)
        limit = 512 if parts[-1:] == ["bundles"] else 128 if parts[-1:] in (["preview"], ["tasks"], ["attempts"]) else 64
        if length > limit * 1024 and "acceptance" in parts:
            self.close_connection = True
            result: Any = (
                413,
                {
                    **_error_body(
                        "PAYLOAD_TOO_LARGE", f"请求超过 {limit} KiB"
                    ),
                    "traceId": uuid4().hex,
                },
            )
        else:
            body = self.rfile.read(length) if length > 0 else b""
            result = self.server.app.handle(
                self.command,
                self.path,
                {key: value for key, value in self.headers.items()},
                body,
            )
        if isinstance(result, EvidenceContentResponse):
            self.send_response(result.status)
            self.send_header("Content-Type", result.media_type)
            for name, value in result.headers:
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(result.body)
            return
        status, payload = result
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if status == 426:
            # Real HTTP path only: mark the 426 as a client-version upgrade
            # requirement. This is a v0 compatibility gate, not a protocol
            # switch; app.handle() callers only see the stable JSON code.
            self.send_header("Upgrade", "client-version")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        logging.info("%s - %s", self.address_string(), format % args)


def create_server(
    app: CoordinatorApp,
    host: str = "127.0.0.1",
    port: int = 8080,
) -> CoordinatorHTTPServer:
    return CoordinatorHTTPServer((host, port), app)


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("AC_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    try:
        client_version_gate = ClientVersionGate.from_env(os.environ)
    except ClientVersionConfigError as error:
        # Validate before opening SQLite: a bad gate config must not run
        # migrations or create a database.
        raise SystemExit(
            f"invalid {MIN_CLIENT_VERSIONS_ENV} configuration: {error}"
        ) from error
    db_path = os.environ.get("AC_COORDINATOR_DB", "coordinator.sqlite3")
    identity_mode = os.environ.get(
        "AC_IDENTITY_MODE",
        "trusted-header",
    ).strip().lower()
    enforce_scope_env = os.environ.get("AC_ENFORCE_DEVICE_SCOPE")
    enforce_pairing_env = os.environ.get("AC_ENFORCE_PAIRING_IDENTITY")
    shared_node_tokens = _parse_node_tokens(os.environ.get("AC_NODE_TOKEN"))
    node_token_map = _load_node_token_map(
        os.environ.get(NODE_TOKENS_ENV),
        os.environ.get(NODE_TOKENS_FILE_ENV),
    )
    if identity_mode == "dev":
        actor_resolver = None
        enforce_scope = enforce_scope_env == "1"
        enforce_pairing = enforce_pairing_env == "1"
    elif identity_mode in {"trusted-header", "trusted_header"}:
        header_name = os.environ.get(
            "AC_IDENTITY_HEADER",
            DEFAULT_IDENTITY_HEADER,
        )
        projects_header_name = os.environ.get(
            "AC_IDENTITY_PROJECTS_HEADER",
            DEFAULT_PROJECT_CLAIMS_HEADER,
        ).strip()
        roles_header_name = os.environ.get(
            "AC_IDENTITY_ROLES_HEADER",
            DEFAULT_ROLES_HEADER,
        ).strip()
        actor_resolver = trusted_header_actor_resolver(
            header_name,
            projects_header_name=projects_header_name or None,
            roles_header_name=roles_header_name or None,
        )
        enforce_scope = (
            enforce_scope_env == "1"
            if enforce_scope_env is not None
            else True
        )
        enforce_pairing = (
            enforce_pairing_env == "1"
            if enforce_pairing_env is not None
            else True
        )
    else:
        raise SystemExit(f"unsupported AC_IDENTITY_MODE: {identity_mode}")
    try:
        node_online_window_seconds = int(
            os.environ.get(
                "AC_NODE_ONLINE_WINDOW_SECONDS",
                str(DEFAULT_NODE_ONLINE_WINDOW_SECONDS),
            )
        )
        takeover_bundle_max_bytes = int(
            os.environ.get(
                "AC_TAKEOVER_BUNDLE_MAX_BYTES",
                str(DEFAULT_TAKEOVER_BUNDLE_MAX_BYTES),
            )
        )
    except ValueError as error:
        raise SystemExit(
            "AC_NODE_ONLINE_WINDOW_SECONDS and AC_TAKEOVER_BUNDLE_MAX_BYTES "
            "must be positive integers"
        ) from error
    store = SqliteStore(db_path)
    try:
        approver_subjects = parse_approver_subjects(
            os.environ.get("AC_APPROVER_SUBJECTS")
        )
    except ValueError as error:
        raise SystemExit(
            f"invalid AC_APPROVER_SUBJECTS configuration: {error}"
        ) from error
    config_path = os.environ.get("AC_ACCEPTANCE_PROJECTS_FILE")
    service = TaskService(
        store,
        acceptance_projects=read_acceptance_config(Path(config_path)) if config_path else None,
        enforce_device_scope=enforce_scope,
        enforce_pairing_identity=enforce_pairing,
        node_online_window_seconds=node_online_window_seconds,
        takeover_bundle_max_bytes=takeover_bundle_max_bytes,
        approver_subjects=approver_subjects,
    )
    try:
        github_config = load_github_intake_config(
            os.environ,
            registry=service.scenario_pack_registry,
        )
    except GitHubIntakeConfigError as error:
        store.close()
        raise SystemExit(
            f"invalid GitHub issue intake configuration: {error}"
        ) from error
    verifier_file = os.environ.get("AC_VERIFIER_TOKENS_FILE")
    # Imported lazily: the api facade imports this module at load time. The
    # facade is the stable patch point for deploy/coordinator/entrypoint.py,
    # which replaces api.create_server before calling api.main().
    import services.coordinator.api as api_facade

    app = api_facade.CoordinatorApp(
        service,
        verifier_token_map=_read_node_token_map_file(verifier_file) if verifier_file else None,
        actor_resolver=actor_resolver,
        node_tokens=shared_node_tokens,
        node_token_map=node_token_map,
        github_config=github_config,
        client_version_gate=client_version_gate,
    )
    if client_version_gate.enabled:
        logging.info(
            "client minimum-version gate enabled (%d kind(s))",
            len(client_version_gate.minimums),
        )
    else:
        logging.info("client minimum-version gate disabled")
    if github_config.enabled:
        logging.info(
            "GitHub issue intake enabled (%d configured repo(s))",
            len(github_config.repos),
        )
    else:
        logging.info("GitHub issue intake disabled")
    registry_status = service.scenario_pack_status()
    logging.info(
        "scenario packs loaded: %d total (%d built-in, %d custom)",
        registry_status["count"],
        registry_status["builtinCount"],
        registry_status["customCount"],
    )
    for scenario_warning in registry_status["warnings"]:
        logging.warning("scenario pack warning: %s", scenario_warning)
    server = api_facade.create_server(app)
    logging.info("coordinator listening on http://%s:%s", *server.server_address[:2])
    if node_token_map:
        logging.info(
            "node per-node token authentication enabled (%d node(s))",
            len(node_token_map),
        )
        if shared_node_tokens:
            logging.info(
                "AC_NODE_TOKEN shared tokens are not accepted for node routes "
                "while per-node tokens are configured"
            )
    elif shared_node_tokens:
        logging.info(
            "node protocol token authentication enabled (%d token(s))",
            len(shared_node_tokens),
        )
    try:
        server.serve_forever()
    finally:
        server.server_close()
        store.close()
