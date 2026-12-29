#!/usr/bin/env python3
"""Read-only pilot readiness CLI for Sinan (formerly AgentConsistency; wire tool ids keep the old identifier).

Checks a running coordinator (and optional web endpoint) without writing any
state or printing credentials:

* coordinator health (`GET /v1/health`);
* Scenario Pack catalog (`GET /v1/scenario-packs`) and pack count;
* project nodes (`GET /v1/projects/{projectId}/nodes`; at least one online);
* project overview (`GET /v1/projects/{projectId}/overview`): bounded metrics,
  queue and access summary used for pilot success metrics;
* optional web reachability (`--web`: `GET /healthz`, fallback `GET /`).

The coordinator is an internal service in the deployment profile. Run this CLI
from a host/container that can reach it directly (for example the demo
loopback coordinator or a one-off command on the deploy network). Loopback
requests bypass ambient HTTP proxies; redirects are not followed. User auth is
supplied as trusted headers (`--actor`/`--projects`/`--roles`, matching the
trusted-header deployment mode) or as dev `X-Actor` (`--dev`). `--token` is an
optional bearer token for an authenticating front proxy only and is never
printed. A read-only user identity is expected; node tokens/markers are
rejected by the overview API and are not used here.

Exit codes: `0` when all required checks pass (warnings may be present), `2`
when any required check fails or configuration is invalid. Warnings never
mask failed required checks, and passing this CLI does not replace the
deployment readiness checks in deploy/README.md or the two-week pilot criteria
in docs/pilot/PILOT-KIT.md.

See docs/pilot/SUCCESS-METRICS.md for metrics definitions and collection.
"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    _REPO_ROOT = Path(__file__).resolve().parents[1]
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))

# Wire identifiers are defined in ``scripts/pilot/config.py`` and re-exported
# below; implementation modules live in the ``scripts/pilot`` package.

from scripts.pilot.config import (
    DEFAULT_COORDINATOR,
    DEFAULT_PROJECT,
    DEFAULT_TIMEOUT,
    MAX_TIMEOUT,
    PILOT_CLIENT_KIND,
    PILOT_CLIENT_VERSION,
    PROJECT_RE,
    SCHEMA_VERSION,
    TOOL,
    USER_AGENT,
    ConfigError,
    Options,
    _env_truthy,
    _normalize_base_url,
    _positive_timeout,
    _split_list,
    build_parser,
    resolve_options,
)
from scripts.pilot.http import (
    LOOPBACK_HOSTS,
    MAX_MESSAGE_CHARS,
    MAX_RESPONSE_BYTES,
    HttpResponse,
    _NoRedirectHandler,
    _auth_guidance,
    _error_summary,
    _guidance_for_status,
    _http_get,
    _opener_for,
    _redact_message,
)
from scripts.pilot.validate import (
    MAX_QUEUE_PREVIEW,
    OVERVIEW_SECTIONS,
    OVERVIEW_TOP_LEVEL,
    _expect_dict,
    _expect_int,
    _expect_list,
    _expect_number_or_null,
    _overview_warnings,
    validate_overview_shape,
)
from scripts.pilot.runner import (
    Check,
    PilotRunner,
    _error_report,
    _human_report,
    _make_failure,
    _utc_now,
    main,
)


if __name__ == "__main__":
    raise SystemExit(main())
