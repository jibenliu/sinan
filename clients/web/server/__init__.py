"""Static and API proxy server for the Sinan browser client (formerly AgentConsistency; technical identifiers/headers keep the legacy name).

Identity modes
--------------
``dev``
    Local development only. The browser chooses its subject with ``X-Actor``
    and the proxy forwards that header to the coordinator.
``trusted-header``
    Deployment mode for running behind an authenticating reverse proxy. The
    reverse proxy must strip any client-supplied copy of the configured
    identity header, authenticate the user, and inject the verified subject
    into that header. This proxy forwards exactly one value of the configured
    header to the coordinator, never forwards browser-supplied ``X-Actor`` or
    ``X-Node-Id``, and only exposes the API routes used by the browser client.
    It can also forward an optional, normalized comma-separated project-claims
    header (default ``X-Authenticated-Projects``) injected by the same trusted
    proxy; the browser can never supply those claims. It can also forward an
    optional trusted roles header (default ``X-Authenticated-Roles``) used by
    the coordinator for maker-checker approver authorization; dev mode never
    forwards or trusts roles. The web server must not be reachable except
    through that trusted proxy.

Module layout
-------------
The implementation lives in the :mod:`clients.web.server` package; this module
remains the public facade and ``python -m clients.web.server`` is handled by
:mod:`clients.web.server.__main__`:

* :mod:`clients.web.server.identity` - identity modes, trusted headers, project
  claims, roles and OIDC group-role mapping validation/resolution.
* :mod:`clients.web.server.routes` - explicit static asset routes and the
  browser API allowlist (including Stage 2 route patterns).
* :mod:`clients.web.server.proxy` - trusted-identity extraction and coordinator
  API proxying.
* :mod:`clients.web.server.local_routes` - local endpoints (health, identity,
  static assets, materials, delivery profiles, goal drafts).
* :mod:`clients.web.server.host_bridge_routes` - local Host bridge handler and
  CSRF checks.
* :mod:`clients.web.server.handler` - HTTP dispatch and response framing.
* :mod:`clients.web.server.http_server` - server configuration and factory.
* :mod:`clients.web.server.cli` - CLI flags/env resolution and ``main``.

Re-exports here keep the historical ``clients.web.server`` API and patch
points (including ``_MaterialStore``) working unchanged.
"""

from __future__ import annotations

try:  # optional immutable material snapshot store (node.materials)
    from node.materials import MaterialStore as _MaterialStore
except Exception:  # pragma: no cover - web-only image without node/
    _MaterialStore = None

from .cli import (
    build_parser,
    main,
    resolve_bind_config,
    resolve_coordinator_url,
)
from .handler import WebClientHandler
from .host_bridge_routes import HostBridgeMixin
from .http_server import (
    DEFAULT_COORDINATOR_URL,
    DEFAULT_HOST,
    DEFAULT_PORT,
    WebClientServer,
    create_web_server,
)
from .identity import (
    DEFAULT_GROUP_ROLE_PREFIX,
    DEFAULT_IDENTITY_HEADER,
    DEFAULT_IDENTITY_MODE,
    DEFAULT_IDENTITY_ROLES_HEADER,
    DEFAULT_PROJECT_CLAIMS_HEADER,
    DISABLED_HEADER_VALUE,
    GROUP_ROLES_MAX,
    GROUP_ROLE_PREFIX_PATTERN,
    HEADER_NAME_PATTERN,
    ROLES_MAX_TOKENS,
    ROLE_TOKEN_PATTERN,
    RESERVED_GENERIC_HEADERS,
    RESERVED_IDENTITY_HEADERS,
    RESERVED_PROJECT_CLAIMS_HEADERS,
    RESERVED_ROLES_HEADERS,
    IdentityConfig,
    _resolve_group_role_prefix,
    _resolve_optional_roles_header,
    _validate_header_name,
    normalize_identity_mode,
    parse_roles_for_display,
    resolve_identity_config,
    validate_group_role_prefix,
    validate_identity_header,
    validate_project_claims_header,
    validate_roles_header,
)
from .local_routes import (
    LocalRoutesMixin,
    load_delivery_profiles_document,
)
from .proxy import ProxyMixin, _DIRECT_OPENER
from .routes import (
    ACCEPTANCE_MAX_BODY_BYTES,
    ACCEPTANCE_PATHS,
    ACCEPTANCE_PREVIEW_PATH,
    DELIVERY_PROFILES_PATH,
    DELIVERY_PROFILES_RELATIVE_PATH,
    FORWARDED_REQUEST_HEADERS,
    GOAL_DRAFT_DEFAULT_TIMEOUT,
    GOAL_DRAFT_MAX_BODY_BYTES,
    GOAL_DRAFT_PATH,
    HOST_BRIDGE_PREFIX,
    MATERIALS_MAX_BODY_BYTES,
    MATERIALS_PATH,
    SCRIPT_ROUTES,
    STATIC_DIRECTORY,
    STATIC_ROUTES,
    _DEV_SESSION_ID_RE,
    _EVIDENCE_CONTENT_REF_RE,
    _PROJECT_ROUTE_ID_RE,
    _SOP_ID_RE,
    _SOP_VERSION_RE,
    _STAGE2_STATIC_ROUTES,
    _TASK_ID_RE,
    _api_path_allowed,
    _is_stage2_route,
    _stage2_query_allowed,
)
