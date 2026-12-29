"""Explicit static routes and browser API allowlist for the Sinan web proxy.

Serving is always by route name, never by joining an untrusted URL path.  The
static route table maps exact URL paths to (relative filename, content type,
cache control); the API allowlist is checked route by route in trusted-header
mode and for the local acceptance endpoints.  Keeping both tables here makes
them easy to audit and cross-check against the Caddy edge configuration.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

# This module lives in ``clients/web/server/``; static assets are served from
# the web client root one level up (``clients/web``).
STATIC_DIRECTORY = Path(__file__).resolve().parents[1]

# Stage 25 local agent-draft endpoint (POST /api/v1/goal-drafts).  It is a
# convenience for local/dev or explicitly enabled deployments only; the
# default is on for dev and off for trusted-header unless AC_WEB_GOAL_DRAFT=1.
GOAL_DRAFT_PATH = "/api/v1/goal-drafts"
GOAL_DRAFT_MAX_BODY_BYTES = 64 * 1024
GOAL_DRAFT_DEFAULT_TIMEOUT = 120
MATERIALS_PATH = "/api/v1/materials/resolve"
MATERIALS_MAX_BODY_BYTES = 64 * 1024
REQUIREMENT_CHECKS_PATH = "/api/v1/requirement-checks"
DELIVERY_PROFILES_PATH = "/api/v1/delivery-profiles"
DELIVERY_PROFILES_RELATIVE_PATH = Path("contracts") / "delivery_profiles" / "v1.json"

ACCEPTANCE_PREVIEW_PATH = "/api/v1/acceptance/preview"
ACCEPTANCE_PATHS = {ACCEPTANCE_PREVIEW_PATH, "/api/v1/acceptance/tasks"}
ACCEPTANCE_MAX_BODY_BYTES = 128 * 1024

# Only these request headers are forwarded from the browser to the
# coordinator. Identity and project claims are added separately according to
# the identity mode.
# Stage 13A: forward the optional client-version gate headers supplied by the
# browser app.js (X-Client-Kind/X-Client-Version); the coordinator gate is
# opt-in and enabled only via AC_MIN_CLIENT_VERSIONS. They are compatibility
# metadata, not identity (the proxy still injects trusted identity itself).
FORWARDED_REQUEST_HEADERS = (
    "Content-Type",
    "Idempotency-Key",
    "Accept",
    "If-None-Match",
    "X-Client-Kind",
    "X-Client-Version",
)

# Explicit static allowlist: serving is by route name, never by joining an
# untrusted URL path. Values are (relative filename, content type, cache).
# Explicit browser modules only. Do not expose arbitrary paths from disk.
SCRIPT_ROUTES = (
    "/engine/api.js",
    "/engine/common.js",
    "/engine/controls/actions.js",
    "/engine/controls/model.js",
    "/engine/controls/specs.js",
    "/engine/controls/view.js",
    "/engine/controls.js",
    "/engine/goal.js",
    "/engine/refresh.js",
    "/engine/revision.js",
    "/engine/selection.js",
    "/engine/steer.js",
    "/engine/submit.js",
    "/engine/takeover.js",
    "/legacy/approval.js",
    "/legacy/audit.js",
    "/legacy/compiler.js",
    "/legacy/handoff.js",
    "/legacy/issues.js",
    "/legacy/links.js",
    "/legacy/notices.js",
    "/legacy/overview.js",
    "/legacy/preview.js",
    "/legacy/scenarios.js",
    "/legacy/takeover.js",
    "/legacy/task-details.js",
    "/legacy/tasks.js",
    "/console/app/boot.js",
    "/console/app/controllers.js",
    "/console/app/events.js",
    "/console/app/history.js",
    "/console/app/project-switch.js",
    "/console/app/state.js",
    "/console/core/goal/constants.js",
    "/console/core/goal/compiler.js",
    "/console/core/goal/draft.js",
    "/console/core/goal/normalize.js",
    "/console/core/goal/request.js",
    "/console/core/goal/scenarios.js",
    "/console/core/goal/validation.js",
    "/console/core/stage3b/constants.js",
    "/console/core/stage3b/controls.js",
    "/console/core/stage3b/goal.js",
    "/console/core/stage3b/takeover.js",
    "/console/core/stage3b/utils.js",
    "/console/core/workbench/decisions.js",
    "/console/core/workbench/feeds.js",
    "/console/core/workbench/handoff.js",
    "/console/core/workbench/insight.js",
    "/console/core/workbench/model.js",
    "/console/core/workbench/preview.js",
    "/console/core/i18n/en-confirmations.js",
    "/console/core/i18n/en-overview.js",
    "/console/core/i18n/en-palette.js",
    "/console/core/i18n/en-review.js",
    "/console/core/i18n/en-shell.js",
    "/console/core/i18n/en-sop-evidence.js",
    "/console/core/i18n/en-summaries.js",
    "/console/core/i18n/en-wizard-advanced.js",
    "/console/core/i18n/en-wizard-simple.js",
    "/console/core/i18n/en-wizard.js",
    "/console/core/i18n/en-workbench-approvals.js",
    "/console/core/i18n/en-workbench-context.js",
    "/console/core/i18n/en-workbench-controls.js",
    "/console/core/i18n/zh-confirmations.js",
    "/console/core/i18n/zh-overview.js",
    "/console/core/i18n/zh-palette.js",
    "/console/core/i18n/zh-review.js",
    "/console/core/i18n/zh-shell.js",
    "/console/core/i18n/zh-sop-evidence.js",
    "/console/core/i18n/zh-summaries.js",
    "/console/core/i18n/zh-wizard-advanced.js",
    "/console/core/i18n/zh-wizard-simple.js",
    "/console/core/i18n/zh-wizard.js",
    "/console/core/i18n/zh-workbench-approvals.js",
    "/console/core/i18n/zh-workbench-context.js",
    "/console/core/i18n/zh-workbench-controls.js",
    "/console/shell/chrome.js",
    "/console/shell/countdowns.js",
    "/console/shell/dom.js",
    "/console/shell/events.js",
    "/console/shell/language.js",
    "/console/shell/navigation.js",
    "/console/shell/overlays.js",
    "/console/shell/palette.js",
    "/console/shell/preferences.js",
    "/console/shell/projections.js",
    "/console/shell/projects/helpers.js",
    "/console/shell/projects/modal-view.js",
    "/console/shell/projects/modal.js",
    "/console/shell/projects.js",
    "/console/shell/refresh.js",
    "/console/shell/session.js",
    "/console/shell/shortcuts.js",
    "/console/shell/tabs.js",
    "/console/shell/tasks.js",
    "/console/shell/titles.js",
    "/console/shell/url.js",
    "/console/shell/views.js",
    "/console/shell/wizard.js",
    "/console/shell/workbench-state.js",
    "/console/shell/workbench.js",
    "/console/shell/workspace.js",
    "/console/actions/acceptance.js",
    "/console/actions/approval.js",
    "/console/actions/auto.js",
    "/console/actions/control.js",
    "/console/actions/dispatch.js",
    "/console/actions/drafts.js",
    "/console/actions/goal-draft.js",
    "/console/actions/goal.js",
    "/console/actions/hold.js",
    "/console/actions/refresh.js",
    "/console/actions/steer.js",
    "/console/actions/takeover-nodes.js",
    "/console/actions/takeover.js",
    "/console/panels/acceptance.js",
    "/console/panels/activity.js",
    "/console/panels/approval-detail.js",
    "/console/panels/approvals.js",
    "/console/panels/common.js",
    "/console/panels/control.js",
    "/console/panels/delivery.js",
    "/console/panels/evidence.js",
    "/console/panels/focus.js",
    "/console/panels/goal.js",
    "/console/panels/handoff.js",
    "/console/panels/hold.js",
    "/console/panels/overview.js",
    "/console/panels/projection.js",
    "/console/panels/sop.js",
    "/console/panels/steer.js",
    "/console/panels/takeover.js",
    "/console/review/actions.js",
    "/console/review/comments.js",
    "/console/review/context.js",
    "/console/review/diff.js",
    "/console/review/note-actions.js",
    "/console/review/notes.js",
    "/console/wizard/acceptance.js",
    "/console/wizard/acceptance-view.js",
    "/console/wizard/advanced.js",
    "/console/wizard/agent-draft.js",
    "/console/wizard/compile.js",
    "/console/wizard/contract.js",
    "/console/wizard/draft.js",
    "/console/wizard/editor.js",
    "/console/wizard/events.js",
    "/console/wizard/execution.js",
    "/console/wizard/fields.js",
    "/console/wizard/navigation.js",
    "/console/wizard/nodes.js",
    "/console/wizard/preflight.js",
    "/console/wizard/request.js",
    "/console/wizard/review.js",
    "/console/wizard/simple/acceptance.js",
    "/console/wizard/simple/delivery.js",
    "/console/wizard/simple/materials.js",
    "/console/wizard/simple/sessions.js",
    "/console/wizard/simple/view.js",
    "/console/wizard/simple.js",
    "/console/wizard/submit.js",
    "/console/wizard/text.js",
)

STATIC_ROUTES: dict[str, tuple[str, str, str]] = {
    **{
        path: (path[1:], "application/javascript; charset=utf-8", "no-cache")
        for path in SCRIPT_ROUTES
    },
    "/": ("index.html", "text/html; charset=utf-8", "no-cache"),
    "/index.html": ("index.html", "text/html; charset=utf-8", "no-cache"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8", "no-cache"),
    "/console/console.css": (
        "console/console.css",
        "text/css; charset=utf-8",
        "no-cache",
    ),
    "/console/css/base.css": (
        "console/css/base.css",
        "text/css; charset=utf-8",
        "no-cache",
    ),
    "/console/css/compact.css": (
        "console/css/compact.css",
        "text/css; charset=utf-8",
        "no-cache",
    ),
    "/console/css/components.css": (
        "console/css/components.css",
        "text/css; charset=utf-8",
        "no-cache",
    ),
    "/console/css/controls.css": (
        "console/css/controls.css",
        "text/css; charset=utf-8",
        "no-cache",
    ),
    "/console/css/default-view.css": (
        "console/css/default-view.css",
        "text/css; charset=utf-8",
        "no-cache",
    ),
    "/console/css/final.css": (
        "console/css/final.css",
        "text/css; charset=utf-8",
        "no-cache",
    ),
    "/console/css/goal-review.css": (
        "console/css/goal-review.css",
        "text/css; charset=utf-8",
        "no-cache",
    ),
    "/console/css/overlays.css": (
        "console/css/overlays.css",
        "text/css; charset=utf-8",
        "no-cache",
    ),
    "/console/css/pages.css": (
        "console/css/pages.css",
        "text/css; charset=utf-8",
        "no-cache",
    ),
    "/console/css/primitives.css": (
        "console/css/primitives.css",
        "text/css; charset=utf-8",
        "no-cache",
    ),
    "/console/css/projects.css": (
        "console/css/projects.css",
        "text/css; charset=utf-8",
        "no-cache",
    ),
    "/console/css/responsive.css": (
        "console/css/responsive.css",
        "text/css; charset=utf-8",
        "no-cache",
    ),
    "/console/css/shell.css": (
        "console/css/shell.css",
        "text/css; charset=utf-8",
        "no-cache",
    ),
    "/console/css/sop-evidence.css": (
        "console/css/sop-evidence.css",
        "text/css; charset=utf-8",
        "no-cache",
    ),
    "/console/css/wizard-review.css": (
        "console/css/wizard-review.css",
        "text/css; charset=utf-8",
        "no-cache",
    ),
    "/console/css/wizard.css": (
        "console/css/wizard.css",
        "text/css; charset=utf-8",
        "no-cache",
    ),
    "/console/css/workbench.css": (
        "console/css/workbench.css",
        "text/css; charset=utf-8",
        "no-cache",
    ),
    "/console/main.js": (
        "console/main.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/console/core/requirement-review.js": (
        "console/core/requirement-review.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/console/core/dom.js": (
        "console/core/dom.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/console/core/format.js": (
        "console/core/format.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/console/core/i18n.js": (
        "console/core/i18n.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/console/core/prefs.js": (
        "console/core/prefs.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/console/core/projects.js": (
        "console/core/projects.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/console/core/tasks.js": (
        "console/core/tasks.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/console/core/theme.js": (
        "console/core/theme.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/console/core/goal.js": (
        "console/core/goal.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/console/wizard.js": (
        "console/wizard.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/console/core/sop.js": (
        "console/core/sop.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/console/core/workbench.js": (
        "console/core/workbench.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/console/core/stage3b.js": (
        "console/core/stage3b.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/console/core/control.js": (
        "console/core/control.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/console/core/ui.js": (
        "console/core/ui.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/console/core/review.js": (
        "console/core/review.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/console/core/defaultview.js": (
        "console/core/defaultview.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/console/core/selectors.js": (
        "console/core/selectors.js",
        "application/javascript; charset=utf-8",
        "no-cache",
    ),
    "/styles.css": ("styles.css", "text/css; charset=utf-8", "no-cache"),
    "/manifest.webmanifest": (
        "manifest.webmanifest",
        "application/manifest+json; charset=utf-8",
        "no-cache",
    ),
    "/sw.js": ("sw.js", "application/javascript; charset=utf-8", "no-cache"),
    "/icons/icon.svg": ("icons/icon.svg", "image/svg+xml", "public, max-age=86400"),
    "/icons/icon-maskable.svg": (
        "icons/icon-maskable.svg",
        "image/svg+xml",
        "public, max-age=86400",
    ),
    "/icons/icon-192.png": ("icons/icon-192.png", "image/png", "public, max-age=86400"),
    "/icons/icon-512.png": ("icons/icon-512.png", "image/png", "public, max-age=86400"),
    "/icons/icon-maskable-512.png": (
        "icons/icon-maskable-512.png",
        "image/png",
        "public, max-age=86400",
    ),
    "/icons/apple-touch-icon.png": (
        "icons/apple-touch-icon.png",
        "image/png",
        "public, max-age=86400",
    ),
}

# Stage 2 read-only SOP / evidence route patterns.
_SOP_ID_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
_SOP_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_DEV_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_PROJECT_ROUTE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
HOST_BRIDGE_PREFIX = "/api/v1/host/"
_EVIDENCE_CONTENT_REF_RE = re.compile(r"^[0-9a-f]{64}$")
_STAGE2_STATIC_ROUTES = frozenset({("sops",)})


def _stage2_query_allowed(query: str, allowed_keys: set[str]) -> bool:
    """Validate the query-string keys for Stage 2 read-only routes.

    Only the documented key names may appear, at most once, with non-empty
    fields. Values are forwarded so the coordinator returns its canonical
    ``400 INVALID_REQUEST`` for malformed ``runId``/``limit`` bounds (matching
    Caddy-edge behavior); unknown/duplicate keys are rejected at the proxy.
    """

    if not query:
        return True
    if "#" in query or ";" in query:
        return False
    fields = query.split("&")
    if any(field == "" for field in fields):
        return False
    seen: set[str] = set()
    for field in fields:
        raw_key = field.split("=", 1)[0]
        try:
            key = unquote(raw_key)
        except Exception:
            return False
        if key not in allowed_keys or key in seen:
            return False
        seen.add(key)
    return True


def _is_stage2_route(route: list[str]) -> bool:
    if tuple(route) in _STAGE2_STATIC_ROUTES:
        return True
    if len(route) == 4 and route[0] == "sops" and route[2] == "versions":
        return True
    if (
        len(route) == 3
        and route[0] == "tasks"
        and route[2] in {"sop", "evidence-bundles"}
    ):
        return True
    return False


def _api_path_allowed(path: str, method: str) -> bool:
    """Return whether the browser client is allowed to call this API route.

    Trusted-header mode exposes only the task/approval/node-directory routes
    used by the browser UI, including user-scoped P4 task controls and P3 goal
    revision (POST only), the stateless GoalCompiler candidate helper (POST
    only), same-node run takeover (POST only) and read-only Q6 context-manifest
    audit pages (GET only), the read-only Scenario Pack catalog (GET only),
    the read-only project management overview (GET only), and the local
    read-only delivery profile catalog (GET only, never proxied). Node
    command/heartbeat, run, E3 context upload, pairing, device and other
    administration routes remain on the internal network.
    """

    split_path = urlsplit(path)
    raw_path = split_path.path
    query = split_path.query
    if raw_path != "/" and (raw_path.endswith("/") or "//" in raw_path):
        return False
    parts = [unquote(part) for part in raw_path.split("/") if part]
    if len(parts) < 2 or parts[0] != "api" or parts[1] != "v1":
        return False
    route = parts[2:]
    if any(
        not part or part in {".", ".."} or "/" in part or "\\" in part
        for part in route
    ):
        return False
    if route == ["health"]:
        return method == "GET"
    if method == "GET" and not query and "%" not in raw_path:
        # First-class project registry (list/detail). Host-local writes go
        # through the separate loopback Host bridge, never the coordinator.
        if route == ["projects"]:
            return True
        if (
            len(route) == 2
            and route[0] == "projects"
            and _PROJECT_ROUTE_ID_RE.fullmatch(route[1])
        ):
            return True
    if (
        len(route) == 3
        and route[0] == "projects"
        and route[2] in {"nodes", "overview"}
    ):
        return method == "GET"
    if (
        len(route) in (3, 4)
        and route[0] == "projects"
        and route[2] == "development-sessions"
    ):
        # Read-only development session list/detail (Q11/Q12). Writes and
        # node-facing session reports stay off the browser proxy.
        if method != "GET":
            return False
        if len(route) == 4:
            return bool(_DEV_SESSION_ID_RE.fullmatch(route[3]))
        return True
    if _is_stage2_route(route):
        # Stage 2: read-only SOP projections and evidence bundles (GET only).
        # Percent-encoding is never accepted on these routes; safe IDs are
        # validated against the coordinator's exact patterns.
        if method != "GET" or "%" in raw_path:
            return False
        if route == ["sops"]:
            return query == ""
        if len(route) == 4 and route[0] == "sops" and route[2] == "versions":
            return (
                query == ""
                and bool(_SOP_ID_RE.fullmatch(route[1]))
                and bool(_SOP_VERSION_RE.fullmatch(route[3]))
            )
        if len(route) == 3 and route[0] == "tasks" and route[2] == "sop":
            return bool(_TASK_ID_RE.fullmatch(route[1])) and _stage2_query_allowed(
                query, {"runId"}
            )
        if (
            len(route) == 3
            and route[0] == "tasks"
            and route[2] == "evidence-bundles"
        ):
            return bool(_TASK_ID_RE.fullmatch(route[1])) and _stage2_query_allowed(
                query, {"runId", "limit"}
            )
        return False
    if (
        method == "GET"
        and not query
        and len(route) == 4
        and route[0] == "tasks"
        and route[2] == "evidence-artifacts"
        and bool(_TASK_ID_RE.fullmatch(route[1]))
        and bool(_EVIDENCE_CONTENT_REF_RE.fullmatch(route[3]))
        and "%" not in raw_path
    ):
        return True
    if route[:1] == ["acceptance"]:
        if method != "POST" or query:
            return False
        if raw_path in ACCEPTANCE_PATHS:
            return True
        return (
            len(route) == 4 and route[1] == "approvals"
            and bool(_TASK_ID_RE.fullmatch(route[2])) and route[3] == "decisions"
        )
    if len(route) >= 3 and route[0] == "tasks" and route[2] == "acceptance":
        if not _TASK_ID_RE.fullmatch(route[1]):
            return False
        if len(route) == 3:
            return method == "GET" and _stage2_query_allowed(
                query, {"goalVersion", "attemptId", "cursor", "limit"}
            )
        if query:
            return False
        if route[3:] == ["actions"]:
            return method == "POST"
        if len(route) == 5 and route[3] == "evidence" and method == "GET":
            attempt_id, _, index = route[4].rpartition(":")
            return bool(_TASK_ID_RE.fullmatch(attempt_id) and re.fullmatch(r"[0-9]+", index))
        return False
    if route == ["tasks"]:
        return method in {"GET", "POST"}
    if len(route) == 2 and route[0] == "tasks":
        return method == "GET"
    if len(route) == 3 and route[0] == "tasks" and route[2] == "events":
        return method == "GET"
    if (
        len(route) == 3
        and route[0] == "tasks"
        and route[2] == "context-manifests"
    ):
        return method == "GET"
    if (
        len(route) == 3
        and route[0] == "tasks"
        and route[2] in {"hold", "commands", "goals", "takeover"}
    ):
        return method == "POST"
    if route == ["goals", "compile"]:
        return method == "POST"
    if route == ["requirement-checks"]:
        return method == "POST" and raw_path == REQUIREMENT_CHECKS_PATH
    if route == ["delivery-profiles"]:
        # Read-only shared delivery profile catalog served locally by this
        # web server (never proxied to the coordinator).
        return method == "GET"
    if route == ["scenario-packs"]:
        return method == "GET"
    if len(route) == 2 and route[0] == "scenario-packs":
        return method == "GET"
    if len(route) == 2 and route[0] == "approvals":
        return method == "GET"
    if len(route) == 3 and route[0] == "approvals" and route[2] == "decisions":
        return method == "POST"
    return False
