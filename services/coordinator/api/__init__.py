"""Coordinator HTTP API facade.

The implementation is split by responsibility across submodules of this
package:

- :mod:`services.coordinator.api.helpers`: request validation, query and error helpers.
- :mod:`services.coordinator.api.node_auth`: node token config, node route detection
  and node identity mixin.
- :mod:`services.coordinator.api.dispatch`: ``handle`` route dispatcher and error mapping.
- :mod:`services.coordinator.api.node_protocol`: node/verifier protocol handlers and
  acceptance worker routes.
- :mod:`services.coordinator.api.tasks`: user task, approval, command, device/pairing
  and takeover handlers.
- :mod:`services.coordinator.api.projects`: project and development session handlers.
- :mod:`services.coordinator.api.platform`: health, scenario pack catalog and goal compiler.
- :mod:`services.coordinator.api.sop`: SOP catalog, task SOP/evidence-bundle and evidence
  artifact handlers.
- :mod:`services.coordinator.api.github`: signed GitHub issue webhook intake.
- :mod:`services.coordinator.api.http`: stdlib HTTP server, request handler and ``main``.

This package keeps the stable import surface (``CoordinatorApp``, ``create_server``,
``main``, ``EvidenceContentResponse`` and the previously module-level helpers) and
defines ``CoordinatorApp`` from the mixins so ``app.handle(...)`` behaviour is
unchanged. ``python -m services.coordinator.api`` is served by ``__main__``.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
from collections.abc import Mapping as MappingABC, Sequence as SequenceABC
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Mapping, Sequence
from urllib.parse import parse_qs, unquote, urlsplit

from ..acceptance import actions as verification_actions, attempts, review as acceptance_review
from ..acceptance.boundary import BoundaryError, loads as acceptance_json, read as read_acceptance_config
from ..service import (
    DEFAULT_NODE_ONLINE_WINDOW_SECONDS,
    DEFAULT_TAKEOVER_BUNDLE_MAX_BYTES,
    IssueTaskResult,
    ServiceError,
    TaskService,
    ValidationError,
    parse_approver_subjects,
)
from ..identity import (
    ActorResolver,
    DEFAULT_IDENTITY_HEADER,
    DEFAULT_PROJECT_CLAIMS_HEADER,
    DEFAULT_ROLES_HEADER,
    Principal,
    trusted_header_actor_resolver,
)
from ..github_intake import (
    GitHubIntakeConfig,
    GitHubIntakeConfigError,
    GitHubPayloadError,
    GitHubScenarioError,
    build_issue_goal,
    build_issue_origin,
    issue_url as github_issue_url,
    load_github_intake_config,
    parse_issue_action,
    parse_issue_webhook,
    resolve_issue_scenario,
    sanitize_delivery_id,
    verify_github_signature,
)
from ..evidence_content import CONTENT_REF_PATTERN, EvidenceContent
from ..store import SqliteStore
from ..client_version import (
    ClientVersionConfigError,
    ClientVersionGate,
    ClientVersionUnsupported,
    MIN_CLIENT_VERSIONS_ENV,
)

# Re-exported modules/names from the split implementation. External code and
# tests may import these from ``services.coordinator.api`` exactly as before;
# the symbols themselves are the same objects used by the mixins.
from .helpers import (
    EvidenceContentResponse,
    Headers,
    MAX_GOAL_COMPILE_REQUEST_BYTES,
    _acceptance_body,
    _as_int,
    _client_version_gate_exempt,
    _default_actor,
    _error,
    _error_body,
    _json_object,
    _optional_string,
    _path_parts,
    _query_value,
    _require_fields,
    _require_idempotency,
    _try_json_object,
)
from .node_auth import (
    NODE_ID_HEADER,
    NODE_TOKEN_HEADER,
    NODE_TOKENS_ENV,
    NODE_TOKENS_FILE_ENV,
    NodeAuthMixin,
    _has_node_id_header,
    _has_node_marker,
    _is_node_marked_route,
    _is_node_protocol_route,
    _load_node_token_map,
    _node_token_matches,
    _normalize_node_token_map,
    _parse_node_token_map_json,
    _parse_node_tokens,
    _read_node_token_map_file,
)
from .dispatch import DispatchMixin
from .node_protocol import NodeProtocolMixin
from .tasks import TasksMixin
from .projects import ProjectsMixin
from .platform import PlatformMixin
from .sop import SopMixin
from .github import GithubMixin
from .http import (
    CoordinatorHTTPServer,
    _RequestHandler,
    create_server,
    main,
)


class CoordinatorApp(
    DispatchMixin,
    NodeAuthMixin,
    NodeProtocolMixin,
    TasksMixin,
    ProjectsMixin,
    PlatformMixin,
    SopMixin,
    GithubMixin,
):
    """Coordinator HTTP application; handlers are supplied by the API mixins."""

    def __init__(
        self,
        service: TaskService,
        *,
        actor_resolver: ActorResolver | None = None,
        node_token: str | Sequence[str] | Mapping[str, Any] | None = None,
        node_tokens: Sequence[str] | Mapping[str, Any] | None = None,
        node_token_map: Mapping[str, Any] | str | None = None,
        node_tokens_file: str | None = None,
        verifier_token_map: Mapping[str, Any] | None = None,
        github_config: GitHubIntakeConfig | None = None,
        github_intake_config: GitHubIntakeConfig | None = None,
        github_intake: GitHubIntakeConfig | None = None,
        client_version_gate: ClientVersionGate | None = None,
    ) -> None:
        self.service = service
        self.actor_resolver = actor_resolver or _default_actor
        if client_version_gate is None:
            # Direct construction honors the same env contract as main();
            # main() also parses it before opening the DB so a malformed env
            # fails before any migration.
            client_version_gate = ClientVersionGate.from_env(os.environ)
        elif not isinstance(client_version_gate, ClientVersionGate):
            raise ValueError(
                "client_version_gate must be a ClientVersionGate"
            )
        self.client_version_gate = client_version_gate
        # Convenience aliases: a mapping passed through node_token/node_tokens
        # configures per-node tokens (legacy shared lists remain strings/sequences).
        if isinstance(node_token, MappingABC):
            if node_token_map is None:
                node_token_map = node_token
            node_token = None
        if isinstance(node_tokens, MappingABC):
            if node_token_map is None:
                node_token_map = node_tokens
            node_tokens = None
        explicit_config = any(
            value is not None
            for value in (
                node_token,
                node_tokens,
                node_token_map,
                node_tokens_file,
            )
        )
        # Explicit constructor config wins; when all arguments are omitted,
        # fall back to AC_NODE_TOKEN (shared) and AC_NODE_TOKENS /
        # AC_NODE_TOKENS_FILE (per-node) so a directly constructed app honors
        # the documented env contract.
        if not explicit_config:
            shared_tokens = _parse_node_tokens(
                os.environ.get("AC_NODE_TOKEN")
            )
            per_node_tokens = _load_node_token_map(
                os.environ.get(NODE_TOKENS_ENV),
                os.environ.get(NODE_TOKENS_FILE_ENV),
            )
        else:
            shared_tokens = (
                _parse_node_tokens(node_token, node_tokens)
                if node_token is not None or node_tokens is not None
                else ()
            )
            per_node_tokens = _load_node_token_map(
                node_token_map,
                node_tokens_file,
            )
        # node_tokens keeps the legacy shared-token tuple; node_token_map is
        # the optional per-node map. A non-empty per-node map activates
        # per-node identity mode (shared tokens are then rejected on node
        # routes).
        self.node_tokens = shared_tokens
        self.node_token_map = per_node_tokens
        self.verifier_tokens = _normalize_node_token_map(
            verifier_token_map, source="verifier token mapping",
        ) if verifier_token_map else {}
        for tokens in self.verifier_tokens.values():
            if any(self._match_per_node_token(t) or _node_token_matches(t, shared_tokens) for t in tokens):
                raise ValueError("verification identity must be separate from node identity")
        if github_config is None:
            github_config = github_intake_config or github_intake
        if github_config is None:
            github_config = load_github_intake_config(
                os.environ,
                registry=service.scenario_pack_registry,
            )
        elif not isinstance(github_config, GitHubIntakeConfig):
            raise ValueError(
                "github_config must be a GitHubIntakeConfig"
            )
        self.github_config = github_config

    def _principal(self, headers: dict[str, str]) -> Principal:
        resolved = self.actor_resolver(headers)
        if isinstance(resolved, Principal):
            return resolved
        return Principal(subject=resolved, authorized_projects=None)
