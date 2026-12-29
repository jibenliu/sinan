"""Web client server configuration and factory.

``WebClientServer`` validates identity, local-helper, material-store,
delivery-profile and Host-bridge configuration at startup and wires the
request handler; ``create_web_server`` is the programmatic factory used by
tests and tooling.
"""

from __future__ import annotations

import logging
import os
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..host_bridge import HostBridge
from .handler import WebClientHandler
from .identity import DEFAULT_IDENTITY_MODE, resolve_identity_config
from .local_routes import load_delivery_profiles_document
from .routes import (
    DELIVERY_PROFILES_RELATIVE_PATH,
    GOAL_DRAFT_DEFAULT_TIMEOUT,
    STATIC_DIRECTORY,
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8081
DEFAULT_COORDINATOR_URL = "http://127.0.0.1:8080"


def _material_store_factory() -> Any:
    """Resolve the optional material store class through the facade module.

    ``clients.web.server._MaterialStore`` is the historical test/tool patch
    point; resolving it at server construction keeps that patch effective
    while the server class lives in this module.
    """

    from .. import server as facade

    return getattr(facade, "_MaterialStore", None)


class WebClientServer(ThreadingHTTPServer):
    # A parallel console load (HTML/CSS + module graph + API calls + multiple
    # tabs) can burst above the stdlib default listen backlog of 5; queue those
    # connections instead of resetting them (mirrors CoordinatorHTTPServer).
    # Handler threads stay daemons so shutdown does not wait on idle
    # keep-alive/long-poll handlers.
    request_queue_size = 128
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        coordinator_url: str,
        *,
        identity_mode: str | None = DEFAULT_IDENTITY_MODE,
        identity_header: str | None = None,
        project_claims_header: str | None = None,
        roles_header: str | None = None,
        group_role_prefix: str | None = None,
        goal_draft_enabled: bool | None = None,
        goal_draft_timeout: int = GOAL_DRAFT_DEFAULT_TIMEOUT,
        goal_draft_commands: Mapping[str, Sequence[str]] | None = None,
        materials_enabled: bool | None = None,
        materials_repo_root: str | Path | None = None,
        materials_allow_private: bool = False,
        materials_store_dir: str | Path | None = None,
        delivery_profiles_path: str | Path | None = None,
        host_bridge_url: str | None = None,
        host_bridge_token: str | None = None,
        host_bridge_token_file: str | Path | None = None,
        host_bridge_allow_trusted: bool = False,
        host_bridge_allow_remote: bool = False,
        host_bridge_allow_remote_client: bool = False,
    ) -> None:
        config = resolve_identity_config(
            identity_mode,
            identity_header,
            env={},
            project_claims_header=project_claims_header,
            roles_header=roles_header,
            group_role_prefix=group_role_prefix,
        )
        super().__init__(address, WebClientHandler)
        self.coordinator_url = coordinator_url.rstrip("/")
        self.identity_mode = config.mode
        self.identity_header = config.identity_header
        self.project_claims_header = config.project_claims_header
        self.identity_roles_header = config.roles_header
        self.group_role_prefix = config.group_role_prefix
        env_flag = os.environ.get("AC_WEB_GOAL_DRAFT", "").strip().lower()
        if goal_draft_enabled is None:
            if env_flag in ("1", "true", "yes", "on"):
                goal_draft_enabled = True
            elif env_flag in ("0", "false", "no", "off"):
                goal_draft_enabled = False
            else:
                goal_draft_enabled = config.mode == "dev"
        self.goal_draft_enabled = bool(goal_draft_enabled)
        self.goal_draft_timeout = max(5, min(int(goal_draft_timeout), 600))
        self.goal_draft_commands = dict(goal_draft_commands or {})
        materials_flag = os.environ.get("AC_WEB_MATERIALS", "").strip().lower()
        if materials_enabled is None:
            if materials_flag in ("1", "true", "yes", "on"):
                materials_enabled = True
            elif materials_flag in ("0", "false", "no", "off"):
                materials_enabled = False
            else:
                materials_enabled = config.mode == "dev"
        self.materials_enabled = bool(materials_enabled)
        if materials_repo_root is None:
            materials_repo_root = os.environ.get("AC_WEB_MATERIALS_REPO_ROOT", "").strip()
        self.materials_repo_root = (
            Path(materials_repo_root).expanduser().resolve()
            if materials_repo_root and str(materials_repo_root).strip()
            else None
        )
        self.materials_allow_private = bool(materials_allow_private)
        store_setting = materials_store_dir
        if store_setting is None:
            env_store = os.environ.get("AC_WEB_MATERIAL_STORE", "").strip()
            if env_store:
                store_setting = env_store
        self.materials_store_dir: Path | None = (
            Path(store_setting).expanduser().resolve()
            if store_setting is not None and str(store_setting).strip()
            else None
        )
        self.materials_store = None
        self.materials_store_error: str | None = None
        if self.materials_store_dir is not None:
            store_class = _material_store_factory()
            if store_class is None:
                self.materials_store_error = "node.materials is not available"
            else:
                try:
                    self.materials_store = store_class(self.materials_store_dir)
                except Exception as error:
                    self.materials_store_error = str(error)
        if delivery_profiles_path is None:
            delivery_profiles_file = (
                STATIC_DIRECTORY.parents[1] / DELIVERY_PROFILES_RELATIVE_PATH
            )
        else:
            delivery_profiles_file = Path(delivery_profiles_path)
        self.delivery_profiles_document: dict[str, Any] | None = None
        self.delivery_profiles_error: str | None = None
        try:
            self.delivery_profiles_document = load_delivery_profiles_document(
                delivery_profiles_file
            )
        except ValueError as error:
            # Never expose a local path to the browser; log it locally only.
            self.delivery_profiles_error = str(error)
            logging.warning("delivery profiles unavailable: %s", error)
        self.host_bridge: HostBridge | None = None
        self.host_bridge_disabled_reason: str | None = "not_configured"
        self.host_bridge_allow_remote_client = bool(host_bridge_allow_remote_client)
        if host_bridge_url:
            if config.mode == "trusted-header" and not host_bridge_allow_trusted:
                # Directory browsing is a local-machine capability. Trusted
                # deployments must opt in explicitly and still authenticate
                # every request through the trusted identity header.
                self.host_bridge_disabled_reason = "trusted_identity_mode"
            else:
                # Invalid URL/transport configuration fails at startup.
                self.host_bridge = HostBridge(
                    host_bridge_url,
                    token=host_bridge_token,
                    token_file=host_bridge_token_file,
                    allow_remote=host_bridge_allow_remote,
                )
                self.host_bridge_disabled_reason = None


def create_web_server(
    coordinator_url: str,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    identity_mode: str | None = DEFAULT_IDENTITY_MODE,
    identity_header: str | None = None,
    project_claims_header: str | None = None,
    roles_header: str | None = None,
    group_role_prefix: str | None = None,
    materials_repo_root: str | Path | None = None,
    host_bridge_url: str | None = None,
    host_bridge_token: str | None = None,
    host_bridge_token_file: str | Path | None = None,
    host_bridge_allow_trusted: bool = False,
    host_bridge_allow_remote: bool = False,
    host_bridge_allow_remote_client: bool = False,
) -> WebClientServer:
    """Create a web client server.

    ``identity_mode``/``identity_header``/``project_claims_header``/
    ``roles_header``/``group_role_prefix`` are validated with the same rules as
    the CLI. Dev mode is
    the default for local development compatibility; production deployments
    must pass ``identity_mode="trusted-header"``.
    """

    config = resolve_identity_config(
        identity_mode,
        identity_header,
        env={},
        project_claims_header=project_claims_header,
        roles_header=roles_header,
        group_role_prefix=group_role_prefix,
    )
    return WebClientServer(
        (host, port),
        coordinator_url,
        identity_mode=config.mode,
        identity_header=config.identity_header,
        project_claims_header=config.project_claims_header,
        # Preserve an explicitly disabled roles header across the second
        # resolution inside WebClientServer ("-" resolves to disabled).
        roles_header=(
            config.roles_header
            if config.roles_header is not None
            else ("-" if config.mode == "trusted-header" else None)
        ),
        group_role_prefix=config.group_role_prefix,
        materials_repo_root=materials_repo_root,
        host_bridge_url=host_bridge_url,
        host_bridge_token=host_bridge_token,
        host_bridge_token_file=host_bridge_token_file,
        host_bridge_allow_trusted=host_bridge_allow_trusted,
        host_bridge_allow_remote=host_bridge_allow_remote,
        host_bridge_allow_remote_client=host_bridge_allow_remote_client,
    )
