# Sinan web client

This is the responsive, installable browser client for the phase-1 coordinator
API, branded **Sinan (formerly AgentConsistency)** in user-facing display, PWA
metadata and console copy. Technical identifiers keep the legacy
`AgentConsistency` name for compatibility (see “Sinan naming compatibility” below).
It is served by a small stdlib proxy that can run either in local development
identity mode or behind a trusted authenticating reverse proxy.
In trusted mode it can also forward the proxy's project authorization claims.

## Requirement review for code projects

The simple wizard posts the instruction and the selected worker's
`requirementChecks` to `/api/v1/requirement-checks`. This read-only Web route
uses the portable planner, without a CLI, project access or task creation.
It requires the configured identity in trusted mode. Allow the exact POST
path at the reverse proxy when using code starters. The browser discards
late responses after edits or scope changes. Only the plan digest travels
as an extra source reference. The coordinator recomputes the plan and
rejects mismatches. See the [verification protocol](../../docs/test-runners.md#requirement-driven-checks).

The review panel renders text only. It uses the original instruction lines
to label examples. Task detail exposes verdicts under `requirementReview`
for the current goal and run. The overview and pending final decision show
the same results, with related test names summarized separately.
Goal revision hides the previous internal receipt, previews the revised
instruction against the frozen descriptor and puts the new receipt in the
confirmed request before computing the idempotency key. Editing while the
preview or confirmation is open invalidates it.

## Browser module map

The server delivers plain scripts and ES modules without a bundler. Add each
new script to the explicit routes in `clients/web/server/routes.py`
(re-exported as `clients/web/server/__init__.py::STATIC_ROUTES`) and the
offline shell in `sw.js`. The current cache is `ac-web-shell-v4`. See the
[acceptance guide](../../docs/acceptance.md) for delivery and recovery.

The server implementation itself lives in the `clients/web/server/` package;
its `__init__.py` is the compatibility facade and `python -m clients.web.server`
is handled by `__main__.py`:

- `clients/web/server/identity.py` - identity modes, trusted
  identity/project-claims/roles headers, OIDC group-role prefix and role
  display parsing.
- `clients/web/server/routes.py` - explicit static asset routes
  (`STATIC_ROUTES`, `SCRIPT_ROUTES`), the browser API allowlist
  (`_api_path_allowed`, Stage 2 route patterns) and the `STATIC_DIRECTORY`
  anchor for `clients/web`.
- `clients/web/server/proxy.py` - trusted-identity extraction and coordinator
  API proxying.
- `clients/web/server/local_routes.py` - local endpoints: health, identity,
  static assets, materials, delivery profiles and agent goal drafts.
- `clients/web/server/host_bridge_routes.py` - local Host bridge handler,
  loopback/origin/CSRF and JSON body checks.
- `clients/web/server/handler.py` - HTTP dispatch and response framing.
- `clients/web/server/http_server.py` - `WebClientServer` configuration and
  `create_web_server`.
- `clients/web/server/cli.py` - CLI flags/env resolution, `build_parser` and
  `main`.

`clients/web/server/__init__.py` re-exports the historical names and patch
points (`create_web_server`, `WebClientServer`, `WebClientHandler`,
`STATIC_ROUTES`, `_api_path_allowed`, `_MaterialStore`, identity helpers and
CLI helpers).

- `index.html` loads the deferred `engine/` and `legacy/` scripts in dependency
  order. `app.js` owns the shared task selection and assembles `ACBridge`.
  The default console and `?legacy=1` use the same requests and state.
- `console/main.js` is the entry module: it owns the workspace/create/list
  navigation lifecycle and delegates to `console/app/`: `state.js` (state
  object and read-only view snapshots), `controllers.js` (shell/panel/action
  assembly), `events.js` (global listeners and the single refresh scheduler),
  `project-switch.js` (project scope switching), `history.js` (popstate) and
  `boot.js` (startup sequence). All six app modules are explicit routes and
  precached by the service worker. Use `console/shell/` for navigation and
  refresh, `panels/` for views, `review/` for diff and comment interactions,
  and `actions/` for user commands.
- `console/shell/projects.js` owns the project switcher, panel and manager
  wiring; the `console/shell/projects/` modules hold `modal.js` (add-project
  modal state and Host bridge calls), `modal-view.js` (browse and confirm
  step rendering) and `helpers.js` (shared copy/DOM helpers); and
  `console/core/projects.js` holds the pure normalizers. All four shell
  modules are explicit routes and precached by the service worker.
- `console/wizard.js` assembles `console/wizard/`. Both modes share the
  draft, node selection, preflight and submit path. Simple mode is split into
  `simple.js` (controller/state/API) and the `simple/` modules: `delivery.js`
  (delivery profile catalog), `acceptance.js` (acceptance parsing/matching),
  `materials.js` (material prompt helpers), `sessions.js`
  (development-session helpers) and `view.js` (DOM rendering); every module
  is an explicit route and precached by the service worker.
- `console/core/i18n.js` is the console i18n facade over `console/core/i18n/`:
  the `en-*.js`/`zh-*.js` feature modules hold the dictionaries in original
  key order (`shell`, `wizard`, `wizard-simple`, `wizard-advanced`,
  `sop-evidence`, `workbench-approvals`, `workbench-context`,
  `workbench-controls`, `review`, `overview`, `palette`, `confirmations`,
  `summaries`) while the facade still exports `LOCALES`, `STRINGS` and every
  locale/phase helper unchanged. All dictionary modules are explicit routes
  and precached by the service worker.
- `console/core/goal.js` is the Stage 1B Goal pure-model facade over
  `console/core/goal/`: `constants.js` (enums and bounds), `normalize.js`
  (bounded/cloned values and refs), `compiler.js` (GoalCompiler response
  normalization), `draft.js` (draft lifecycle and serialization),
  `validation.js` (object classification and preflight), `request.js`
  (create body/idempotency matrix) and `scenarios.js` (scenario policy and
  scoping). The public export surface is unchanged; every module is an
  explicit route and precached by the service worker.
- `console/console.css` is the stylesheet entry: it `@import`s the feature
  modules under `console/css/` in original cascade order (`base`, `shell`,
  `components`, `pages`, `responsive`, `wizard`, `wizard-review`,
  `sop-evidence`, `workbench`, `controls`, `overlays`, `primitives`,
  `compact`, `goal-review`, `default-view`, `projects`, `final`). Keep the
  import order; all CSS modules are explicit routes and precached by the
  service worker.
- `console/core/workbench.js` is the Stage 3A workbench pure-model facade.
  It re-exports the unchanged public API from the `console/core/workbench/`
  modules: `model.js` (approval enums, bounded text helpers, size limits),
  `decisions.js` (decision reason/annotations, quorum/governance,
  decision/hold request parity, error mapping), `preview.js` (bounded
  approval preview), `feeds.js` (Q2 activity and Q6
  context-manifest audit), `handoff.js` (advisory handoff) and `insight.js`
  (derived overview insight). Every module is an explicit route and
  precached by the service worker.
- `console/core/stage3b.js` is the Stage 3B pure-model facade for P3/P4/P6
  plus steer. It re-exports the `console/core/stage3b/` modules:
  `constants.js`, `utils.js`, `goal.js` (goal draft/diff/validation/request/
  idempotency), `controls.js` (control/steer eligibility, bodies, keys,
  receipts, errors) and `takeover.js` (takeover progress/targets/body/keys
  and BLOCKED guidance). Every module is an explicit route and precached by
  the service worker.
- `engine/controls.js` keeps the legacy `createEngineControls` factory and
  return surface unchanged over classic scripts under `engine/controls/`
  loaded before it in `index.html`: `specs.js` (phase/status sets,
  action/retry specs and labels), `model.js` (epoch discovery, latest-control
  projection, gating state/outcome/hint text), `view.js` (task-control card
  rendering and confirmation prompt) and `actions.js` (request/retry/
  confirm/cancel, P4 command POST, tracking and error mapping). Classic
  scripts share the mutable control state object created by the facade; all
  four helpers are explicit routes and precached by the service worker.
- `tests/test_web.py` retains the unittest entry points. The cases live in
  `tests/web_cases/`. Run `node quality/ui/run_refactor_checks.mjs` from the
  repository root for a fresh local browser fixture with a simulated draft,
  a real creation request, duplicate clicks, conflict and lost-reply retries.

## Generic projects and the local Host

The console topbar shows a project switcher fed by `GET /api/v1/projects`.
Selecting a project updates the URL, preferences, task list, overview,
approvals, nodes, sessions, evidence and wizard draft scope; polling and
in-flight node loads are ignored while a switch is in progress. The old
profile-menu `Project` field remains as a manual/legacy compatibility input.

`Add project` is available only when the web server is configured with a
local Host bridge:

```bash
uv run python -m clients.web.server \
  --port 8081 \
  --coordinator http://127.0.0.1:8080 \
  --host-bridge http://127.0.0.1:8787 \
  --host-bridge-token-file ~/.sinan/host/host.token
```

The token never reaches the browser. The web server proxies only these exact
server-side routes to the loopback Host Admin API:

| Browser route | Host operation |
| --- | --- |
| `GET /api/v1/host/capabilities` | Local probe: bridge configured, token valid, Host reachable |
| `GET /api/v1/host/projects`, `POST /api/v1/host/projects` | Local project registry list/add |
| `POST /api/v1/host/projects/preview` | Directory type, Git facts, conflicts, profile candidates |
| `GET /api/v1/host/fs/directories?path=...` | Bounded directory-only chooser |
| `DELETE /api/v1/host/projects/{projectId}` | Retire a Host binding when no active tasks remain |

The chooser shows only directories (`.git` and hidden entries are omitted);
an absolute path can be typed for fast navigation. The confirm step requires
an explicit valid profile candidate (or a profile passed from the Host CLI),
shows assertion counts/acceptance ids and displays blocking errors. A project
is only added after **Add and start**; the console then selects it and shows
its worker in the simple/advanced wizard target summary.

Security gates: the bridge is disabled unless explicitly configured; it
accepts only loopback browser clients by default and requires a loopback Host
URL. In `trusted-header` mode it stays disabled unless
`--host-bridge-allow-trusted` (or `AC_WEB_HOST_BRIDGE_ALLOW_TRUSTED=1`) is set,
and every request still requires the trusted identity header. State-changing
bridge POST/DELETE calls reject cross-origin `Origin` values and require
`Content-Type: application/json`; the browser never receives the Host token.
Only enable the bridge in trusted mode for a single-admin or additionally
authorized deployment, because any authenticated caller of that web server can
then browse directories on the bridged Host. The public
Caddy edge allows only read-only project GETs and blocks all `/api/v1/host/*`
routes. See [Projects and the local Host](../../docs/projects.md) for the full
model and [Host bridge tests](tests/web_cases/project_host.py) for coverage.

Simple-mode review displays the target project, selected worker node and
Host/workspace label; advanced-mode node cards and step 4 show the same
metadata. Project-scoped approver queues pass the current `projectId` to the
task list so a switched project never displays another project's tasks;
legacy `?legacy=1` queues keep their unfiltered compatibility behavior.

## Local development

Local development requires the coordinator to run with `AC_IDENTITY_MODE=dev`.
In dev mode the browser supplies `X-Actor` and the web proxy forwards it to the
coordinator. This mode is for loopback development only.

Terminal 1 — coordinator:

```bash
AC_IDENTITY_MODE=dev AC_COORDINATOR_DB=/tmp/agentconsistency.sqlite3 \
  uv run python -m services.coordinator.api
```

Terminal 2 — web client (defaults: host `127.0.0.1`, port `8081`, dev identity,
coordinator `http://127.0.0.1:8080`):

```bash
uv run python -m clients.web.server --port 8081
```

Open <http://127.0.0.1:8081>. A node runtime must be running separately to
execute task commands and open approvals. The one-command demo launcher
(`scripts/run_demo.py`) continues to start this default dev setup.

**Parallel connection backlog:** `WebClientServer(ThreadingHTTPServer)` sets
`request_queue_size = 128` (with `daemon_threads = True`), mirroring the
coordinator's `CoordinatorHTTPServer`. The stdlib default backlog of 5 can
overflow when a browser opens the whole console module graph
(`/console/core/*.js`, `/console/wizard.js`, CSS, `/app.js`) while API calls and
multiple tabs are in flight, surfacing as `net::ERR_CONNECTION_RESET` on a
static asset (observed on `/console/core/dom.js` during parallel UI capture).
Large backlogs queue the burst instead of resetting connections. Regression
tests create the real `WebClientServer`, verify the backlog/daemon settings,
hold 24 concurrent pending connects before the accept loop runs (fails with
the old backlog of 5 via `ConnectionResetError`/`TimeoutError`), and then run
16-connection mixed static+API bursts for 3 rounds asserting no resets/timeouts,
no 5xx, exact static bytes/content-types/cache headers and valid JSON API
responses.

## Identity modes

The web proxy has two identity modes, selected by `--identity-mode` or
`AC_WEB_IDENTITY_MODE`:

| Mode | Browser `X-Actor` | Trusted header | Use |
| --- | --- | --- | --- |
| `dev` (default) | Forwarded to coordinator | Not read | Loopback development |
| `trusted-header` (alias `trusted`) | Stripped; never forwarded | Required; forwarded to coordinator, plus optional project claims and roles | Production/pilot behind an auth proxy |

Accepted mode values: `dev`, `trusted`, `trusted-header` (`trusted_header` is
also normalized). Unknown or blank values fail at startup.

### Trusted identity configuration

```bash
AC_WEB_IDENTITY_MODE=trusted \
AC_WEB_IDENTITY_HEADER=X-Authenticated-Subject \
AC_WEB_PROJECT_CLAIMS_HEADER=X-Authenticated-Projects \
AC_WEB_IDENTITY_ROLES_HEADER=X-Authenticated-Roles \
AC_WEB_GROUP_ROLE_PREFIX=role: \
AC_WEB_HOST=0.0.0.0 \
AC_WEB_PORT=8081 \
AC_COORDINATOR_URL=http://coordinator:8080 \
  uv run python -m clients.web.server
```

Equivalent flags: `--identity-mode trusted-header --identity-header
X-Authenticated-Subject --project-claims-header X-Authenticated-Projects
--identity-roles-header X-Authenticated-Roles --group-role-prefix role:
--host 0.0.0.0 --port 8081 --coordinator http://coordinator:8080`. Flags
override `AC_WEB_HOST`, `AC_WEB_PORT` and `AC_COORDINATOR_URL`; host/port must
be a valid bind address and port 1–65535.

In trusted mode the web proxy:

- requires exactly one non-empty value of the configured identity header on
  `/api/*` and `/identity`; missing, empty, duplicate or control-character
  values return `401 UNAUTHENTICATED` without contacting the coordinator;
- forwards that value to the coordinator under the same configured header name
  (`X-Authenticated-Subject` by default). Configure the coordinator with
  `AC_IDENTITY_MODE=trusted-header` and the same `AC_IDENTITY_HEADER`;
- forwards the optional trusted project-claims header (default
  `X-Authenticated-Projects`; see below) under the same configured header name.
  Configure the coordinator with `AC_IDENTITY_MODE=trusted-header`,
  `AC_IDENTITY_HEADER`, and `AC_IDENTITY_PROJECTS_HEADER` (default
  `X-Authenticated-Projects`);
- forwards the optional trusted roles header (default `X-Authenticated-Roles`;
  see below) under the same configured header name. Configure the coordinator
  with `AC_IDENTITY_MODE=trusted-header` and the same
  `AC_IDENTITY_ROLES_HEADER` (default `X-Authenticated-Roles`);
- forwards only `Content-Type`, `Idempotency-Key`, `Accept` and the configured
  identity/project-claims/roles headers from browser requests. Browser-supplied
  `X-Actor`, `X-Node-Id` and any other headers are never forwarded;
- partitions OIDC groups passed in the trusted project-claims header using
  `AC_WEB_GROUP_ROLE_PREFIX` (default `role:`): `role:<role>` groups become
  role tokens (never projects), remaining groups stay project claims, and
  group-derived roles are forwarded only when no direct roles header is
  present (see "OIDC group-to-roles mapping" below);
- exposes only the browser UI API surface (see below) and returns
  `403 FORBIDDEN` for node, run, pairing, device and goal-revision routes;
- returns `Cache-Control: no-store` on proxied API responses and `/identity`.

The coordinator's own trusted-header mode is the authority; the web proxy is a
forwarding boundary, not an authenticator.

The proxy connects directly to `AC_COORDINATOR_URL` and ignores ambient
`HTTP_PROXY`/system proxy settings, so the coordinator hostname must be
directly reachable from the web container (no proxy hop is inserted).

### Trusted project claims

The coordinator can authorize projects from a trusted proxy claim instead of a
device binding. The web proxy forwards that claim only in trusted-header mode:

- Env `AC_WEB_PROJECT_CLAIMS_HEADER` / CLI `--project-claims-header`; default
  `X-Authenticated-Projects`. A header name configured in dev mode is rejected.
- The header is optional. If it is missing, empty, whitespace-only or contains
  only commas, the web proxy forwards no project header (coordinator falls back
  to its device-binding behavior) and `/identity` reports `projects: []`.
- A present value is comma-separated project ids. The proxy trims entries, drops
  empty entries, dedupes while preserving order, and forwards the normalized
  comma-separated value under the configured header name. A JSON string array
  from the upstream proxy is also accepted and forwarded as a compact JSON
  array (coordinator supports both forms).
- With `AC_WEB_GROUP_ROLE_PREFIX` enabled (default `role:`), tokens starting
  with the prefix (case-sensitive) are **role groups**, not projects: the
  suffix is validated as a role token and extracted as a role, and the token is
  never forwarded as a project claim. Remaining tokens are projects. If a
  present header contains only role groups, the proxy forwards whitespace as
  the project-claims value so the coordinator treats claims as
  present-but-empty (fail closed) instead of falling back to device scope; see
  "OIDC group-to-roles mapping" below. Set `AC_WEB_GROUP_ROLE_PREFIX=""` to
  disable the partition and restore the pre-R7 behavior exactly.
- `*` wildcard claims, control characters, malformed JSON, non-string JSON
  entries and duplicate header lines are rejected with `400
  INVALID_PROJECT_CLAIMS` before contacting the coordinator.
- Dev mode never reads or forwards any project-claims header; browser-supplied
  copies are ignored. In trusted mode a browser-supplied copy is only harmless
  because the edge proxy strips it before injecting the trusted value; duplicate
  surviving copies are rejected as ambiguous.
- `/identity` exposes `projectClaimsHeader` and `projects` (for example
  `{"projectClaimsHeader":"X-Authenticated-Projects","projects":["P9","P10"]}`)
  and the top bar shows a visible `Projects: P9, P10` (or
  `Projects: none claimed`) indicator. The Project input stays editable for
  list filtering only; it never grants authority.

### Trusted roles and approver identity

Maker-checker approvals need an approver identity that is separate from the
task creator. The web proxy forwards role claims from the trusted edge to the
coordinator; it never invents or authorizes roles itself:

- Env `AC_WEB_IDENTITY_ROLES_HEADER` / CLI `--identity-roles-header`; default
  `X-Authenticated-Roles`. Empty or `-` disables roles forwarding in trusted
  mode. A roles header configured in dev mode is rejected; dev mode never
  trusts or forwards roles.
- The roles header is optional. A present non-empty value is forwarded **raw**
  under the configured header name to the coordinator under the same name
  (`AC_IDENTITY_ROLES_HEADER`, default `X-Authenticated-Roles`). The coordinator
  is authoritative for role syntax and returns `400 INVALID_ROLES` for
  malformed values; the web proxy does not block API calls on role syntax.
- An **absent** roles header is not forwarded, so the coordinator may apply its
  `AC_APPROVER_SUBJECTS` allowlist fallback. A **present-but-empty** (or
  whitespace-only) roles header is forwarded as whitespace; the coordinator
  then records an empty roles context and fails closed for role-based authority
  (no allowlist fallback), matching the coordinator's distinction between
  absent and empty. Duplicate trusted roles header lines or control characters are rejected with
  `400 INVALID_ROLES` before contacting the coordinator, since a surviving
  browser copy would be ambiguous.
- The upstream edge proxy must **strip** any client-supplied roles header
  (including intermediate groups/roles headers) and inject only the verified
  roles value; a browser-supplied copy is only harmless because the edge
  replaces it. The roles header must contain roles only (e.g. `approver`,
  `P9:approver`; comma-separated or a JSON string array per the coordinator
  contract; tokens are 1–64 chars from `[A-Za-z0-9_.:@|+/=-]`, up to 64
  tokens), not a mixed groups list containing arbitrary group names.
- `/identity` exposes `rolesHeader` and a permissively parsed `roles` array for
  display (`roles: []` when absent, empty or malformed; display parsing never
  blocks API calls). The top bar shows `Roles: ...` and an approver state
  derived from the roles header (`approver` or a claimed project's
  `<project>:approver`); role-less/env-allowlist approvers are labelled
  `no role grant (coordinator allowlist may authorize)`. Roles alone never
  authenticate: a missing subject header still returns `401`. The coordinator
  enforces actual approver authority (roles, project roles, or
  `AC_APPROVER_SUBJECTS`).
- Dev mode keeps the editable Actor field and never trusts roles; a second dev
  actor can decide maker-checker approvals for local testing (dev is not a
  security boundary; the creator is still forbidden from self-approval).

### OIDC group-to-roles mapping (Keycloak/oauth2-proxy)

For the default enterprise stack (Keycloak → oauth2-proxy → Caddy → web), OIDC
groups arrive as the trusted project-claims header value (for example
`P9,role:P9:approver,role:approver`). The web proxy partitions that list using
`AC_WEB_GROUP_ROLE_PREFIX` / `--group-role-prefix` (default `role:`) so a
deployment does not need a custom auth proxy or `AC_APPROVER_SUBJECTS` for
role-group approvers:

- **Configuration.** `AC_WEB_GROUP_ROLE_PREFIX` (default `role:`) must be 1–32
  safe characters from `[A-Za-z0-9_.:-]` (no whitespace, comma, brackets or
  control characters); the empty string disables group-role extraction. CLI
  and env must agree when both are set. The value is validated in every mode;
  dev mode ignores it for identity extraction (and rejects invalid values).
- **Partition.** Tokens are trimmed; duplicates are removed preserving order.
  A token starting with the configured prefix (case-sensitive) has the prefix
  removed and the remaining suffix validated against the coordinator role-token
  syntax (`[A-Za-z0-9_.:@|+/=-]{1,64}`, at most 64 distinct roles). The
  resulting role token (for example `P9:approver` or `approver`) is collected
  for the roles header and is **never** forwarded as a project claim. Empty or
  invalid suffixes (`role:`, `role:bad role`, `role:bad*role`) return `400
  INVALID_ROLES` from `/identity` and `/api/*` without contacting the
  coordinator and without echoing the token; project-claims errors remain `400
  INVALID_PROJECT_CLAIMS`. Non-prefixed tokens remain project claims as before
  (`Role:approver`, `agent:role:approver` are projects when the prefix is
  `role:`).
- **Filtered projects.** The project header is forwarded normalized
  (comma-separated, or compact JSON array when the upstream form was JSON).
  If a present upstream header contained only role groups, the proxy forwards a
  whitespace value under the project-claims header so the coordinator sees
  present-but-empty claims and fails closed instead of using device fallback;
  `/identity` then reports `projects: []`. An absent/blank header still means
  no claims forwarded (existing behavior).
- **Roles precedence.** A direct trusted roles header (default
  `X-Authenticated-Roles`) is authoritative when present — even
  present-but-empty or malformed: existing raw-forwarding/fail-closed
  semantics are unchanged and group roles are **not** merged. Group tokens are
  still stripped/validated out of projects. When the direct roles header is
  absent and group roles exist, the proxy forwards them comma-separated
  (deduped, order preserved) under the configured roles header. When neither
  exists, no roles header is forwarded, preserving `AC_APPROVER_SUBJECTS`
  fallback. If the roles header is disabled (`AC_WEB_IDENTITY_ROLES_HEADER=-`),
  group tokens are still filtered out of projects, but no roles are forwarded
  or displayed (`rolesSource: "none"`).
- **`/identity`.** Existing fields are preserved; the response adds
  `groupRolePrefix` (`"role:"` default, `null` when disabled/dev) and
  `rolesSource` (`"header"` when the direct roles header is present including
  empty/malformed, `"groups"` when group-derived roles are used, `"none"`
  otherwise/dev). `projects` is the filtered list and `roles` is the effective
  role list (direct header parsed permissively for display, else extracted
  group roles). Display parsing of the direct roles header remains permissive
  (malformed direct roles still show `roles: []` and are forwarded raw for the
  coordinator to reject); malformed group suffixes return `400 INVALID_ROLES`.
  Missing identity still returns `401 UNAUTHENTICATED` before group parsing.
- **Authorization.** Filtered projects and effective roles are forwarded to the
  coordinator for every trusted `/api/*` request; coordinator approver/quorum
  authority then works from `role:approver`/`role:P9:approver` groups without
  `AC_APPROVER_SUBJECTS`. Role-only groups do not grant project access by
  themselves: a `role:P9:approver`-only user has `projects: []` and is
  authorized for P9 only through the approver role (a non-approver role-only
  user fails closed). `SELF_APPROVAL_FORBIDDEN` still applies when the
  authenticated actor equals the task creator; group-role users are ordinary
  approvers subject to existing maker-checker/quorum/overview rules.
- **Edge requirements.** Caddy/oauth2-proxy must keep stripping client-supplied
  identity, project-claims/groups and roles headers, then inject the verified
  groups under the configured project-claims header (and roles header only if
  using direct roles). Keycloak group names are exact, including the prefix and
  case (`role:approver`, `role:P9:approver`). `AC_WEB_GROUP_ROLE_PREFIX` is
  configured on the web container (ops-owned compose/env); no Caddy rewrite or
  new route is needed.

### Ambiguous configuration is rejected

Startup fails with exit code 2 (or `ValueError` from `create_web_server`) when:

- the mode or header is blank, malformed, or unsupported;
- `--identity-mode` differs from `AC_WEB_IDENTITY_MODE`;
- `--identity-header` differs from `AC_WEB_IDENTITY_HEADER`;
- `--project-claims-header` differs from `AC_WEB_PROJECT_CLAIMS_HEADER`;
- `--identity-roles-header` differs from `AC_WEB_IDENTITY_ROLES_HEADER`;
- `--group-role-prefix` differs from `AC_WEB_GROUP_ROLE_PREFIX`, or either
  value is not empty and not 1–32 characters from `[A-Za-z0-9_.:-]`;
- an identity or project-claims header is configured while the mode is `dev`;
- a roles header is configured while the mode is `dev`;
- the configured identity, project-claims and roles headers are not all
  distinct;
- a reserved header name is used (`X-Actor`, `X-Node-Id`, `Content-Type`,
  `Content-Length`, `Idempotency-Key`, `Accept`, `Host`, `Cookie`,
  `Authorization`, forwarding headers, or the default header reserved for the
  other purpose: `X-Authenticated-Projects` for identity, `X-Authenticated-Subject`
  for project claims, and any of the three trusted headers for the others).

### Reverse-proxy prerequisites (required)

Trusted mode is only safe when an authenticating reverse proxy sits in front of
the web server:

1. Terminate TLS and authenticate the user (for example Caddy + oauth2-proxy,
   Traefik forward-auth, or an OIDC gateway).
2. **Strip** any client-supplied copy of the configured identity,
   project-claims and roles headers (and `X-Actor` / `X-Node-Id` / intermediate
   groups/roles headers) on all incoming requests, then inject the verified
   subject, project claims and roles into the configured headers toward the web
   container.
3. Do **not** expose the web container directly; only the proxy may reach it.
   The web proxy trusts the configured header, so a directly reachable web
   server could be spoofed with a client-supplied header.
4. Keep an edge allowlist that blocks node/run/command administration paths.
   The web proxy repeats a UI-only allowlist in trusted mode as defense in
   depth, but the edge should not rely on it alone. The edge allowlist must
   permit `POST /api/v1/tasks/{taskId}/goals` (P3 goal revision) and
   `POST /api/v1/tasks/{taskId}/takeover` (P6 same- or cross-node run
   takeover), `POST /api/v1/goals/compile` (stateless GoalCompiler candidate
   helper), `GET /api/v1/scenario-packs` / `GET /api/v1/scenario-packs/{packId}`
   (read-only Scenario Pack catalog), `GET /api/v1/projects/{projectId}/overview`
   (read-only management overview/actionable queue; project ids limited to the
   safe slug shape `[A-Za-z0-9][A-Za-z0-9._:-]{0,127}`) and
   `GET /api/v1/tasks/{taskId}/context-manifests` (read-only Q6 audit, query
   string included) for authenticated users, while keeping `GET` on the goals
   and takeover paths, `GET`/`PUT` on `/api/v1/goals/compile`,
   non-`GET`/extra-segment scenario-pack paths,
   non-`GET`/extra-segment/encoded overview paths,
   non-`GET`/extra-segment context-manifest paths, E3
   `/api/v1/runs/{runId}/context-manifests`, and all node/run/command/pairing/
   device routes blocked.
5. Ensure the edge preserves `/healthz`, `/identity`, `/api/*` and the static
   PWA assets, and allows the `Idempotency-Key`, `Content-Type`, identity and
   project-claims and roles headers through to the web container. Inject project claims on
   both `/api/*` and the static/`/identity` route so the UI can display the
   membership indicator.
6. Map the authenticated user's project entitlement to project ids before
   injecting `X-Authenticated-Projects` (for example from OIDC groups via the
   edge proxy). Produce a single header line; omit the header when the user has
   no project claims.
7. Map approver authority in one of two ways: (a) Keycloak/oauth2-proxy groups
   with the configured `role:` prefix (`role:approver`, `role:P9:approver`)
   passed through the group/project-claims header — the web proxy extracts them
   as roles when no direct roles header is present (no custom proxy or
   `AC_APPROVER_SUBJECTS` needed); or (b) map IdP roles to roles-only tokens
   (`approver`, `P9:approver`) in `X-Authenticated-Roles` (direct header
   remains authoritative over group roles). Otherwise configure the
   coordinator's `AC_APPROVER_SUBJECTS` allowlist fallback and omit the roles
   header. Do not forward mixed OIDC groups as roles.

### Trusted-mode API allowlist

Allowed through the web proxy in trusted mode:

- `GET /api/v1/health`
- `GET /api/v1/projects/{projectId}/nodes`
- `GET /api/v1/projects/{projectId}/overview` (read-only management
  metrics/actionable queue used by the **Management overview** card; `GET` only
  — `POST`/`PUT`/`PATCH`/`DELETE`, extra segments, encoded/traversal variants and
  trailing slashes are blocked; user auth required, node headers/tokens
  rejected; project access via claims/device/project approver/env allowlist;
  returns zeros for an authorized project with no data and `403 FORBIDDEN` for
  foreign projects; Caddy limits the project id to the safe slug shape)
- `GET /api/v1/projects/{projectId}/development-sessions` and
  `GET /api/v1/projects/{projectId}/development-sessions/{sessionId}`
  (read-only Q11/Q12 session metadata used by the simple-mode continuation
  picker; `sessionId` must match the coordinator's short-id shape; writes and
  node-facing `/api/v1/nodes/{nodeId}/development-sessions/reports` remain
  blocked at both the web proxy and Caddy)
- `GET /api/v1/delivery-profiles` (read-only local catalog served by the web
  server from `contracts/delivery_profiles/v1.json`, never proxied to the
  coordinator; writes get 405; enable it in the Caddy read allowlist)
- `GET|POST /api/v1/tasks`
- `GET /api/v1/tasks/{taskId}`
- `GET /api/v1/tasks/{taskId}/events`
- `GET /api/v1/tasks/{taskId}/evidence-artifacts/{contentRef}` (Q13 full
  immutable evidence content by 64-hex contentRef; task-scoped, GET only, no
  query; the 500-char bounded list projection remains Q10)
- `GET /api/v1/tasks/{taskId}/context-manifests` (read-only Q6 audit summaries;
  `runId`/`afterCursor`/`limit` query forwarded; non-`GET`, extra segments and
  `/api/v1/runs/{runId}/context-manifests` remain blocked)
- `POST /api/v1/tasks/{taskId}/hold`
- `POST /api/v1/tasks/{taskId}/commands` (user-scoped P4 controls used by the
  Task control card; `GET /api/v1/commands/*` remains blocked)
- `POST /api/v1/tasks/{taskId}/goals` (P3 goal revision; `GET` is blocked)
- `POST /api/v1/tasks/{taskId}/takeover` (P6 explicit same-node or cross-node
  run takeover used by the Run takeover card; `GET`/`PUT` and extra segments
  are blocked, and only the strict optional `targetNodeId` field is accepted
  for cross-node; node-only bundle upload/download routes are not exposed)
- `POST /api/v1/goals/compile` (stateless, user-only GoalCompiler candidate
  helper used by the P3 revision panel; `GET`/`PUT` and extra segments are
  blocked; node headers/tokens are rejected by the coordinator; no task-id
  prefix variant; optional `Idempotency-Key` is ignored)
- `GET /api/v1/scenario-packs` and `GET /api/v1/scenario-packs/{packId}`
  (read-only, user-only Scenario Pack catalog used by the create-task template
  selector; list returns full packs ordered by id, detail returns the full pack
  directly; `POST`/`PUT`/`DELETE`, extra segments and encoded traversal are
  blocked; trusted headers are forwarded and browser node headers stripped;
  no task/project/device scope is required)
- `GET /api/v1/approvals/{approvalId}`
- `POST /api/v1/approvals/{approvalId}/decisions`
- `GET /api/v1/sops` and `GET /api/v1/sops/{sopId}/versions/{version}`
  (Stage 2 read-only SOP catalog/definition; user-only; node markers/tokens
  rejected by the coordinator; exact coordinator ID shapes
  `sopId ^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$`,
  `version ^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$`; no query string; `POST`/`PUT`/
  `PATCH`/`DELETE`, extra segments, trailing slashes, percent-encoding and
  traversal are blocked by the web proxy)
- `GET /api/v1/tasks/{taskId}/sop` (Q9 read-only SOP projection used by the
  workspace **SOP progress** panel; `runId` is the only allowed query key,
  single occurrence; GET only; safe task IDs `^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$`;
  unknown/duplicate/blank query keys are rejected at the proxy; allowed-key
  values are forwarded so malformed `runId` gets the coordinator's
  `400 INVALID_REQUEST`)
- `GET /api/v1/tasks/{taskId}/evidence-bundles` (Q10 read-only evidence bundles
  used by the workspace **Evidence & acceptance** panel; `runId` and `limit`
  are the only allowed query keys, single occurrence; GET only; safe task IDs
  as above; coordinator enforces `limit` default 10 / 1..20; unknown/duplicate
  query keys and encoded paths are blocked by the proxy)

Blocked: `/api/v1/nodes/*`, `/api/v1/commands/*`, `/api/v1/runs/*` (including
E3 `POST /api/v1/runs/{runId}/context-manifests`),
`/api/v1/pairings*`, `/api/v1/devices*`, `GET`/`PUT /api/v1/tasks/{taskId}/goals`
and `GET`/`PUT /api/v1/tasks/{taskId}/takeover`,
`GET`/`PUT /api/v1/goals/compile`, writes/extra-segment
`/api/v1/scenario-packs*` paths, all non-GET methods on `/api/v1/sops*`,
`/api/v1/tasks/{taskId}/sop` and `/api/v1/tasks/{taskId}/evidence-bundles`, and
unknown routes. Node routes remain blocked even though Q9/Q10 accept
node-marked callers internally; the edge/web expose user GETs only. Dev mode
keeps the previous unrestricted `/api/*`
passthrough for local tooling and tests.

### Health and identity endpoints

- `GET /healthz` — local liveness probe for the web container; no identity
  required; returns `{"status":"ok","identityMode":"..."}`. Use this for
  compose/container healthchecks. `/api/v1/health` goes to the coordinator and
  requires identity in trusted mode.
- `GET /identity` — same-origin browser configuration endpoint (`no-store`). In
  dev mode it reports `mode: "dev"` and keeps the actor field editable. In
  trusted mode it returns the trusted subject and projects when present, or
  `401 UNAUTHENTICATED` with `mode: "trusted-header"` when the subject header is
  missing; ambiguous project claims return `400 INVALID_PROJECT_CLAIMS` with the
  authenticated actor and `projects: []`. The browser locks the Actor field,
  displays the authenticated subject (for example `Signed in as actor:U7
  (trusted header X-Authenticated-Subject)`), the project membership indicator
  and the roles/approver indicator (`Roles: approver · Approver: yes (approver
  role)`, project-role variants, or `no role grant (coordinator allowlist may
  authorize)`). It returns `roles` (display-only, permissive) and `rolesHeader`;
  dev mode reports `roles: []`, `rolesHeader: null`. A `400 INVALID_ROLES` from
  role-header ambiguity is not returned by `/identity` (roles display falls
  back to `[]`), while `/api/*` rejects duplicate/control-character roles lines
  with `400 INVALID_ROLES`; malformed role tokens are forwarded for the
  coordinator to reject.

## Included

- authorized node directory lookup
- task list for the project/actor with one-click task opening and a
  `Review approval` shortcut when a decision is waiting
- **Approver queue**: authorized approvers (trusted roles or
  `AC_APPROVER_SUBJECTS`) can load own tasks plus maker-checker tasks in their
  approver projects via `Load tasks` (auto queue for role approvers) or the
  explicit `Load approver queue` button, with pending approval discovery and
  A3 decisions working through the existing task/approval routes
- **Management overview** (read-only): a new card loads
  `GET /api/v1/projects/{projectId}/overview` for the current Project input,
  renders task/approval/decision/wait/node/control/notification/evidence/audit
  metrics with safe bounded text, and shows the actor's actionable pending
  approval queue (oldest first, limit 20, queueTruncated/projectPendingApprovals)
  with Review/Open loading the task and pinned approval through the existing
  flow (never auto-deciding); Refresh, project-change reload, silent 2s
  auto-refresh while visible (hidden-tab skip/no log spam), and 401/403/404/
  legacy/network/malformed/empty/stale states with access guidance
- current phase badge and pending approval count on every task row, plus a
  task-list summary of tasks awaiting approval and the task goal version, and a
  `maker-checker` policy badge on maker-checker rows
- task creation from an editable Goal JSON; the `clientTaskId` rotates to a
  fresh unique value after every successful create so the next
  `Idempotency-Key` is new and a second task can be created immediately without
  a `KEY_REUSED` conflict. The form stays editable, and `New client task id`
  rotates the value manually.
- **Scenario template** selector in the create-task form: loads full Scenario
  Packs from the read-only catalog (default `Custom / none`), previews risk/
  tags/description/requirement/acceptance note, prefills the Goal JSON editor
  from `goalTemplate` on explicit selection with `instructionRef` set to the
  pack's `defaultInstruction` requirement text (other template fields
  preserved; safe even if the template carries a `scenario:` ref) while
  preserving/restoring the custom draft when returning to `Custom / none`;
  selected packs add
  `scenarioPackId`/`scenarioPackVersion` plus a target-specific idempotency key
  to task creation, and task detail/list show an advisory `Scenario: name@version`
  origin badge mapped from Q1 `scenarioPack`/list fields and the loaded catalog
- **Maker-checker policy** on task creation: the scenario detail shows
  `maker-checker: required/off` and `approvals required: N` from the pack's
  `approvalPolicy`; for custom tasks, `Require maker-checker approval (different
  approver must decide)` adds `approvalPolicy: {makerChecker: true}` and the
  `ui-task:<clientTaskId>:maker-checker:required` key, while the
  **Required approvals** selector (1–5, default 1, shown only when maker-checker
  is checked) adds `requiredApprovals: N` and the
  `ui-task:<clientTaskId>:maker-checker:required:approvals:<N>` key for N > 1
  (toggling re-keys; N=1 keeps the existing body/key; off keeps the plain custom
  key and omitted policy). Scenario selections never send an override; the pack
  policy/quorum is automatic.
- **Maker-checker approval governance** in the Task card/approval card:
  `maker-checker required` badge from Q1 `approvalPolicy.makerChecker`,
  who-may-decide note, creator self-approval blocking (disabled A1/A2 buttons
  with the exact `Maker-checker required: another approver must decide; creator
  cannot self-approve.` message), second-actor/approver decisions, and inline
  mapping for `SELF_APPROVAL_FORBIDDEN`, `APPROVER_NOT_AUTHORIZED` and
  `FORBIDDEN` with task/list refresh
- **Quorum approval governance**: `requiredApprovals` 1–5 from Q1
  `approvalPolicy`/list `requiredApprovals`; task detail/list badges upgrade to
  `maker-checker ×N` for N>1 (N=1 remains `maker-checker required` /
  `maker-checker`); approval card shows `N approvals required · x recorded ·
  remaining remaining`, the recorded decisions list (`actor · choice ·
  decidedAt`), and disables A1/A2 (including veto choices) for a non-creator
  actor already present in `approval.decisions` with the exact `You already
  recorded a decision for this approval; waiting for additional approvers.`
  message; partial positive A3 (`approvalState: "PENDING"`, no commandId) is a
  success with a status notice, automatic task+approval refresh and updated
  `expectedApprovalRev`, while final/veto/N=1 keep the existing `DECIDED`
  transition; `APPROVAL_ALREADY_DECIDED` (409) maps to the same clear message
  and refreshes; veto choices remain enabled for an eligible actor and finalize
  immediately; overview shows `Partially approved`, `Decision records` and
  queue quorum badges/counts
- **GitHub issue origin display (read-only)**: Q1/Q2/Q8 `issueOrigin` from the
  coordinator GitHub intake renders safely as task-detail
  `GitHub issue <repo>#<n> · <title>` link, list `GitHub #<n>` badge, approval
  `Source: GitHub issue <repo>#<n>` and overview queue origin badge, plus the
  overview `Issues linked` (`tasks.issueLinked`) metric. Links are only emitted
  for the exact constructed `https://github.com/<repo>/issues/<n>` (safe repo,
  positive integer, `target="_blank" rel="noopener noreferrer"`); anything else
  renders as plain bounded text. Legacy/non-issue tasks show nothing; the web
  client has no webhook route, HMAC/credential handling or issue write actions.
- **OIDC group-to-roles mapping (trusted mode)**: `AC_WEB_GROUP_ROLE_PREFIX`
  (default `role:`) partitions OIDC groups carried in the trusted
  project-claims header — `role:<role>` groups become role tokens and are never
  projects; remaining tokens are filtered project claims; role-only groups
  forward whitespace claims (fail closed) and `/identity` reports
  `projects`/`roles`/`rolesSource`/`groupRolePrefix`. Direct roles header stays
  authoritative; group roles are forwarded only when no direct header exists
  (preserving `AC_APPROVER_SUBJECTS` fallback when neither is present);
  invalid/empty role suffixes return `400 INVALID_ROLES`; group-derived
  `role:P9:approver`/`role:approver` drive maker-checker/quorum approval
  without `AC_APPROVER_SUBJECTS`.
- **Stage 1A product console**: no-build ES-module console in `clients/web/console/`
  over the legacy bridge — light/dark design tokens, zh/en i18n (plus
  `?lang=`/`?theme=`/`?view=`/`?project=` screenshot overrides), sidebar/topbar/
  mobile bottom nav, grouped task list with human-readable title fallback and
  bounded detail cache, **Needs you** from the server actionable overview queue,
  read-only Overview/Nodes/Settings/Advanced, workspace with embedded legacy
  cards (unchanged IDs/text) and `?legacy=1` full fallback, single 5s
  auto-refresh scheduler, and limited versioned storage only in
  `console/core/prefs.js`.
- **Stage 1B natural-language create wizard**: 4-step console wizard
  (`?view=create` / New task) — describe (≤8000 chars, examples, scenario
  templates, debounced 700ms compile + manual "Compile requirement", direct
  `POST /api/v1/goals/compile`, compiler-failure fallback), confirm
  (allow/deny/requirements/acceptance groups with source quote/EXPLICIT/
  IMPLIED/confidence/rationale, inline add/edit/delete, unresolved question
  cards, deterministic preflight blocking conflicts/unsafe or out-of-scope
  paths/duplicates/missing acceptance/unknown strict fields, recompile with
  edited baseGoal), execution (server-compatible node cards from P1 nodes +
  `?harness=&requiredMode=`, read-only scenario policy or custom maker-checker
  + 1–5 approvals), and review/create (human-readable summary, explicit
  confirmation gate, idempotency key matrix, KEY_REUSED/400/403/network
  retention and repair, clientTaskId rotation, collapsed Advanced Goal JSON
  import/export). Lossless Goal model; scenario prefill; draft persisted only
  via `prefs.js`; no auto-create and no Goal JSON required on the main path.
- **Stage 3B native controls:** P3 Goal revision (`#consoleGoalRevision`: structured
  clause/ref editor + GoalCompiler NL candidate + version diff + JSON drawer +
  preflight + legacy body/key parity + draft/stale guards), P4 controls
  (`#consoleControls`: stop/cancel/replan eligibility + explicit confirmation +
  editable reasons + busy/queued/APPLIED receipt honesty + STOPPING degraded
  retry), steer (`#consoleSteer`: soft-guidance textarea, gating, attempt/key
  parity, receipt honesty), and P6 takeover (`#consoleTakeover`: same/cross-node
  target + confirm checkbox + latestTakeover progress). Native default now
  **retires all legacy control cards** (`#goalRevisionCard`, `#taskControlCard`,
  `#steerCard`, `#takeoverCard` + `#consoleLegacyControls` wrapper hidden);
  `#consoleLegacyCardsToggle` and `?legacy=1` remain the explicit fallback.
- **Stage 3A native task workbench:** the default workspace is now a native
  console workbench using only existing APIs — `#consoleWorkbenchOverview`
  (task/phase/goal/run/epoch/node/scenario/issue/creator/updated + deterministic
  advisory "where now / waiting for / next step" derived from Q9 + approvals +
  Q10, blocked reason, P5 Hold with no optimistic state, compact handoff
  summary), `#consoleApprovals` (business kind labels, quorum/expiry/
  executable/self/already-decided warnings, native approval detail + bounded
  advisory preview, **server-provided choices only**, decision parity with
  legacy bodies/idempotency keys, in-flight guard, no optimistic state),
  `#consoleActivity` (Q2 outbox envelopes only), `#consoleContextAudit` (Q6
  summary rows only), and `#consoleHandoff` (advisory prior-run summary).
  Migrated legacy read/approval/Q6/handoff/log cards are hidden by CSS in
  native mode while staying intact in the DOM; P3/P4/P6/steer remain visible
  under the labeled `#consoleLegacyControls` "Legacy controls (Stage 3B
  migration)" area; `#consoleLegacyCardsToggle` reveals legacy cards as an
  explicit fallback and `?legacy=1` remains the full legacy console.
- **Stage 2 read-only SOP + evidence**: workspace panels above the legacy cards
  consume Q9 (`GET /api/v1/tasks/{id}/sop`) and Q10
  (`GET /api/v1/tasks/{id}/evidence-bundles`) with truthful Profile A states
  (UNVERIFIED/NOT_OBSERVABLE never PASS, no hardcoded stages/percentages/ETAs),
  advisory non-interactive `allowedActions`, explicit legacy/unsupported
  degrade copy, latest-bundle assertions grouped PASS/FAIL/UNKNOWN with bounded
  expected/actual, empty/error/stale/retry states, and read-only guarantees; the
  task list uses `TaskSummary.instructionPreview` and
  `pendingApprovalCount` to remove per-row detail fan-out (N+1) while keeping
  cursor/ordering and legacy rows unchanged.
- **Stage 1 review fixes**: multiline natural-language requirements (newlines
  and tabs allowed; CRLF normalized; other C0 rejected with a distinct error),
  task/approval context isolation across Review/Back/Done/New-task navigation
  with bridge failure reporting and actionable workspace error/retry/invalid
  deep-link states, focus/scroll-preserving auto-refresh (volatile signature
  fields excluded, unchanged approval card/rows/alerts kept, countdowns ticked
  in place), honest restored-draft state (unverified + recompile gate before
  create), wizard focus management (`tabindex="-1"` panels/headings/errors),
  plus P2 fixes: hidden-element handling, direct stepper node loading, UTC
  Created/Updated labels, URL parameter allowlist, legacy light-surface label,
  safe Goal extension fields in drafts and actor/project overview reload.
- task inspector with optional 2-second auto refresh that updates the task
  detail, the task list and the open approval together, keeping automatic
  approval discovery
- pending CORRECTION/FINAL approval alert, highlighted task/approval rows and
  an auto-opened approval card with the decision buttons
- **Approval deep links and copy-link UX**: `/?task=<taskId>&approval=<approvalId>`
  (optional `project`) is safely parsed/validated on load, prefilled, and the
  task plus pinned approval are loaded (no auto-decisions/auto-creates, no auth
  bypass, maker-checker gating intact); `Copy approval link` and `Copy task
  link` build encoded origin+pathname links with clipboard API, legacy
  `execCommand` and manual fallback plus inline status
- manual policy hold before opening a correction approval
- approval read and A3 decision buttons
- read-only **workspace preview** inside the approval card for A1 CORRECTION and
  A2 FINAL approvals: advisory-only summary/digest, file rows, warnings and
  collapsed, escaped diff excerpts from `approval.boundFacts.preview`
- **Revise goal (P3)** editor for `HOLDING` / `WAITING_DECISION` tasks,
  prefilled from the current goal and opened after A3 `REPLAN` /
  `REQUEST_REVISION`; shows goal version/revision state and handles
  `REV_CONFLICT` / `GOAL_VERSION_CONFLICT` clearly
- **Goal compiler (candidate)** helper inside the P3 revision panel: calls
  `POST /api/v1/goals/compile` with the requirement (and current Goal JSON as
  `baseGoal` when valid), safely renders candidate clauses (explicit/implied
  badges, confidence, conditions, spans/quotes, rationale), unresolved
  questions, warnings and policy/requires-confirmation banners, and offers
  explicit **Load suggested draft into P3 editor** / **Apply selected
  ALLOW/DENY clauses** actions that only fill `#reviseGoal` for review (never
  auto-submit P3); unresolved questions warn but do not block drafting
- **Task control (P4)** card with phase-gated `Request stop`, `Cancel run` and
  `Replan` actions, confirmation prompts, and clear `STOPPING`, `CANCELLED`,
  `BLOCKED`, and `UNSUPPORTED`/degraded outcome display backed by
  `latestControlCommand`, plus manual `Retry stop`/`Retry cancel` for degraded
  `STOPPING` with fresh retry commands and replay-safe retry keys
- **Steer active turn (soft)** control for `PREPARING`/`CORRECTING`/`RUNNING`
  with a 4000-character instruction, local validation, replay-safe steer
  idempotency keys, non-optimistic `PENDING` → `APPLIED`/`REJECTED` (F10
  stale)/`UNSUPPORTED` status from `latestControlCommand` + task refresh, and
  explicit soft-guidance/hard-boundary messaging; stop/cancel remain available
  while a steer is in flight
- **Run takeover (same node or cross-node)** action in the Task control area for `HOLDING` /
  `WAITING_DECISION` / `AWAITING_ACCEPTANCE` with an explicit checkbox + reason
  confirmation, target-node picker (default **Same node — fork workspace**;
  other online project nodes for cross-node bundle transfer, current node
  excluded, online/lastSeen shown, offline nodes disabled), adaptive same-node
  fork vs cross-node bundle-relay confirmation, replay-safe `ui-takeover:*`
  idempotency (target included for cross-node), non-optimistic `QUEUED`
  outcome (not done/cancelled/approved), Q1 `latestTakeover` progress
  (`EXPORT_PENDING` → `READY` → `CLAIMED` / `FAILED`+`BLOCKED`) with bounded
  metadata-only rendering, approval-supersede/refresh handling, and error
  mapping for
  `REV_CONFLICT`/`RUN_CONFLICT`/`EPOCH_STALE`/`INVALID_TASK_STATE`/`FORBIDDEN`/
  `UNAUTHENTICATED`/`KEY_REUSED`/`NO_ACTIVE_RUN`/`NO_NODE_TARGET`/
  `TARGET_NODE_UNAVAILABLE`
- read-only **Run handoff (advisory)** card from Q1 `latestHandoff`: prior/new
  run/epoch/goalVersion, prior workspace/bundle/assertion summary, prior
  approval choices/states, manifest count/digests, instruction refs, unresolved
  effects, digest/createdAt and truncation notices, with bounded textContent
  rendering and no raw `boundFacts`/manifests/secrets
- read-only **Context manifest audit (Q6)** card that loads Q6 pages for the
  current task, shows newest-first summary metadata (digests, token estimate,
  renderer, evidence counts, timestamps) with bounded pagination and
  `Load more records`, and never renders raw manifest evidence or credentials
- same-origin `/api` proxy to the coordinator, with dev and trusted identity
  modes and optional trusted project-claims forwarding
- trusted-mode project membership indicator (`Projects: P9, P10` / `none
  claimed`) with a project input that remains editable for filtering only
- trusted-mode roles/approver indicator (`Roles: approver · Approver: yes
  (approver role)`, project-role match/mismatch, no-role-grant hint)
- installable PWA shell (manifest, icons, offline shell service worker)
- responsive layout for narrow screens

## Scenario Packs and task origin

The create-task form integrates the read-only **Scenario Pack** catalog from the
coordinator (`GET /api/v1/scenario-packs` and
`GET /api/v1/scenario-packs/{packId}`) as a starting point for goal drafting and
as a task-origin record. Scenario packs are static, advisory templates — never
permissions, approvals or executable instructions — and the user's task goal
remains authoritative.

- **Catalog contract.** The list returns
  `{schemaVersion: "1", packs: [fullPack, ...]}` ordered by `id`
  (`controlled-fix`, `frontend-change`, `read-only-query` built-ins; bounded
  ≤128KB). Detail returns the full pack object directly, or `404 NOT_FOUND`.
  Each pack carries `schemaVersion`, `id`, `version`, `name`, `description`,
  `riskLevel` (`LOW`/`MEDIUM`/`HIGH`), `tags`, `defaultInstruction`,
  `goalTemplate` (complete P3 Goal shape), `approvalPolicy`
  (`correction`/`final` required, `makerChecker` bool and `requiredApprovals`
  int 1..5; the latter two drive task approval policy/quorum), `acceptanceNote`
  and
  `templateDigest` (`sha256:` over the canonical goal template). The routes are
  user-authenticated (`401 UNAUTHENTICATED` without identity), reject node
  headers/tokens with `403 NODE_FORBIDDEN`, are GET-only (`405
  METHOD_NOT_ALLOWED` for writes), and are stateless (no task/approval/DB
  writes). The web proxy and Caddy edge expose only GET list/detail; writes,
  extra segments and encoded segments are blocked; trusted subject/project
  headers are forwarded and browser node headers are stripped. The coordinator
  `GET /v1/health` body remains `{"status":"ok"}` by default (optional
  `scenarioPacks` details are not used by the browser). Built-in packs align
  `goalTemplate.instructionRef` with the human-readable `defaultInstruction`
  (node P0 treats `instructionRef` as authoritative instruction text), and
  `templateDigest` is computed over the canonical `goalTemplate` as served.
  Built-ins are `controlled-fix` (HIGH, maker-checker, requiredApprovals 1),
  `dual-approval` (HIGH, maker-checker, requiredApprovals 2, allow
  `web/index.html`, deny `ac/store.py`, AC01), `frontend-change` (MEDIUM,
  maker-checker off, 1) and `read-only-query` (LOW, off, 1); the catalog is
  ordered by id.
- **Selector and prefill.** The create-task card shows a **Scenario template**
  selector (default `Custom / none`) with `Refresh templates`. On load it
  fetches the catalog, shows `N scenario template(s) loaded`, and options like
  `<name> (<id>@<version>, risk <LEVEL>)`; the selected pack detail shows risk/
  name/id@version/tags badges, description, `Requirement: <defaultInstruction>`,
  `Acceptance note`, approval-policy metadata (`correction`, `final`,
  `maker-checker: required/off` and `approvals required: N`) and an explicit note that the
  template is a starting point to review/edit, not permission or approval, and
  nothing is submitted until **Create task** is clicked. The detail shows
  `maker-checker: required/off` and `approvals required: N` from the pack
  policy, and selecting a pack reflects that policy in the disabled custom
  maker-checker checkbox and disabled **Required approvals** selector (hidden
  when the pack does not use maker-checker); no
  `approvalPolicy` override is sent, so the pack policy/quorum applies
  automatically to created tasks (`dual-approval` required ×2; `controlled-fix`
  required ×1; `frontend-change`/`read-only-query` off). Selecting
  a pack prefills the Goal JSON editor with the pack requirement as the authoritative
  `instructionRef`: `instructionRef` is set to `defaultInstruction` (the
  human-readable requirement text) while every other `goalTemplate` field
  (allow/deny clauses, acceptanceRefs, sourceRefs and any other template fields)
  is preserved verbatim. This keeps the draft safe for node P0 even when an
  older/custom pack's `goalTemplate.instructionRef` differs or is a
  `scenario:<id>@<version>:instruction` ref; for coordinator built-ins where the
  two already match, the result is identical to the template. The selected
  pack's `templateDigest` and origin still come from the pack's canonical
  `goalTemplate` (the editor override does not rewrite the pack digest or
  origin). No node/harness/SOP defaults come from packs.
- **Custom draft preservation.** The form never overwrites the Goal JSON on
  load/refresh. Edits made while `Custom / none` is selected are snapshotted;
  selecting a pack snapshots the current custom draft before prefilling; returning
  to `Custom / none` restores that custom snapshot (or keeps the current goal if
  no snapshot exists). Changing from one pack to another is an explicit
  selection change and prefills the newly selected template. `Refresh templates`
  preserves the selected pack and the current Goal JSON draft while updating
  option/detail metadata; if the selected pack disappeared from the catalog the
  selection resets to `Custom / none` with a warning while the Goal JSON is kept.
  Catalog load errors (401/403/404/legacy/network/malformed) show an inline
  notice with an allowlist/legacy hint and leave `Custom / none` usable; the
  notice clears on a successful refresh.
- **Create-task request and origin.** Creating without a pack is unchanged
  (`ui-task:<clientTaskId>` key, no scenario fields). Creating with a selected
  pack adds `scenarioPackId` and `scenarioPackVersion` to the normal P2 body and
  sends no `approvalPolicy` override (the pack's `makerChecker` policy applies
  automatically), and
  uses `ui-task:<clientTaskId>:<packId>:<packVersion>` as the deterministic
  idempotency key, so retrying the same form replays safely while changing the
  pack/version yields a new key. The server validates origin fields: unknown
  pack → `404 NOT_FOUND`; mismatched version → `409
  SCENARIO_PACK_VERSION_MISMATCH` (message names the current version); version
  without id / blank / overlong / non-string → `400 INVALID_REQUEST`; origin
  fields and the resolved version participate in the create digest (same key +
  changed pack/version/goal → `409 KEY_REUSED`). Errors are shown inline in the
  create card (`#createTaskAlert`) and Activity log while preserving the Goal
  JSON, selected template, clientTaskId and form (no rotation on failure); a
  mismatch or unknown-pack 404 triggers a catalog refresh, updates the selected
  pack version for mismatch, or resets selection to `Custom / none` for a
  missing pack while keeping the Goal JSON. A retry after a 400/network error
  reuses the same key; after success `clientTaskId` rotates as before and the
  create response shape is unchanged. Packs never force the stored goal to
  match the template: the user-edited Goal JSON is what is created, while the
  pack is recorded as advisory origin.
- **Origin display.** Q1 task detail adds
  `scenarioPack: {id, version, name, riskLevel, templateDigest} | null` (snapshot
  stored at creation; persists unchanged through P3 goal revisions, takeover/
  handoff and terminal states). The Task card shows an advisory
  `Scenario: <name>@<version>` badge (risk-colored; HIGH warning, MEDIUM
  pending, LOW muted; title/aria notes advisory origin and no permission/
  constraint) when present and hides it when null/missing. Task-list items carry
  nullable `scenarioPackId`/`scenarioPackVersion` only; the list renders a
  bounded `Scenario: <name>@<version>` badge by mapping the id to the loaded
  catalog (falling back to `<id>@<version>` muted when the catalog has no match),
  and re-renders after catalog refresh. All catalog/origin text is rendered with
  `textContent` only; XSS-like names/descriptions/tags are literal text, and long
  text is bounded.

Limits: scenario packs are static advisory templates, not prompts or executable
policy; selecting one only pre-fills the editor and sets origin metadata, and
the browser never auto-creates a task or auto-submits a goal. The server does
not enforce template fidelity, and P3/task/guard/approval semantics are
unchanged. The list exposes no name/risk per task-list item, so list badges use
the loaded catalog (or the id/version fallback) and update only after the
catalog loads/refreshes. Custom packs configured server-side (`AC_SCENARIO_PACKS_DIR`)
appear automatically when valid; malformed catalog entries are ignored with a
notice. Selection prefill on a pack change can replace an unsaved custom draft
only after the custom snapshot was taken; returning to `Custom / none` restores
that snapshot, and template refresh never overwrites the editor. On pack
selection the editor `instructionRef` is always the pack's `defaultInstruction`
(falling back to `goalTemplate.instructionRef` only when no requirement text
exists), even if the served template carries a different or `scenario:` ref;
this keeps node P0's authoritative instruction text human-readable while
origin/`templateDigest` remain the pack's. There is no
browser-side pack creation/editing, per-user pack filtering, or local
persistence of catalog/selection beyond the current page memory. The web/Caddy
allowlist must keep only GET list/detail exposed; writes and node-only routes
remain blocked.

## Approval flow in the browser

1. Create a task, open an existing one from the task list, or follow an
   approval notification deep link (`/?task=<taskId>&approval=<approvalId>`;
   see **Approval deep links and copy-link UX** below) to prefill and load the
   task and linked approval.
2. Enable `Auto refresh`. The client polls the current task, the task list and
   the open approval every 2 seconds. Successful polls do not write to the
   Activity log; only state changes (a newly discovered pending approval, a
   manual action or a changed error) do.
3. When a node opens a CORRECTION approval, the next refresh discovers it, fills
   the Approval id field, renders the decision buttons and shows an alert in the
   Task card. The task list marks that row `Action needed: 1 pending CORRECTION`.
   If the approval carries `boundFacts.preview` (A1), the read-only advisory
   workspace preview described below renders under the approval card; a FINAL
   acceptance approval (A2) does the same.
4. Decide the approval; the task, list and approval card refresh automatically.
   When the task waits on a FINAL acceptance decision the same alert and badges
   show `pending FINAL`. For maker-checker tasks the card first shows the
   who-may-decide note; the task creator cannot self-approve (buttons disabled
   with the exact maker-checker message) and a different authorized approver
   decides, with `SELF_APPROVAL_FORBIDDEN`/`APPROVER_NOT_AUTHORIZED` mapped
   inline; see **Maker-checker approvals and approver roles** below.
5. If the CORRECTION choice was `REPLAN` or `REQUEST_REVISION`, the task stays
   in `WAITING_DECISION` and the **Revise goal (P3)** panel is shown with the
   current full Goal JSON, a suggested reason, current `parentGoalVersion` and
   `expectedTaskRev`. Edit and submit it to queue a new run; see below. A P4
   `Replan` from the Task control card also leaves the task in
   `WAITING_DECISION` for the same P3 step.
6. Manual task/approval id entry remains available as a fallback: type an id and
   click `Load` (for example an approval id from the node's A1-Open/E2
   response).

## Maker-checker approvals and approver roles

Round 2 adds an enterprise approval-governance policy: a task can require that
a **different authorized approver** decides its CORRECTION (A1) / FINAL (A2)
approvals. The policy is advisory to the browser and enforced by the
coordinator A3 endpoint; the web client renders the policy, blocks obvious
creator self-approval in the UI, maps authorization errors and exposes the
approver queue.

- **Policy on creation.** Scenario packs expose
  `approvalPolicy: {correction: "required", final: "required", makerChecker:
  bool}`; the scenario detail shows `maker-checker: required/off` (built-ins:
  `controlled-fix` required; `frontend-change` and `read-only-query` off).
  Selecting a scenario disables the custom checkbox, reflects the pack policy,
  sends **no** `approvalPolicy` override and keeps the existing
  `ui-task:<clientTaskId>:<packId>:<packVersion>` key.
- **Custom policy checkbox.** For `Custom / none` the create form shows
  `Require maker-checker approval (different approver must decide)` (default
  off). When on, the create body adds `approvalPolicy: {makerChecker: true}` and
  the idempotency key becomes
  `ui-task:<clientTaskId>:maker-checker:required`. When off, the custom body
  omits `approvalPolicy` and keeps `ui-task:<clientTaskId>`. Toggling the
  checkbox changes the key; retrying the same form replays the same key/body.
  The checkbox state is kept separately from scenario policy, so switching to a
  pack and back to Custom restores it. The final `clientTaskId` rotation and
  create-response handling are unchanged. Coordinator validation: unknown
  keys/non-boolean/missing-shape `approvalPolicy` → `400 INVALID_REQUEST`;
  scenario + conflicting override → `409 APPROVAL_POLICY_CONFLICT` (mapped
  inline with form preservation); matching override is accepted by the
  coordinator but never sent by the web client.
- **Task fields and badges.** Q1 always carries
  `approvalPolicy: {correction, final, makerChecker}`; task-list items carry
  `makerCheckerRequired: bool`. The Task status line shows a
  `maker-checker required` badge (from Q1 `approvalPolicy.makerChecker`) and
  task-list rows show a `maker-checker` badge from `makerCheckerRequired`,
  with row datasets for tests. Older tasks without policy fields default to
  off and render no badge/note. The policy snapshot persists through task
  refresh, P3, takeover/handoff and terminal states (coordinator-owned; the
  browser never edits it).
- **Approval card gating.** When the loaded task's policy requires
  maker-checker (the approval card matches the loaded task or the loaded
  task-list row), the card shows a governance note with the task creator,
  current actor and who may decide:
  - `actor == task.creator` → all A1/A2 decision buttons are disabled (even if
    the actor holds an approver role), the note shows
    `Maker-checker required: another approver must decide; creator cannot
    self-approve.` and a detail line explains the creator/current actor; a
    programmatic click sends no A3 request and shows the same message in
    `#approvalDecisionAlert` (`SELF_APPROVAL_FORBIDDEN`). Refresh, audit,
    events and auto-refresh remain available.
  - `actor != task.creator` → decision buttons remain enabled (subject to the
    existing `state`/`executable` gating); the note names the current actor,
    creator and says approver authorization is coordinator-enforced. In dev
    mode changing the Actor field immediately re-gates the open approval card
    without a reload; the second actor can decide. In trusted mode the actor is
    locked to the verified subject.
  - Non-maker tasks keep the existing creator-only UI/API behavior: no
    governance note, normal button gating, and the same A3 payload/idempotency
    key (`ui-decision:<approvalId>:<choice>:<approvalRev>:<taskRev>`) and
    decision fields (`choice`, `expectedTaskRev`, `expectedApprovalRev`,
    `boundDigest`).
- **A3 error mapping.** `#approvalDecisionAlert` (and the Activity log, which
  retains the original `Decision failed: HTTP ...` line) maps:
  - `403 SELF_APPROVAL_FORBIDDEN` →
    `Maker-checker required: another approver must decide; creator cannot
    self-approve.`
  - `403 APPROVER_NOT_AUTHORIZED` → `You are not an authorized approver for
    this task's project.`
  - `403 FORBIDDEN` → `Decision forbidden (FORBIDDEN): <coordinator message>`
    (the existing non-maker/other-subject message is preserved).
  - `409`/stale/conflict codes (`REV_CONFLICT`, `APPROVAL_STALE`,
    `BOUND_DIGEST_MISMATCH`, `APPROVAL_FINAL`, `EXPIRED`) and `404 NOT_FOUND`
    show a clear conflict/not-found message, refresh the task, approval and
    task list, and keep the alert visible for review/retry; `400` and `401` are
    shown without a refresh. Every 403 governance error also refreshes
    task/list/approval to reconcile stale policy/creator/state. Payloads and
    idempotency keys are unchanged across retries.
- **Approver queue.** Authorized approvers see own tasks plus maker-checker
  tasks in their approver projects; non-approvers keep own-only results. The
  browser uses only existing routes (`GET /tasks`, `GET /tasks/{id}`,
  `GET /approvals/{id}`, `POST /approvals/{id}/decisions`):
  - Role-based approvers (trusted `X-Authenticated-Roles` containing
    `approver` or `<project>:approver`) automatically load the queue on
    startup: `GET /api/v1/tasks?limit=50` with **no** `creator` and **no**
    `projectId` filter, so all own and approver-project maker-checker tasks are
    visible. The task-list summary is prefixed `Approver queue:`.
  - `Load tasks` switches to the normal own-task query
    (`projectId` + `creator=<actor>`, `limit=50`); auto-refresh preserves the
    active mode.
  - `Load approver queue` is always available for env-allowlist approvers whose
    roles are not visible to the UI/`/identity`; it queries
    `GET /api/v1/tasks?limit=50` without creator/project filters. The
    coordinator decides which maker-checker tasks (if any) are returned.
  - Rows show `maker-checker`, the creator (`by <creator>`) for other creators'
    tasks, pending approval badges and `Review approval`. Clicking it loads the
    task/approval normally; pending discovery and A3 decisions work for the
    approver. Approver authority (read/list/events/Q6 and A3) is enforced by the
    coordinator; approvers still cannot P3/P4/hold/takeover someone else's
    task (F25 unchanged).
- **Roles display.** `/identity` exposes `rolesHeader` and parsed `roles`; the
  top bar shows the trusted roles and an approver state derived from them
  (`approver` or claimed `<project>:approver`). Absence of a role grant does not
  disprove an `AC_APPROVER_SUBJECTS` allowlist grant, so the UI labels that case
  `no role grant (coordinator allowlist may authorize)`; the UI never disables
  a non-creator's decision buttons based on roles. Identity subject/project/
  spoof handling and the API allowlist are unchanged; roles-only requests still
  return `401`, and `X-Authenticated-Roles` is forwarded only in trusted mode
  under the configured header. Caddy/deploy wiring (stripping/injecting the
  roles header and composing env) is owned by the ops stream and must align the
  web/coordinator roles header names.

Limits: the maker-checker policy is fixed at task creation (no browser UI to
edit it afterwards), and the browser only gates the obvious
`actor == creator` case; for non-creators the coordinator is authoritative and
`APPROVER_NOT_AUTHORIZED`/`SELF_APPROVAL_FORBIDDEN` are handled from A3. The
approver queue relies on the coordinator's trusted-mode list semantics (own +
maker-checker in approver projects); the client cannot see the server-side
`AC_APPROVER_SUBJECTS` allowlist, which is why the explicit queue button exists.
Direct approval-id loading without a loaded task/list row has no task context
to gate locally (the API still enforces the policy); opening approvals via task
load/list discovery is fully gated. Dev mode is not a security boundary: any
non-creator actor can decide maker-checker tasks locally (creator self-approval
and non-maker creator-only checks still apply). Roles are display-only in the
browser; only the coordinator decides authority, and mixed OIDC groups must be
mapped/filtered by the edge into roles-only tokens before reaching the web
proxy. The roles header does not add new API routes or change existing
allowlist/health behavior.

## Quorum approvals (requiredApprovals) and decision progress

Round 5 extends maker-checker approvals with a multi-approver quorum: a task
created with `approvalPolicy: {makerChecker: true, requiredApprovals: N}`
(1..5) needs **N distinct authorized non-creator approvers** to record the
positive choice (`CORRECTION → CORRECT`, `FINAL → ACCEPT`) before the approval
finalizes. Any other choice (`REPLAN`, `REQUEST_REVISION`, `CANCEL`, `RETURN`)
is an immediate single-approver **veto** that finalizes with that choice. N=1
and non-maker tasks keep the existing behavior. The policy is enforced by the
coordinator A3 endpoint; the web client renders progress/decisions, gates
obvious repeat decisions, and maps the R5 errors.

### Policy, catalog and creation

- **Policy shape.** Scenario packs expose
  `approvalPolicy: {correction: "required", final: "required", makerChecker:
  bool, requiredApprovals: int 1..5}`; Q1 task detail carries the same; task
  list items add `requiredApprovals` alongside `makerCheckerRequired`. The
  built-in catalog has four packs in id order: `controlled-fix` (HIGH,
  maker-checker, 1), `dual-approval` (HIGH, maker-checker, 2; allow
  `web/index.html`, deny `ac/store.py`, AC01; name `Dual approval change`,
  version `1.0.0`), `frontend-change` (MEDIUM, off, 1) and `read-only-query`
  (LOW, off, 1).
- **Scenario detail/prefill.** The pack detail shows
  `Approval policy: correction required · final required · maker-checker:
  required · approvals required: 2 (metadata only).` (for off packs
  `maker-checker: off · approvals required: 1`), plus risk/id@version/tags/
  requirement/acceptance note. Selecting `dual-approval` prefills its
  instruction/template, shows the disabled **Required approvals** selector at
  `2` and sends **no** `approvalPolicy` override; its key remains
  `ui-task:<clientTaskId>:dual-approval:1.0.0`. Pack quorum is authoritative
  and cannot be changed in the form; the coordinator accepts an explicit
  matching override (never sent by the browser) and rejects a mismatch on
  `makerChecker` or `requiredApprovals` with `409 APPROVAL_POLICY_CONFLICT`
  (mapped inline with form preservation).
- **Custom quorum selector.** For `Custom / none`, when
  `Require maker-checker approval (different approver must decide)` is checked,
  the form shows **Required approvals** (`select#createRequiredApprovals`,
  1–5, default 1; options `1 (single approver)` through `5 approvers`) and a
  hint (`Approvals required: N` plus quorum/veto and key details). Unchecking hides/disables the
  selector; scenario packs show it disabled/reflected when they use
  maker-checker and hidden when they do not. The custom checkbox and quorum are
  kept separately from the selected scenario and restored when returning to
  Custom.
  - N=1 sends `approvalPolicy: {makerChecker: true}` and keeps
    `ui-task:<clientTaskId>:maker-checker:required` (existing semantics,
    compatible with older coordinators).
  - N>1 sends `approvalPolicy: {makerChecker: true, requiredApprovals: N}` and
    `ui-task:<clientTaskId>:maker-checker:required:approvals:<N>`; changing N
    between values >1 re-keys, and returning to 1 restores the existing
    maker-checker key/body. Maker-checker off sends no `approvalPolicy` and the
    plain `ui-task:<clientTaskId>` key. Retrying after a failure replays the
    same key/body; the coordinator digest includes the effective policy, so the
    same key with a changed quorum is `409 KEY_REUSED`. Coordinator validation:
    `requiredApprovals` must be an int 1..5 (bool/0/6/non-int rejected), >1
    requires `makerChecker: true`, missing/unknown keys are `400
    INVALID_REQUEST`; the UI never sends `requiredApprovals` >1 without
    maker-checker, and create errors (including invalid policy/conflict/network)
    are mapped by the existing create-error handling with the form preserved.
- **Task badges.** Q1 `approvalPolicy.requiredApprovals` (and list
  `requiredApprovals`) drive the detail/list badges: N>1 renders
  `maker-checker ×N` with a title/aria naming `N approvals required`; N=1 keeps
  the existing `maker-checker required` (detail) / `maker-checker` (list).
  Rows carry `data-required-approvals`; older tasks without quorum fields
  default to 1 (existing badges unchanged).

### Approval card: progress, decisions and gating

- **Quorum progress.** The approval card shows
  `N approvals required · x recorded · remaining remaining` (e.g. `2 approvals
  required · 1 recorded · 1 remaining`) with a waiting/finalized suffix
  (`waiting for additional approvers` while PENDING with remaining > 0;
  `quorum finalized` when DECIDED), and `Decisions recorded (x of N required)`
  followed by one row per decision `actor · choice · decidedAt` (bounded text,
  no reason; sequence order as served; up to 10 rows + overflow note, or `No
  decisions recorded yet.`). Legacy DECIDED approvals synthesize one decision
  server-side and render normally; legacy PENDING show `0 recorded`. The
  approval summary adds `requiredApprovals`, `decisionCount` and
  `approvalsRemaining` when present.
- **Creator blocking unchanged.** For maker-checker approvals the creator is
  still blocked with the exact existing
  `Maker-checker required: another approver must decide; creator cannot
  self-approve.` note/detail and disabled buttons; every A1/A2 choice (including
  veto choices) is disabled, programmatic clicks send no A3 request and show
  `SELF_APPROVAL_FORBIDDEN`, and progress/decisions/refresh remain visible.
- **Actor-already-decided gating.** For a non-creator whose actor matches an
  entry in `approval.decisions[].actor` while the approval is still PENDING,
  all decision buttons (positive and veto) are disabled, the card shows the
  exact `You already recorded a decision for this approval; waiting for
  additional approvers.` message, button datasets/titles explain the gate, and
  a programmatic click sends no A3 request (showing the same message in
  `#approvalDecisionAlert` with `APPROVAL_ALREADY_DECIDED`). When the approval is
  DECIDED the already-decided note is not shown (the state itself disables
  buttons) and the decisions list/progress remain visible. Matching uses the
  trimmed current actor and `decisions[].actor`; it is UI/queue-level gating
  while the coordinator remains authoritative.
- **Eligible non-creator.** If the actor has no decision row (and is not the
  creator), all choices remain enabled subject to `state`/`executable`: positive
  choices participate in the quorum; veto choices (`REPLAN`, `REQUEST_REVISION`,
  `CANCEL`, `RETURN`) finalize immediately. The existing maker-checker note
  still names current actor/creator and explains coordinator-enforced
  authorization; dev Actor changes re-gate immediately, trusted mode is locked
  to the verified subject. No extra veto confirmation is required.
- **Partial A3 (`200`, `approvalState: "PENDING"`).** When a positive decision
  does not yet reach N, A3 returns HTTP 200 with `decisionId`, `approvalId`,
  `taskId`, `choice`, unchanged `taskRev`/`taskPhase`, incremented
  `approvalRev`, `approvalState: "PENDING"`, `requiredApprovals`,
  `decisionCount`, `approvalsRemaining` and **no `commandId`**. The card treats
  this as success, not an error: `#approvalDecisionAlert` stays hidden,
  `#approvalDecisionNotice` shows `Decision <CHOICE> recorded (x of N approvals
  required; r remaining). The approval remains PENDING; waiting for additional
  approvers.`, the same line is logged, `loadApproval`/`loadTask`/`loadTasks`
  refresh silently (pinned deep-link approval stays pinned; task phase/rev and
  run remain unchanged), and the refreshed approval sets the new
  `expectedApprovalRev`/`approvalRev` and decisions. After reload the same
  actor is gated as already-decided; another distinct approver sees the
  refreshed rev and enabled buttons, and their next request uses
  `expectedApprovalRev` = new value and a new idempotency key (`ui-decision:
  <approvalId>:<choice>:<approvalRev>:<taskRev>`). Veto or reaching N returns
  the existing `DECIDED` response (`approvalsRemaining: 0`, `commandId` when
  the existing transition queues one); the card clears the success notice and
  applies the existing transition/refresh/log behavior.
- **Errors.** `409 APPROVAL_ALREADY_DECIDED` (message `actor has already
  recorded a decision for this approval`; checked after state/expiry/rev/bound)
  maps to the exact same already-decided message in the error alert with code
  `APPROVAL_ALREADY_DECIDED`, logs the failure, and refreshes task/approval/list
  so the refreshed card gates the actor; retries are blocked locally. Same-key
  replays return the stored partial/final response (handled as success).
  `APPROVAL_FINAL`, `REV_CONFLICT`, `APPROVAL_STALE`, `BOUND_DIGEST_MISMATCH`,
  expiry and creator/unauthorized errors keep their existing mappings and
  refresh behavior; final `DECIDED` responses remain unchanged aside from the
  added quorum fields. Deep-link and overview **Review/Open** loads remain
  read-only and never auto-decide; reopening a partial approval shows progress/
  decisions and gating, and explicit Refresh/Load or auto refresh fetches the
  updated rev/decisions.

### Overview additions

The read-only **Management overview** renders the R5 fields while preserving
all earlier metrics: `approvals.partiallyApproved` (`Partially approved`) and
`approvals.decisions.recorded` (`Decision records`) alongside approvals total/
pending/pending maker-checker/byState/byKind/oldest+avg ages/decisions/wait
metrics. Actionable queue items add `requiredApprovals`, `decisionCount` and
`approvalsRemaining` (and exclude actors who already recorded a decision; the
creator-maker exclusion is unchanged). Queue rows show `approvals x/N`, a
`partially approved` badge when `state == PENDING` and `decisionCount > 0`, and
`approvals required N · recorded x · remaining r` details when quorum data is
present (quorum 1/0 rows keep their existing text), with datasets for tests.
Review/Open behavior, read-only GET-only flow, caps, stale/error handling and
all existing overview metrics are unchanged; the queue is still the API's
actor-scoped actionable list (≤20, oldest first) and `projectPendingApprovals`
remains raw PENDING.

Limits: quorum is a fixed count of distinct authorized non-creator approvers per
approval (1..5, no ordered chain, role-specific sequence, delegation,
per-approver expiry, weighted votes or more than 5). Any non-positive choice is
an immediate veto even for N>1; once an actor records any decision they cannot
change or veto it, and the UI/coordinator require distinct actors. Partial
quorum progress is derived from Q1/GET approval fields plus the actor-scoped
overview queue; the browser cannot see other approval rows, and the queue only
excludes actors with a recorded decision. Legacy approvals without quorum/
decision fields default to N=1 and synthesized decisions, preserving earlier
behavior. The custom N=1 body/key remain the pre-R5 form (explicit
`requiredApprovals: 1` is accepted by the coordinator but not sent); N>1 keys
use `:approvals:<N>` and are not compatible with pre-R5 coordinators (which
reject the policy field anyway). Scenario packs are authoritative; matching
explicit overrides are accepted server-side but never sent by the browser.
Dev mode's permissive non-creator approver rule applies to quorum decisions as
well (not a security boundary); approver authorization, duplicate-actor and
final/veto semantics are coordinator-enforced, and browser gating is only a
convenience. Progress/decision lists are bounded (10 rows + overflow note;
bounded text); the full decisions list comes from the server's approval view.
No storage, cookies or URL rewrites are added; no new routes/allowlist changes
are required for quorum.

## GitHub issue origin display (read-only)

Round 6 surfaces tasks created by the coordinator's signed GitHub Issue intake
(`POST /v1/integrations/github/issues`, coordinator-only behind Caddy) without
adding any webhook, credential or write path to the web client. The browser only
reads `issueOrigin` from Q1/Q2/Q8 and renders it as bounded text and, when safe,
an external GitHub link.

### Data and locations

- `issueOrigin` is `{provider:"github", repo:"owner/repo", issueNumber:int>0,
  issueUrl:"https://github.com/owner/repo/issues/N", title, author}` or `null`;
  the key is always present on Q1 task detail, Q2 task-list items and Q8
  overview queue items (`null` for non-issue/legacy tasks; old DB 001–017 safe).
  `tasks.issueLinked` (int, always present, 0 old DB) counts project tasks
  linked to GitHub issues. No delivery ID, body, labels, token or secret is
  exposed or rendered; creator `github:<repo>#<n>` is shown as bounded plain
  text (never a human approver and never a link).
- **Task detail.** Q1 `issueOrigin` renders under the status badges as
  `GitHub issue <repo>#<n>` (anchor when safe) followed by ` · <title>` plain
  text, with a bounded title tooltip. Legacy/null tasks hide the row exactly as
  before.
- **Task list.** Q2 list rows add a compact `GitHub #<n>` badge (anchor when
  safe) with the full bounded issue title as tooltip, plus
  `data-issue-linked`/`repo`/`number` datasets; existing phase, pending,
  scenario, maker-checker/quorum badges and row actions are unchanged. Legacy
  rows add nothing.
- **Approval card.** When the loaded/known task context (Q1, deep link or list
  row) carries `issueOrigin`, the approval card shows
  `Source: GitHub issue <repo>#<n>` (anchor when safe) followed by the bounded
  title; governance/maker-checker/quorum/creator wording and gating are
  unchanged (the `github:...` creator is plain bounded text; `decidedBy` stays
  the human approver). Non-issue approvals show no source row.
- **Overview.** The task metrics add `Issues linked` (`tasks.issueLinked`) and
  the actionable queue rows append a `GitHub issue <repo>#<n>` badge (anchor
  when safe, bounded title tooltip) with issue datasets. All existing overview
  metrics, quota/quorum fields, ordering, caps, read-only GET/Refresh/Open/
  Review behavior and stale/error handling are unchanged.

### Link safety and bounds

A link is rendered **only** when all hold: `issueOrigin` is a plain object with
`provider === "github"`, `repo` matches `^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$`
(segments not `.`/`..`, ≤256 chars), `issueNumber` is an integer > 0, and
`issueUrl` is exactly `https://github.com/<repo>/issues/<number>`. The anchor
gets `href` = that constructed URL (never the raw value independently),
`target="_blank"`, `rel="noopener noreferrer"`, `aria-label="Open GitHub issue
<repo>#<n>"` and a bounded title tooltip. Any mismatch (`javascript:`, other
hosts, `http:`, extra path/query/fragment, mismatched number/repo, string/zero/
negative issueNumber) or malformed repo renders the same identity as plain
bounded text with no `href`/`target`/`rel` and no raw URL. Non-github/malformed
origins with no usable repo/number render nothing. All values use
`textContent` with control-character stripping/whitespace collapsing and title
truncation (300 chars, `…`), so HTML-looking titles are literal text and never
become elements; no `innerHTML`/HTML sinks are used. Decisions/rows are unchanged
by origin text length.

### Boundaries and limits

The web client exposes **no** GitHub webhook route, proxy path, HMAC signature
verification, secret/credential storage or outbound issue calls; trusted-mode
allowlist rejects `/api/v1/integrations/**` before any upstream call, Caddy
routes the public webhook directly to the coordinator (ops-owned), and no auth/
allowlist/route behavior for Q1/Q2/Q8 changed. Issue origin is display-only:
no issue body, labels, comments, assignees, close/reopen, or GitHub write
actions are shown or available; external links open GitHub in a new tab and are
not fetched by the browser. The UI trusts only the allowlist check above plus
the coordinator-supplied fields; `issueUrl` is never used unless it matches the
constructed GitHub URL. Titles are bounded (300 chars server-side, additionally
presentation-bounded), author is not displayed, and legacy/null origins behave
exactly as before. Issue tasks are ordinary project tasks for approvals:
maker-checker/quorum gating, A3 decisions, overview queue/actionability and
approver reads work unchanged; `SELF_APPROVAL_FORBIDDEN` applies only when the
authenticated actor equals the task creator string. One issue maps to one task
(coordinator-owned duplicate handling); the browser has no re-run/update/close/
comment integration.

## Approval deep links and copy-link UX

Coordination with the Round 3 approval notifier: outbound
approval notifications link to the web client with the pinned format
`/?task=<taskId>&approval=<approvalId>` (URL-encoded; `AC_NOTIFY_PUBLIC_URL`
base; omitted from payloads when no public URL). The web client parses that
format on page load, prefills/loads the referenced task and approval, and offers
copy buttons that build the same link. Deep links are navigation only: they
never auto-decide, auto-create, bypass identity/authorization, or rewrite
history.

- **Parsing and safe validation.** Query parameters `task`, `approval` and
  optional `project` are read from `location.search` using `URLSearchParams`.
  Task/approval IDs must match
  `^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$`; project must match the same shape with
  at most 64 characters; values containing `..`, whitespace, slashes, percent
  escapes that decode to unsafe text, control characters, tags/quotes or
  overlong text are rejected. Empty, duplicate (ambiguous) or invalid values are
  ignored; a visible warning notice lists only the parameter names (never raw
  values) and the same warning is logged. Unknown query parameters (for example
  a token from a redirected link) are ignored and never copied or forwarded.
  Malformed parameters leave normal default startup behavior intact; valid but
  unknown IDs are prefilled and loaded through the existing task/approval error
  handling (safe 404 messages, no crash, no XSS).
- **Prefill and load on page load.** After `/identity` resolves, the inputs are
  prefilled (`#projectId` when a valid optional project is supplied, `#taskId`,
  `#approvalId`), then the task list and scenario catalog load using the
  prefilled project (approver-queue rules still apply for role approvers), then:
  - both `task` and `approval`: the task is loaded and the linked approval is
    loaded and **pinned** — the normal pending-approval discovery does not
    replace it with a different pending approval for the same task; auto-refresh
    refreshes the pinned approval and does not switch to another one.
  - `task` only: the task loads and normal pending-approval discovery runs as
    before (a pending approval may populate `#approvalId`).
  - `approval` only: the approval loads and, when `#taskId` is empty, is filled
    from `approval.taskId`; the owning task is then loaded too (the linked
    approval stays pinned) so the task detail and maker-checker gating have full
    context. If the task fetch fails, the approval still renders with the
    loaded task-list row context (or API-enforced authorization) and the normal
    load error is shown.
  Clicking `Load` / `Load approval`, opening a row, editing the task/approval
  inputs, or any other explicit load clears the deep-link pin and restores
  normal discovery behavior. No task or approval is auto-created, no A3 decision
  is sent, and no POST occurs during deep-link startup; the page emits only GETs
  (list, catalog, task, approval and their normal read-only enrichments).
  Maker-checker gating is unchanged: a creator opening a deep-linked
  maker-checker approval still sees disabled A1/A2 buttons and the exact
  self-approval message, while an authorized approver sees enabled buttons and
  the coordinator remains authoritative. Nodes are not auto-loaded; use
  `Load nodes` as before. The URL is left untouched (no `history.replaceState`),
  so the original notification link and browser history stay intact.
- **Copy approval link.** The Approval card/section provides
  `Copy approval link` (`#copyApprovalLink`). It builds
  `{location.origin}{location.pathname}?task=<taskId>&approval=<approvalId>`
  using `URLSearchParams` encoding; with the app served at `/` this is exactly
  the pinned `/?task=...&approval=...` format. Only the two validated IDs are
  included: the current query string, hash, optional project, tokens or any
  other state are never copied, and the URL never contains secrets. The task id
  comes from the loaded approval, then the loaded task, then `#taskId`; the
  approval id comes from the loaded approval then `#approvalId`. Missing or
  unsafe IDs show an inline error (`Copy approval link failed…`) without writing
  to the clipboard or changing server state.
- **Copy task link.** The Task card provides `Copy task link`
  (`#copyTaskLink`), building `{origin}{pathname}?task=<taskId>` (task-only deep
  link; no approval, project or secrets). It uses the loaded task id or the
  `#taskId` input; missing/unsafe IDs show an inline error.
- **Clipboard and fallbacks.** Copying first calls
  `navigator.clipboard.writeText(text)` when available. On success the status
  alert shows `Copied approval link: <url>` / `Copied task link: <url>` and the
  URLs are logged. If the Clipboard API is unavailable or rejects, the client
  tries the legacy hidden-textarea + `document.execCommand("copy")` path. If
  that also fails, it shows a warning status
  (`Clipboard unavailable (<reason>). Copy the … link manually: <url>`) and a
  visible readonly fallback field populated with the exact URL (selected where
  supported) so the user can copy manually; the failure is logged without
  secrets. Copying never sends API requests, never changes the URL/inputs, and
  never decides or creates anything. Status/fallback areas clear on explicit
  task/approval loads; auto-refresh does not clear a copy result.
- **Service worker / PWA.** Query deep links (`/?task=...&approval=...`) are
  still navigations to `/`; the service worker treats them as shell navigations
  (network-first, cached `/index.html` offline) and never caches the query URL
  or intercepts `/api/*` or `/identity`. The server serves the same static
  shell for `/?...` and `/index.html?...`; query values are never reflected.

Limits: deep links are client-side navigation only — the coordinator/notifier
own link generation and delivery; no notification status/inbox UI, no inbound
chat commands or approval callbacks exist in the web client. Generated links
use `origin + pathname` (a deployment at `/index.html` links to
`/index.html?...`, while root deployments produce the pinned `/?...` form) and
intentionally omit the optional `project` parameter; the server derives task
and approval scope from IDs/claims. Opening an `approval` link without `task`
loads the owning task for full task-detail/gating context (or falls back to the
loaded task-list row if that task read fails); A3 remains authoritative. A mismatched
`task`+`approval` pair is not reconciled client-side: the task detail and the
linked approval both load, gating uses the approval's task/list context, and A3
enforces the real relationship. The clipboard API needs a secure context (or
the legacy/manual fallback); manual fallback requires the user to copy the
shown readonly field. Deep-link startup never auto-loads node directories and
never sends writes; URL state is not synchronised as the user navigates, so the
address bar may retain the original notification link (documented by design).

## Management overview (read-only)

The **Management overview** card is a read-only management/pilot dashboard backed
by the coordinator's project overview API:

`GET /v1/projects/{projectId}/overview` (browser path
`GET /api/v1/projects/{projectId}/overview`).

It is strictly read-only: no task, approval, control, goal, notification or
other write is issued from this card (Refresh and Open/Review only GET), and the
endpoint has no write methods or side effects.

### Endpoint, access and allowlist

- User-authenticated; node headers/tokens are rejected with
  `403 NODE_FORBIDDEN`; missing identity returns `401 UNAUTHENTICATED`; non-GET
  methods return `405 METHOD_NOT_ALLOWED`; no DB writes/migration.
- Project access: trusted project claims including the project, device
  `read_task` binding, project-scoped `<project>:approver` role or
  `AC_APPROVER_SUBJECTS` `project:subject`, or a global `approver`/bare env
  approver with project access. Unauthorized/foreign projects return
  `403 FORBIDDEN` (`project access is required for the project overview`);
  authorized projects with no data return `200` zeros (never `404`); invalid
  project ids (`[A-Za-z0-9][A-Za-z0-9._:-]{0,127}`) return `400
  INVALID_REQUEST`. Dev mode is permissive for authenticated actors (not a
  security boundary).
- Web proxy: GET-only route in `_api_path_allowed`; POST/PUT/DELETE/PATCH, extra
  segments, encoded/traversal variants and trailing slashes are blocked
  (`403 FORBIDDEN`; DELETE/PATCH are not implemented by the web handler and
  never proxied). Caddy's read matcher allows
  `GET /api/v1/projects/<safe-project-slug>/overview` only (no `%`, no extra
  segments; the same project slice is used for `/nodes`), while writes remain
  blocked at the edge. Existing routes, identity headers, roles and node-header
  stripping are unchanged. deploy `test_assets.py` cross-checks the Caddy read
  matcher against the web allowlist for overview GET allowed / writes, extra,
  encoded, traversal and trailing-slash variants blocked.
- Response is bounded/canonical and contains no goal instructions, boundFacts,
  previews, reasons, reviewer free text, tokens or URLs: `schemaVersion`,
  `projectId`, `generatedAt`, `access {canApproveMakerChecker, projectScopedRole}`,
  `tasks {total, byPhase, makerCheckerRequired, issueLinked, last24h, last7d, scenarioUsage}`,
  `approvals {total, byState, byKind, pending, pendingMakerChecker,
  partiallyApproved, oldestPendingAgeSeconds, avgPendingAgeSeconds, decisions
  {total, byKindChoice, makerCheckerDecided, recorded}, waitSeconds}`,
  top-level `queue` (actionable, oldest first, max 20), `queueLimit: 20`,
  `queueTruncated`, `projectPendingApprovals`, queue items include
  `requiredApprovals`, `decisionCount`, `approvalsRemaining`, `issueOrigin`,
  `nodes {total, online, offline,
  items (max 64), truncated}`, `controls {commands, steer, takeovers, exports,
  handoffs}`, `notifications {total, deliveriesByStatus}`, `evidence
  {contextManifests, evidenceBundles, handoffs}`, `audit {outboxEvents}`.

### Card and interactions

- **Project selector/current project.** The card uses the existing header
  `Project` input as the current project (shown as `Project: <id>` in the card);
  the overview request targets `#projectId` (default `P9`). Changing the Project
  input (`change`) reloads the overview for the new project; `Refresh overview`
  reloads the current project at any time, including while the tab is hidden.
  The card loads once at startup after `/identity` (in parallel with the task
  list and scenario catalog, using any deep-link `project` prefill). It never
  changes the URL/history and stores nothing in localStorage/sessionStorage/
  cookies.
- **Rendering.** `generatedAt`, read-only/approver hints and every metric section
  are rendered with DOM `textContent` only (no `innerHTML`/HTML sinks); labels
  include task totals/maker-checker/issues linked/last24h/last7d/all 13 phases/scenario usage
  (catalog names when loaded, `unknown` for null), approvals pending/pending
  maker-checker/partially approved/oldest+avg pending age/byState/byKind/
  decision totals and choices/maker-checker decided/decision records/wait
  avg+median+samples overall and by kind,
  node totals/items, command/steer/takeover/export/handoff counts, notification
  delivery statuses, evidence/audit counts, and the queue summary/rows. Every
  rendered string is bounded (IDs/scenario/creator/phases/enums shortened with
  `…`); queues render at most 20 rows, nodes at most 64, scenario usage and
  enum-key lists at most 32/16/32 entries, malformed entries are skipped, and
  non-finite numbers show `n/a`.
- **Actionable queue.** Rows are the API's `queue` array: old-first actionable
  pending approvals for the calling actor (limit 20). Creator-only rows appear
  for their creator; maker-checker rows appear only for authorized approvers
  who are not the creator (the creator never sees maker-checker rows and cannot
  self-approve); the coordinator also excludes actors who already recorded a
  decision on that approval; non-approver non-creators see none. Rows show approval/task
  ids, kind, phase, maker-checker badge, scenario pack (catalog name or
  `id@version`), GitHub issue origin badges (`GitHub issue <repo>#<n>`, safe
  external link), quorum badges (`approvals x/N`, `partially approved`) and
  `approvals required N · recorded x · remaining r` details when quorum data is
  present, task/approval/creator/goal/expiry/created details, and
  remaining/age seconds. `Project pending approvals` (`projectPendingApprovals`,
  all DB-pending approvals in the project) is shown separately from actionable
  rows and `queueTruncated`; an empty queue explains when project pending
  approvals exist but none are actionable for the actor. Each row has **Review**
  and **Open** buttons; both load the task and the linked approval through the
  existing deep-link-pinned flow (prefill `#taskId`/`#approvalId`, pin the
  approval, GET task + approval, update the task/approval cards) and never send
  an A3 decision or any write. Maker-checker gating still applies after load
  (creator sees disabled buttons + the exact self-approval note; an authorized
  approver sees enabled buttons; A3 remains authoritative). Clicking an
  explicit `Load` later clears the pin as usual.
- **Access hints.** The card shows `Read-only management overview`, `Approver:
  yes/no`, `projectScopedRole` when present, and whether the actionable queue is
  the approver queue (maker-checker items from other creators + own actionable
  items) or creator-only. A 403 response shows explicit guidance: the project
  access message, project claim/device binding or `<project>:approver` /
  `AC_APPROVER_SUBJECTS` guidance, and that the dashboard is read-only. 401
  shows sign-in guidance; 404 explains legacy deployment or missing
  web/Caddy allowlist; 400 points at the Project input; network errors suggest
  Refresh; malformed/unsupported-schema responses show a malformed error and
  render nothing for that response.
- **Empty/loading/stale states.** Initial load shows `Loading overview for
  <project>…`; manual refresh shows `Refreshing…` while retaining the previous
  same-project metrics until the new data arrives; a successful empty project
  still renders zeros with an explicit "No tasks or approvals recorded…" note
  and empty scenario/node/queue notes. A failed refresh for the same project
  keeps the last good metrics visibly marked `showing last loaded data (refresh
  failed)` with the error notice; a failed load for a *different* project
  clears the content so old-project data is never mislabeled. Manual Refresh
  always clears/replaces the error when it recovers.
- **Auto refresh.** The existing `Auto refresh (2s)` checkbox also refreshes the
  overview silently (no Activity-log line on success; failures use
  `logOnce`, so repeated ticks do not spam the log; stale metrics are kept as
  above). Periodic overview refresh is skipped while the page/tab is hidden
  (`document.hidden`/`visibilityState === "hidden"`), and resumes on the next
  visible tick; **Refresh overview** always works manually even when hidden.
  Enabling auto refresh triggers one immediate silent refresh, as it does for
  tasks/list/approval. Project changes reload regardless of auto-refresh state.

Limits: the overview is a read-only snapshot at `generatedAt` (no time series,
historical windows beyond last24h/last7d, cross-project rollups, per-user
analytics, CSV export, or drill-down beyond the actionable queue). Counts reflect
current DB state and wait/pending ages are computed at `generatedAt`; the API
returns only aggregate totals plus the actor's actionable queue (up to 20), and
the browser cannot see other creators' non-maker approvals or maker-checker
items it is not authorized to decide. `projectPendingApprovals`/aggregate counts
are visible to any project-authorized caller (including approvers) by design.
Dev mode's "any non-creator may decide maker-checker" rule applies to the queue
and `canApproveMakerChecker`; dev is not a security boundary. The overview's
project is taken from the global Project input (there is no separate project
picker); changing the input reloads on `change` or explicit Refresh, while the
task list keeps its existing Load tasks/approver-queue controls. Startup adds
one overview GET read; auto refresh adds one silent overview GET per visible
2s tick while enabled. The card has no write actions, notification controls,
approval decisions, goal edits or policy changes; it never decides or creates
anything, and Open/Review only perform existing read-only task/approval loads
(the A3 card/API remains the only decision path). Overview requires the coordinator overview API; older deployments return 404 and show the legacy/allowlist hint.
Caddy's overview project matcher is stricter than the web proxy's generic
project part (safe slug only); the proxy relies on the coordinator's project-id
validation for non-edge callers. Malformed/unsupported schema versions are
rejected and render nothing; unknown extra JSON fields are ignored. Bounds are
presentation caps (20 queue rows, 64 nodes, 32/16 enum/scenario keys, bounded
text) on top of the coordinator's bounded response. No storage/cookies/URL
rewrites are used; the generated-at snapshot and last good data live only in
page memory.

## Approval workspace preview (A1/A2)

When an approval's `boundFacts.preview` is present, the Approval section renders
a separate read-only **Workspace preview (advisory)** card. The same code path
handles A1 CORRECTION and A2 FINAL approvals; the node generates the preview, the coordinator validates/binds it into `boundFacts.preview` and
`boundDigest`, and the web client only presents it.

- **Summary:** `workspaceRev`, `previewDigest`, `generatedAt`, `fileCount`
  (with “showing N” when fewer rows are displayed), summed `additions` and
  `deletions` for displayed files, `truncated`, `redactions`, plus
  `baselineDigest` and `schemaVersion` when present. Badges highlight
  `truncated`, `redactions: N` and warning-file counts.
- **File rows:** `path`, `status` (ADDED/MODIFIED/DELETED/RENAMED or a
  server-provided value), `+additions`/`-deletions`, `binary`, `protected` and
  `outsideAllow` warnings, and per-file `truncated`. Protected/outsideAllow
  rows are highlighted and summarized; these flags are advisory and never grant
  or deny permission.
- **Diff excerpts:** rendered in a preformatted block inside a collapsed
  `<details>` element with its own scroll area. Binary files never display diff
  content. All preview text is written through `textContent`/DOM text nodes;
  the client uses no `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `eval`,
  `localStorage`, `sessionStorage` or cookie access (statically checked in
  tests), so preview paths/statuses/diffs containing HTML or scripts are shown
  literally and cannot execute.
- **Warnings/notices:** protected/outsideAllow counts, redactions, truncation,
  malformed file entries/fields, file-list bounds, diff display bounds and a
  `preview.workspaceRev` mismatch against `boundFacts.workspaceRev` are shown in
  a Preview notices list. A mismatch or warning never alters approval
  authorization.
- **Missing/malformed:** a missing or `null` preview shows
  `No preview available` without touching the decision buttons. A non-object
  preview or non-array `files` shows a graceful
  `Preview unavailable: malformed preview data … No preview available` notice;
  malformed file entries/fields are omitted or rendered best-effort with
  warnings. A 404/load failure clears the preview card with the approval card.
- **Advisory/A4 note:** the card always states that the preview is advisory
  UI/audit information, not execution proof or approval; A4 revalidates the
  workspace and approval `boundDigest` before applying. Decision buttons remain
  in the normal approval card and are gated solely by `state`/`executable`; the
  decision POST still sends only `choice`, `expectedTaskRev`,
  `expectedApprovalRev` and `boundDigest` (no preview fields), and a preview
  never marks a task APPROVED/CANCELLED or grants permission.
- **F21/A4 relationship:** the node binds the preview's `workspaceRev` to the
  approval/E2 workspace revision; if the workspace or preview baseline mutates
  before A4 consumption (F21), coordinator A4 revalidation rejects the
  consumption (`WORKSPACE_CHANGED` / `BOUND_DIGEST_MISMATCH` etc.) instead of
  applying the action. The preview is a human-readable view of the baseline
  being approved, not a substitute for that check.
- **Bounds:** the node targets ~24 files / ~60 diff lines per file / ~32KB with
  credential redaction; the coordinator caps canonical JSON at 64KB / 64 files.
  The web client additionally caps display at 24 files, 60 lines and 12,000
  characters per file, and 48,000 characters of total diff text, truncating or
  omitting extra diffs with explicit notices; input diffs are hard-sliced
  before splitting so huge payloads cannot freeze the page. Parser fields are
  normalized defensively (invalid numbers default to 0, missing `previewDigest`
  is only flagged for FINAL, where the coordinator requires it; A1 may omit
  it).

## Goal revision (P3)

The browser exposes a manual **Revise goal (P3)** panel when the loaded task is
in a phase that permits P3 (`HOLDING` or `WAITING_DECISION`):

- The Goal JSON editor is prefilled from the task's current `goal` (the
  read-only `digest` field is removed). Parent goal version and expected task
  rev are prefilled from `task.goalVersion` and `task.rev`; all three fields
  plus the reason are editable.
- After an A3 CORRECTION decision of `REPLAN` or `REQUEST_REVISION`, the
  revision panel highlights the recorded choice and prefills a suggested reason
  (`Replan requested via correction approval` / `Revision requested via
  correction approval`). A pending CORRECTION approval is also called out, and
  revising the goal supersedes it.
- A 2-second auto refresh never overwrites fields the user has edited, including
  a Goal JSON draft applied from the Goal compiler; untouched rev/goal-version
  fields resync to the current task. `Reset from task` discards edits and
  reloads the current goal and versions.
- Submitting sends `POST /api/v1/tasks/{taskId}/goals` with the full Goal JSON,
  `reason`, `expectedTaskRev`, `parentGoalVersion` and an `Idempotency-Key`.
  The key is deterministic for the payload
  (`ui-goal:<taskId>:<expectedRev>:<parentGoalVersion>:<len>:<hash>`): retrying
  the same form after a transient failure replays safely, while changing the
  goal/reason produces a new key. Both dev (`X-Actor` forwarded) and trusted
  (subject/project-claims headers forwarded, no browser identity headers)
  modes use the same request path.
- On success (`202`) the proxy/client refreshes task detail and the task list,
  updates the phase badge, goal-version badge and task-list goal version, and
  shows a notice such as `Goal revised to v2 (task rev 7). Phase QUEUED; new run
  command cmd-3 queued.` The old run is closed, pending approvals are
  superseded and a new `START_RUN` command is queued for the node.
- Conflicts are shown in the Task card notice and Activity log and the task is
  refreshed automatically:
  - `409 REV_CONFLICT`: the task revision changed; untouched `expectedTaskRev`
    resyncs and the draft is preserved for retry.
  - `409 GOAL_VERSION_CONFLICT`: `parentGoalVersion` is not current; the task
    refreshes so an untouched parent version resyncs; use `Reset from task` if
    you edited it.
  - `409 INVALID_TASK_STATE`: P3 is only valid in `HOLDING` /
    `WAITING_DECISION`.
  - `409 KEY_REUSED`: the same idempotency key was sent with a different
    payload; reset the form and retry.
  - `403 FORBIDDEN`: the subject does not own the task or its project is not in
    the trusted project claims.
- The edge allowlist must also permit `POST /api/v1/tasks/{taskId}/goals` for
  authenticated project users; `GET` on that path stays
  blocked at the web proxy and should stay blocked at the edge. The web proxy
  keeps `/api/v1/nodes/*`, `/api/v1/commands/*`, `/api/v1/runs/*`,
  pairings/devices and other unsafe routes blocked.

Limits: P3 is a full goal replacement, not a patch/diff editor; there is no
automatic revision draft or undo, and the node runner must pick up the new
`START_RUN` run. The client does not compute a goal digest or validate the
goal's policy semantics beyond JSON/object shape; the coordinator validates and
digests the full Goal JSON.

## Goal compiler (candidate) in P3 revision

Inside the P3 revision card (visible only for `HOLDING` / `WAITING_DECISION`
tasks), the **Goal compiler (candidate)** helper turns a natural-language
requirement into reviewable candidate goal clauses and unresolved questions. It
is a deterministic, conservative rule-based compiler — **not an LLM** — and is
strictly candidate-only: nothing is applied, persisted or submitted until the
user explicitly drafts into the editor and then confirms the normal P3 goal
revision.

- **Requirement input.** The textarea is prefilled from the current
  `goal.instructionRef` (or empty), is capped at 8000 characters and preserves
  user edits across auto-refresh. Local validation rejects empty/whitespace-only,
  NUL and trimmed >8000-character requirements without a POST; a live
  `N / 8000` counter is shown. `Compile candidates` calls
  `POST /api/v1/goals/compile` (no `Idempotency-Key` is sent because the route is
  stateless; an optional one would be ignored).
- **Request.** The body is `{requirement, baseGoal?, acceptanceRefs?,
  sourceRefs?}`. `requirement` is trimmed; `baseGoal` is the parsed current Goal
  JSON editor value **only when it is a valid object** (invalid JSON omits
  `baseGoal` and still compiles with the requirement alone).
  `acceptanceRefs` / `sourceRefs` are copied from `baseGoal` only when they are
  non-empty arrays of 1..32 strings (object `{ref, locator}` source refs are
  reduced to their `ref` string); otherwise the optional fields are omitted.
  Unknown fields are never sent. Trusted/dev headers follow the existing proxy
  rules: trusted subject/project headers flow through, browser identity/node
  headers are stripped (the coordinator rejects direct node headers with
  `403 NODE_FORBIDDEN`), and GET/PUT on the route are blocked by the web proxy
  and Caddy edge.
- **Response rendering** (`200`, canonical response ≤60KB server-side; web
  display caps apply on top). Everything is rendered with `textContent` only,
  never HTML, and only known fields are shown (raw prompts/extra unknown fields
  are ignored):
  - **Policy banner:** `Candidates only — requires confirmation (policy
    CANDIDATES_ONLY_REQUIRES_CONFIRMATION). Candidate draft only: nothing is
    applied or submitted until you confirm and submit P3.` A missing/false
    `requiresConfirmation` is forced to true with a notice.
  - **Summary/badges:** compiler/schema versions, `inputDigest`, `generatedAt`,
    policy, clause counts (explicit/implied), unresolved-question and warning
    counts, and whether `suggestedGoal` is available/valid.
  - **Warnings and unresolved questions:** shown in full (bounded); unresolved
    questions are visible and **do not block drafting**, with a note to review
    and edit before submitting P3.
  - **Clauses:** per-row selectable checkbox for bindable `ALLOW`/`DENY` path
    clauses (default selected; `objectRef` null clauses are disabled and marked
    “needs path binding”, skipped when applying); `REQUIREMENT` and
    `ACCEPTANCE_REF` candidates are informational only. Each row shows
    kind/polarity/subject/objectRef/statement/conditions/confidence,
    explicit-vs-implied badge, source quote + 0-based code-point span
    (`start–end`), `derivedFrom`, `requiresConfirmation` and rationale.
  - **Suggested goal draft:** when the coordinator returns a complete P3
    `suggestedGoal` (never containing `digest`), the panel shows its
    instruction/counts/refs summary and enables **Load suggested draft into P3
    editor**. Incomplete/invalid suggestions show a warning and disable the
    action. Nothing is loaded until the user clicks.
  - **Display bounds:** up to 64 clauses, 32 questions and 32 warnings are
    rendered, with per-field text limits (statement/quote/rationale 1000 chars,
    other refs 512/256, conditions/derivedFrom capped) and notices when lists or
    text are truncated; malformed clause/question/warning entries are omitted
    with a notice; a malformed top-level response is rejected with a clear error
    instead of crashing.
- **Explicit apply actions (never auto-submit):**
  - **Load suggested draft into P3 editor** validates the suggested goal, clones
    it (defensively omitting `digest`), writes it to `#reviseGoal`, marks the
    Goal draft dirty so auto-refresh/`Reset from task` semantics are preserved,
    and shows a notice that nothing has been submitted.
  - **Apply selected ALLOW/DENY clauses** starts from the current valid
    `#reviseGoal` object (must contain `allow`/`deny` arrays; invalid JSON or a
    malformed base blocks the action without editing), maps each selected
    bindable `ALLOW`/`DENY` clause conservatively:
    - `clauseId` = `candidateId`;
    - `sourceRef` = `requirement#<start>-<end>` (span when present, else
      `requirement`);
    - `subject` = clause subject when in `DEVELOPMENT`/`RUNTIME`/`AGENT`/`USER`,
      else `DEVELOPMENT`; `polarity` = `ALLOW`/`DENY`; `objectRef` =
      clause `objectRef`; `action` = `"write"`; `phase` = `"IMPLEMENT"`;
    - `conditions` = `["only inside the isolated workspace", "protected files
      must remain unchanged"]`; `exceptions` = `[]`; `confirmedBy` = current
      actor (fallback `actor:unknown` only if identity is unavailable);
      `verification` = first base `acceptanceRefs` entry when present;
    - null-`objectRef` clauses are skipped (“needs path binding”), duplicates
      are deduped by `(subject, polarity, objectRef, action)` and merged into
      `allow`/`deny` (replacing an existing identical key, otherwise appended).
    The base goal's other fields and entries are preserved; a notice reports
    applied/skipped/duplicate counts and any remaining unresolved questions.
    The result is written only to `#reviseGoal` and marked dirty.
  - No action calls P3, refreshes the task, or mutates server/task/approval
    state. The user must review/edit the editor and click **Revise goal (P3)**
    (the existing P3 validation/idempotency/submit flow) to actually submit.
    Auto-refresh preserves the drafted Goal JSON; P3 success/task switch resets
    the compiler state and re-prefills the requirement for the new task/goal.
- **Errors.** `400 INVALID_REQUEST` (invalid requirement/baseGoal/refs/fields,
  >8000 chars, NUL), `401 UNAUTHENTICATED`, `403 FORBIDDEN` (edge/web allowlist
  or authorization; message names the allowlist requirement), `403
  NODE_FORBIDDEN`, `413 REQUEST_TOO_LARGE`, `404`/`405` for a legacy/missing
  route (message names the legacy route and that the coordinator may not yet
  expose `POST /v1/goals/compile`), network failures and malformed responses
  appear in the compiler alert and Activity log. Compile is stateless: errors
  never refresh or alter the task, and a later successful compile clears the
  alert.

Limits: the GoalCompiler is a deterministic conservative rule extractor, not an
LLM; unknown or ambiguous wording abstains with unresolved questions/warnings,
and quoted/example-like permission text, broad objects, absolute/`..` paths and
contradictions do not yield permissions or a `suggestedGoal`. Candidate clauses
and `suggestedGoal` are advisory: the browser never auto-applies or auto-submits
them, and applying selected clauses uses fixed conservative defaults
(`action=write`, `phase=IMPLEMENT`, isolated-workspace/protected-file
conditions) rather than inferring richer policy. The web panel does not
independently validate goal policy semantics or compute a goal digest; P3
submission remains the authoritative validation/persistence path. The browser
does not persist compile results or requirements (no localStorage/cookies); the
requirement is sent to the coordinator for compilation and the coordinator does
not store it. Response size/list/text display caps and malformed-entry omission
are presentation-layer guards on top of the coordinator's response budget. The
web proxy/Caddy allowlist must expose only `POST /api/v1/goals/compile`; a
missing edge or coordinator route surfaces as `403`/`404` with an explanatory
hint.

## Task control (P4)

The **Task control (P4)** card exposes task-level control for an active run:

- **Phase gating.** `Request stop` and `Cancel run` are offered only when the
  task has a current run (`currentRunId` + `currentRunEpoch`) and is in
  `PREPARING`, `RUNNING`, `HOLDING`, `WAITING_DECISION`, `CORRECTING`,
  `VERIFYING` or `AWAITING_ACCEPTANCE`. `Replan` is offered only in `HOLDING`
  or `WAITING_DECISION`. Primary controls are hidden in `QUEUED` (no run),
  `STOPPING`, `CANCELLED`, `BLOCKED`, `DONE` and `FAILED`, and disabled while
  a hard control command (`REQUEST_STOP`/`CANCEL_RUN`/`REQUEST_REPLAN`) in
  `latestControlCommand` is `PENDING`/`DELIVERED`/`ACCEPTED` so a second
  control is not queued accidentally. An in-flight `STEER_RUN` does **not**
  disable stop/cancel/replan (see "Active-turn steer" below). The separate
  **Run takeover** card is offered only in safe/idle phases and is disabled
  while any latest control/steer is in flight; it never gates stop/cancel/retry
  or replan (see "Run takeover"). In degraded
  `STOPPING`, the dedicated retry actions below are shown instead.
- **Labels and confirmation.** `Request stop` asks the node to stop the current
  turn; `Cancel run` requests cancellation of the active run; `Replan` keeps
  the task in `WAITING_DECISION`, supersedes pending approvals and asks the
  node to process a replan. Every action first shows an in-page confirmation
  panel (`Confirm <action>` / `Cancel`) that explains the transition and that
  HTTP 202 only queues the command; nothing is sent until the user confirms,
  and a changed task revision or leaving the eligible phase discards the
  pending confirmation.
- **Request.** `POST /api/v1/tasks/{taskId}/commands` with
  `{expectedTaskRev: task.rev, runId: task.currentRunId,
  epoch: task.currentRunEpoch, kind, reason}` and
  `Idempotency-Key: ui-control:<taskId>:<kind>:<expectedRev>:<runId>:<epoch>`.
  Fixed reasons are `web client: request stop`, `web client: cancel run` and
  `web client: replan`. Retrying the same action/state reuses the key and
  replays safely; changed state produces a new key. The run context comes from
  Q1 `currentRunId`/`currentRunEpoch`; if an older coordinator omits the epoch,
  the client falls back to approval `boundFacts` or a Q2 task-event scan.
- **Outcomes** are read from task refresh (`phase` and
  `latestControlCommand`), never optimistically assumed:
  - 202 with `STOPPING`/`PENDING` shows "STOPPING — waiting for the node to
    confirm. The task is not cancelled yet." along with the command id/status.
    The client never shows CANCELLED from the 202.
  - Control `APPLIED`: for stop/cancel the next refresh shows `CANCELLED` and
    the outcome confirms the node receipt; for replan the task remains
    `WAITING_DECISION`, the state banner says the replan command was applied,
    and the UI points to P3.
  - `UNSUPPORTED`/`REJECTED`/`UNKNOWN`/`EXPIRED` while `STOPPING`: the task
    remains `STOPPING`; both the state banner and outcome say stop is
    unconfirmed/degraded and the outcome shows `nativeReceipt.reason`. Retry
    stop/cancel becomes available below as described next; the old degraded
    command stays terminal for audit.
  - `BLOCKED` and `CANCELLED` are shown from the task phase with controls
    unavailable. Q1 `latestControlCommand` is the newest command among
    `REQUEST_STOP`/`CANCEL_RUN`/`REQUEST_REPLAN`/`STEER_RUN` and approval-bound
    A3 controls; hard controls are rendered here with the same kind/status/
    receipt labels, while `STEER_RUN` is rendered in the steer card. A steer
    pending when a later stop/cancel/replan is queued is superseded visually by
    that newer control (its row remains readable via `GET /v1/commands/{id}`).
- **Retry stop/cancel from degraded `STOPPING`.** When `phase` is `STOPPING`,
  the latest control command is terminal degraded (`UNSUPPORTED`, `REJECTED`,
  `UNKNOWN` or `EXPIRED`) or absent, the run context is present and no control
  command is in flight (`PENDING`/`DELIVERED`/`ACCEPTED`; `STEER_RUN` is
  ignored by stop-retry eligibility), the card offers both
  `Retry stop` and `Retry cancel`. The action matching the latest degraded
  command is the default and gets an extra highlight (`default-action`;
  `primary` for Retry stop, `danger` for Retry cancel), and the hint names it;
  the user can still choose the other intent explicitly. Each retry opens the
  same in-page confirmation panel
  (`Confirm Retry stop` / `Confirm Retry cancel`), shows the latest degraded
  command id/status, and states that the task stays `STOPPING`, is not cancelled
  immediately, may report `UNSUPPORTED` again, and that retry does not extend
  the node lease.
  - Retry POSTs the normal P4 body with the refreshed `expectedTaskRev`,
    `runId`, `epoch`, chosen `kind`, and a fresh reason
    `web client: retry request stop` / `web client: retry cancel run` (plus
    ` after <STATUS>` when a degraded command exists).
  - The retry `Idempotency-Key` is
    `ui-control-retry:<taskId>:<kind>:<expectedRev>:<runId>:<epoch>:<latestCommandId|none>`.
    It is deterministic per attempt/state: a transient network failure and
    resubmission reuse the same key/payload so the coordinator can replay, while
    a new task rev or a different degraded command produces a **new** key for
    the next attempt. The same key/payload replays the original retry response
    even after the task reaches `CANCELLED`; a new key while the retry is still
    `PENDING` gets `409 CONTROL_IN_PROGRESS`.
  - A 202 keeps `phase` `STOPPING`, bumps `taskRev` by 1 and makes Q1
    `latestControlCommand` the new `PENDING` command. The UI immediately shows
    `Retry queued — Command <newId> (…): PENDING — awaiting node confirmation…`,
    logs the new command id, hides retry until the new command ends in a
    degraded receipt again, and only displays `CANCELLED` after a task refresh
    shows `phase: CANCELLED` with the `APPLIED` control receipt.
  - Retry conflicts: `CONTROL_IN_PROGRESS` (another control queued/claimed;
    refresh and wait), `CONTROL_NOT_RETRYABLE` (latest control is not degraded,
    e.g. `APPLIED`; refresh), `INVALID_TASK_STATE` (`REQUEST_REPLAN` while
    `STOPPING`, or retry after `CANCELLED`/non-`STOPPING`), plus
    `REV_CONFLICT`/`RUN_CONFLICT`/`EPOCH_STALE`/`FORBIDDEN`. All show clear
    Task-card notices; conflict/in-progress/not-retryable errors refresh the
    task/list so the next action uses current rev/run/epoch/control.
  - Retry is manual only: there is no automatic retry/backoff, no lease
    extension, and no recovery from `CANCELLED` or non-degraded `STOPPING`.
    If the node lease expired, the 202 still queues the command but the node's
    D3 claim fails with `410 LEASE_EXPIRED`.
- **Refresh and drafts.** Auto-refresh keeps the task, list and
  `latestControlCommand` current every 2s without overwriting an edited P3 goal
  draft; pending approvals superseded by P4 are refreshed truthfully
  (`SUPERSEDED`). A `Replan` keeps the P3 card available for the next revision.
- **Errors** (`REV_CONFLICT`, `INVALID_TASK_STATE`, `NO_ACTIVE_RUN`,
  `RUN_CONFLICT`, `EPOCH_STALE`, `KEY_REUSED`, `FORBIDDEN`,
  `CONTROL_IN_PROGRESS`, `CONTROL_NOT_RETRYABLE`) appear in the Task card
  notice and Activity log; conflict/stale/in-progress/not-retryable errors
  refresh the task/list so the next attempt uses current rev/run/epoch/control.
- **Security.** Task control uses the same trusted-mode identity/project header
  forwarding and spoof stripping as other API calls. Only `POST
  /api/v1/tasks/{taskId}/commands` is allowed through the trusted proxy;
  `GET /api/v1/commands/*`, node and run routes remain blocked. The project
  input remains a filter, not an authorization source.

Limits: native turn cancellation depends on the node/harness (Codex/Claude
adapters and runner watcher); non-native harnesses return `UNSUPPORTED` and the
task stays `STOPPING` until a manual retry succeeds (a retry may return
`UNSUPPORTED` again). Retry is manual only, does not extend the node lease, and
is unavailable while a control is in flight, when the latest control is not
degraded (e.g. `APPLIED` while still `STOPPING`), or after `CANCELLED`. There is
no rollback of already-written files and no kernel-level kill guarantee.
`REQUEST_STOP` and `CANCEL_RUN` currently share the coordinator `STOPPING ->
CANCELLED` confirmation path and differ only in intent/label. `REQUEST_REPLAN`
does not generate a plan itself and is not accepted while `STOPPING`; P3 remains
the next step to start a new run. Controls are unavailable for a `QUEUED` task
with no run and for `BLOCKED`/`CANCELLED`/`DONE`/`FAILED` tasks.

## Active-turn steer (STEER_RUN, soft)

The **Steer active turn (soft)** card adds P4 `STEER_RUN` guidance for the
currently active turn:

- **Availability/gating.** Input is enabled only while the task phase is
  `PREPARING`, `CORRECTING` or `RUNNING`, `currentRunId`/`currentRunEpoch` are
  known, no `STEER_RUN` is in flight (`PENDING`/`DELIVERED`/`ACCEPTED`) and no
  hard `REQUEST_STOP`/`CANCEL_RUN`/`REQUEST_REPLAN` control is in flight. Stop
  and cancel remain available while a steer is in flight (a steer never
  disables them); steer is disabled while a hard control is in flight or the
  task is outside the active phases. The card still shows the latest steer
  outcome when the turn later ends (e.g. `HOLDING`), with input hidden/disabled.
  Because Q1 `latestControlCommand` is the newest command among hard controls
  and `STEER_RUN`, queueing a stop/cancel/replan after a pending steer makes
  that newer control the latest and visually supersedes the steer; the steer
  row remains available to API consumers through `GET /v1/commands/{id}`,
  D2/Q3. Stop-retry and in-flight-hard-control checks ignore `STEER_RUN`.
- **Input/validation.** The textarea starts empty, is API `maxlength=4000`,
  and is trimmed before validation/send. Empty/whitespace-only, NUL characters
  and trimmed length >4000 are rejected locally (no POST) with a warning in the
  Steer card; `Clear` empties the textarea/count and validation notice.
  `Send steer` posts directly (no confirmation dialog); `steerCharCount` shows
  raw `N / 4000`.
- **Request.** `POST /api/v1/tasks/{taskId}/commands` with
  `{expectedTaskRev: task.rev, runId: task.currentRunId,
  epoch: task.currentRunEpoch, kind: "STEER_RUN", instruction: <trimmed>,
  reason: "web client: steer active turn"}`.
  `Idempotency-Key: ui-steer:<taskId>:<expectedRev>:<runId>:<epoch>:<len>:<fnv1a>:<attempt>`
  is deterministic per attempt/state: a network/transient retry of the same
  attempt reuses the key/payload for safe replay, while a 202 or definitive 4xx
  response concludes the attempt so a later click gets a new serial; a changed
  instruction/rev/run/epoch also yields a new key. `KEY_REUSED` resets the
  attempt key for the next click. Same key/payload replays the 202; changed
  payload returns `KEY_REUSED`. Trusted headers flow through the existing
  proxy; browser `X-Actor`/node headers are never forwarded in trusted mode and
  no routes/allowlist entries were added (`POST .../commands` already allowed;
  `GET /api/v1/commands/*` remains blocked).
- **202 is queued, not delivered.** The response is
  `{taskId, commandId, kind: "STEER_RUN", status: "PENDING", phase:
  <unchanged active phase>, taskRev: <unchanged rev>, commandUrl}`; queueing
  changes no task phase/rev, run state, lease or approvals and supersedes
  nothing. The UI immediately shows `Steer queued — command <id> is PENDING;
  awaiting node delivery. It is NOT delivered yet.` and refreshes the task/list
  so Q1 `latestControlCommand` (which includes `instruction`/`createdAt`) is
  authoritative.
- **Statuses** (all read from refreshed `latestControlCommand`; terminal reason
  from `nativeReceipt.reason`):
  - `PENDING` — queued only; never shown as delivered.
  - `DELIVERED`/`ACCEPTED` — awaiting node receipt; delivery not confirmed.
  - `APPLIED` — node reports the soft instruction was delivered to the active
    turn; still not goal approval or execution proof.
  - `REJECTED` — stale/not applied (F10: turn ended/changed before delivery, or
    expected turn mismatch); the UI shows the node reason and says the
    instruction was not applied. A late steer is never auto-injected into a
    later turn.
  - `UNSUPPORTED` — this node/harness has no native steer (e.g. Claude);
    explicitly says no instruction was delivered.
  - `UNKNOWN`/`EXPIRED` — delivery not confirmed.

  The latest steer instruction is displayed through `textContent` only, bounded
  to 1000 characters (with total length noted); all status/reason/instruction
  text is escaped, never HTML. A queued timestamp (`createdAt`) is shown.
- **Soft guidance vs hard boundaries.** Steer is advisory guidance for the
  active turn only. It cannot expand permissions, change the goal/allow/deny
  policy, override the hard guard/P0 terms, approve/accept a task or satisfy
  A4; those checks remain enforced by the node/coordinator. The node may
  reject a steer as stale (`REJECTED`) or unsupported (`UNSUPPORTED`), and a
  delivered steer may not stop an in-flight tool or roll back files.
- **Errors/refresh.** `STEER_IN_PROGRESS` (another steer already in flight),
  `CONTROL_IN_PROGRESS`, `INVALID_TASK_STATE` (phase left the active turn, or a
  hard control is in flight), `REV_CONFLICT`, `RUN_CONFLICT`, `EPOCH_STALE`,
  `KEY_REUSED`, `FORBIDDEN`, `NO_ACTIVE_RUN` and generic failures appear in the
  Steer card warning and Task notice/Activity; conflict/state/in-progress
  errors refresh task+list, the instruction stays in the textarea for retry,
  and a steer pending in a refreshed task keeps input disabled until a terminal
  receipt. Approval decisions, preview card, stop/cancel/retry, P3, Q6,
  auto-refresh and trusted identity handling are unchanged.

Limits: steer is best-effort soft guidance, not a hard control or cancellation;
support depends on the node/harness (Codex native `turn/steer`; non-native
adapters return `UNSUPPORTED`); only one steer can be in flight per run; F10
stale steers are rejected rather than replayed into a new turn; the browser only
sees the newest `latestControlCommand` (older steer history needs the command
API), so a steer followed by a stop/cancel/replan is superseded visually; there
is no automatic steer retry or history UI. A P6 takeover from a safe phase
expires in-flight steer/control commands (the server allows takeover while a
steer is pending; this UI disables takeover until controls settle).

## Run takeover (P6, same or cross-node)

The **Run takeover (same node) or cross-node** card is the explicit,
user-initiated way to replace a stalled/interrupted run with a new run/thread,
either by forking the workspace on the **same node** or by relaying a workspace
bundle to another online node in the **same project** (cross-node). It is
available only in the safe/idle phases `HOLDING`, `WAITING_DECISION` and
`AWAITING_ACCEPTANCE`:

- **Availability/gating.** Takeover requires `currentRunId`,
  `currentRunEpoch` and a task rev. It is hidden outside the safe phases
  (active `PREPARING`/`CORRECTING`/`RUNNING` turns must be stopped or cancelled
  first; `QUEUED`/`STOPPING`/`CANCELLED`/`DONE`/`BLOCKED`/`FAILED` do not offer
  it). The UI also disables takeover while any latest control/steer command is
  in flight (`PENDING`/`DELIVERED`/`ACCEPTED`), while a control/takeover request
  is in flight, while a takeover is queued awaiting refresh/new run, or while a
  cross-node takeover is in progress (`EXPORT_PENDING`/`READY`, or `CLAIMED`
  without a current run). This UI guard is deliberately stricter than the
  coordinator, which allows takeover in a safe phase and expires in-flight
  controls/steers; stop/cancel/replan, P3, steer and approval flows remain
  usable and are not re-gated by takeover. A historical `CLAIMED`/`FAILED`
  `latestTakeover` from an earlier takeover does not block a new takeover once
  the task is safe again with a current run; its progress remains visible as
  latest history. There is no cross-project target and no arbitrary target-node
  parameter: the only accepted field is optional `targetNodeId`.
- **Target node selection.** While the task is safe, the card loads project
  nodes from P1 `GET /api/v1/projects/{projectId}/nodes` (`online` boolean is
  computed by the coordinator from `lastSeen` with the same freshness window as
  `TARGET_NODE_UNAVAILABLE`; the picker shows `online`/`offline` and `lastSeen`):
  - the default option is **`Same node — fork workspace`**;
  - every other project node is offered as
    `Target node <id> — workspace bundle transfer · online|offline · last seen <...>`;
  - the current node (`Q1 currentRunNodeId`, falling back to
    `latestTakeover.sourceNodeId`) is **excluded** from cross-node targets;
  - offline nodes are shown but disabled, and the server remains authoritative
    (`TARGET_NODE_UNAVAILABLE` for offline/foreign/unknown targets); nodes whose
    `online` field is absent/unknown stay selectable best-effort;
  - with no other online nodes only same-node is offered; a nodes fetch error
    shows a notice and **Refresh nodes**, while same-node takeover stays usable;
    no nodes/error never blocks same-node takeover.
  The selection persists while safe and resets to same-node after a new run or
  task switch. `Refresh nodes` re-fetches the list; after
  `TARGET_NODE_UNAVAILABLE` the task, list and nodes are refreshed and the
  selection resets to same-node so the user reopens takeover deliberately.
- **Adaptive confirmation.** `Take over run (new thread)` opens an in-page
  confirmation for the selected mode (the target selector is disabled while the
  confirmation is open):
  - **Same-node:** closes the current run and queues a NEW run/thread on the
    same node as a **fork** of the current workspace (no workspace bundle
    export; the default same-node path needs no target-node picker). The
    workspace is preserved via the node's fork/handoff; goal version unchanged;
    pending approvals superseded; in-flight controls expired; only the task
    creator (same subject) may take over (F25); not complete until the node
    claims the new `START_RUN` (`QUEUED`, not done/cancelled/approved).
  - **Cross-node:** closes the current run and queues a cross-node takeover
    (F25 same-subject binding): the **source node exports the workspace as a
    bundle**, uploads it to the **coordinator relay**, and the **target node
    imports it** before starting a NEW run/thread. This is a bundle relay, not a
    same-node fork; goal version unchanged; pending approvals superseded;
    in-flight controls expired; only the task creator (same subject) may take
    over; bundle bytes/archives are never shown in the browser; takeover is not
    complete until the target node claims the new `START_RUN` — the task is
    `QUEUED` with progress `EXPORT_PENDING → READY → CLAIMED`, and a failed
    export/upload/import/claim leaves the task `BLOCKED` fail-closed.
  In both modes the user must tick the confirmation checkbox and enter a reason;
  `Cancel` closes without sending. The reason is trimmed and must be 1..1000
  characters with no NUL (empty, whitespace-only and overlong reasons are
  rejected locally without a POST). A change to task rev/run/epoch/phase/control
  state invalidates the open confirmation.
- **Request.** `POST /api/v1/tasks/{taskId}/takeover`:
  - same-node: `{expectedTaskRev, runId, epoch, reason}` (the web omits
    `targetNodeId`; the coordinator also accepts `targetNodeId == current node`
    as unchanged same-node);
  - cross-node: `{expectedTaskRev, runId, epoch, reason, targetNodeId}` where
    `targetNodeId` is a non-empty string different from the current node;
    unknown fields are rejected `400 INVALID_REQUEST`;
  - idempotency keys are deterministic per attempt/state and include the
    target: same-node keeps
    `ui-takeover:<taskId>:<expectedRev>:<runId>:<epoch>:<len>:<fnv1a>:<attempt>`;
    cross-node uses
    `ui-takeover:<taskId>:<expectedRev>:<runId>:<epoch>:<targetNodeId>:<len>:<fnv1a>:<attempt>`.
    A network/transient retry of the same attempt reuses the key/payload; a 202
    or definitive 4xx concludes the attempt so the next attempt gets a new
    serial, and `KEY_REUSED` resets it. Changing the target or payload with the
    same key returns `KEY_REUSED`. Same-key replay returns the cached 202 even
    after the task is `QUEUED`; a new key while `QUEUED` returns
    `INVALID_TASK_STATE`. Trusted headers flow through the existing proxy;
    browser `X-Actor`/identity/node headers are stripped in trusted mode (node
    markers are rejected by the coordinator with `403 NODE_FORBIDDEN` if sent
    directly). No new user routes are added: `POST .../takeover` is already
    allowed by the web proxy/Caddy edge and `GET /projects/{projectId}/nodes` is
    already read-allowed; the node-only workspace-bundle upload/download
    endpoints are never exposed to the browser/proxy.
- **202 is queued, not complete.**
  - **Same-node 202** is unchanged:
    `{taskId, fromRunId, targetNodeId, commandId, phase: "QUEUED", taskRev,
    goalVersion, reason}` — no `takeoverId`/`state`, and Q1 `latestTakeover`
    stays null. The card shows
    `Takeover queued — task is QUEUED at rev <N>; goal v<G> unchanged. Awaiting
    new START_RUN on node <node> (new run/thread from <fromRun>; command <id>).
    This is not complete; the run handoff card appears after the node claims the
    new run.` and a Task success notice; the queued outcome clears when the new
    run appears and the handoff card renders.
  - **Cross-node 202** adds `takeoverId` and `state: "EXPORT_PENDING"` (its
    `commandId` is the export command) while keeping the same task effects:
    task `QUEUED` at rev+1, goal version unchanged, `currentRunId`/
    `currentRunNodeId` null, old run CLOSED, lease deleted, pending approvals
    `SUPERSEDED`, in-flight commands `EXPIRED`, and an `EXPORT_WORKSPACE`
    command on the source node (no `START_RUN` yet). The card shows a queued
    cross-node notice ("not complete yet; awaiting workspace export/relay and
    target node claim") and refreshes task/list. Progress is then read from Q1
    `latestTakeover` (and the immediate 202 before refresh):
    - `EXPORT_PENDING` — exporting the workspace from source node to target
      node (export command id); task is `QUEUED`; not complete.
    - `READY` — the workspace bundle is ready (`bundleDigest`, `bundleSize`
      bytes) and awaiting the target node to claim the new `START_RUN`
      (`startCommandId`); task is `QUEUED`; not complete.
    - `CLAIMED` — the target node claimed the new run (`toRunId`); the task is
      `PREPARING`/`RUNNING`, the `latestHandoff` card appears from the closed
      run, and the callout says target claim is not task completion or
      approval.
    - `FAILED` — the error is shown, the task is `BLOCKED` fail-closed, no new
      run was started, and the bundle relay did not complete.
  - The **Takeover progress** block renders metadata from Q1 `latestTakeover`:
    `takeoverId`, `state`, source/target node ids, `fromRunId`/`fromEpoch`/
    `fromGoalVersion`, `exportCommandId`, `startCommandId`, `toRunId`,
    `bundleDigest`, `bundleSize` (bytes), `error`, `reason`, `createdAt` and
    `updatedAt`. Strings are bounded and rendered with `textContent` only;
    bundle bytes/archives and unknown raw fields are never displayed.
    Malformed top-level data shows a warning instead of crashing; malformed
    sub-fields render best-effort with notices; an unknown state is shown
    without assuming completion; a `taskId` mismatch gets an advisory notice.
    `latestTakeover` is null for same-node takeovers (no progress block) and
    persists as the latest cross-node request through `CLAIMED`/`FAILED`/
    `BLOCKED`/`DONE`; a later same-node takeover clears it (older rows remain
    in audit/API). The handoff card stays current-run-only and appears when the
    target claims the new run.
- **Errors and refresh.** `INVALID_TASK_STATE` (active/unsafe phase; active
  turns are rejected before rev with “cancel/stop before takeover”, and even a
  stale rev in `QUEUED` gets `INVALID_TASK_STATE`), `REV_CONFLICT`,
  `RUN_CONFLICT`, `EPOCH_STALE`, `KEY_REUSED`, `NO_ACTIVE_RUN`,
  `NO_NODE_TARGET`, **`TARGET_NODE_UNAVAILABLE`** (offline/foreign/unknown
  target; refreshes task/list **and** nodes, closes the confirmation and resets
  the target selection), `FORBIDDEN` (other subject or foreign project),
  `UNAUTHENTICATED` (missing identity), `NODE_FORBIDDEN` (direct node
  credentials) and validation `400 INVALID_REQUEST` appear in the takeover card
  and Task notice/Activity. State/rev/run/epoch/conflict/target errors refresh
  task+list and invalidate the open confirmation; `FORBIDDEN`/`UNAUTHENTICATED`
  leave the confirmation and reason in place. Approval decisions, preview, P3,
  P4 stop/cancel/retry, steer and Q6 are unchanged.

Limits: cross-node takeover stays within one project and requires an online
target node in that project; there is no target-node parameter beyond
`targetNodeId` and no cross-project or offline-target takeover. Cross-node
delivery requires node support for `EXPORT_WORKSPACE` and the tar.gz workspace
bundle relay (coordinator default 8 MB cap, configurable server-side); the
browser never sees bundle bytes, only metadata. The source export and target
import/claim are fail-closed: a rejected/unsupported export or rejected target
start marks the takeover `FAILED` and the task `BLOCKED` (no automatic retry or
resume; there is no takeover cancel/retry UI). Only the latest
`latestTakeover` is shown (older requests remain in API/audit); a later
same-node takeover clears it. The browser tracks only its own queued 202 until
Q1 progress/handoff appears, and there is no separate takeover status/history
endpoint or automatic retry. The `online` flag is coordinator-computed at fetch
time; the picker refreshes nodes on task refresh/Refresh nodes and the server
remains authoritative. Takeover is not a cancellation/approval and does not
roll back already-written files; it does not guarantee the target `START_RUN`
is claimed promptly. The web proxy/Caddy allowlist must keep `POST
/api/v1/tasks/{taskId}/takeover` allowed (already mirrored in
`deploy/caddy/Caddyfile` and `deploy/tests/test_assets.py`) and must never
expose the node-only bundle upload/download routes.

## Run handoff (advisory)

The read-only **Run handoff (advisory)** card renders Q1 `latestHandoff` for
the current run. It is hidden when `latestHandoff` is absent/null (first run,
before a P3/takeover `START_RUN` is claimed, or while the task is `QUEUED`) and
appears automatically after refresh when the new run exists:

- **Fields** (all rendered with `textContent`, never HTML): prior → new
  run/epoch/goalVersion (`fromRunId`/`fromEpoch`/`fromGoalVersion` →
  `toRunId`/`toEpoch`/`toGoalVersion`), `handoffId`, `priorWorkspaceRev`,
  prior bundle id/ref/artifact/eligibility/digest, prior assertion summary
  (`total`, `PASS`/`FAIL`/`UNKNOWN`, `missing`, bounded
  `missingAssertionIds`), prior approvals (kind/state/choice/approvalId/
  decisionRef/approvalRev/timestamps), manifest count and digests, prior/new
  instruction refs, unresolved effect refs, `handoffDigest`, `createdAt` and
  the `truncated` flag.
- **Bounds and malformed input.** Display applies web caps on top of the
  coordinator's bounds: 16 approvals, 32 manifest digests, 16 missing
  assertion ids, 32 unresolved effects, and per-field text limits; bound
  counts/truncation notices and a `truncated` badge explain any omission.
  Malformed top-level data shows a warning and renders no fields; malformed
  sub-fields render best-effort with notices; a missing/null handoff hides the
  card; a handoff whose `toRunId` differs from `currentRunId` is shown only as
  advisory prior-run context with an explicit mismatch notice. Unknown/raw
  fields (`boundFacts`, raw manifests, tokens/secrets, etc.) are ignored and
  never rendered.
- **Advisory only.** The card states that the handoff is prior-run evidence
  only: it cannot grant write permission, expand allow policy or override P0,
  hard guard or deny rules; P0 and the current goal remain authoritative and
  approval/A4 still govern execution.

Limits: the handoff is the coordinator-built summary only (no raw manifests,
workspace contents, prompts, assertion actual/expected values or approval
`boundFacts`); it is current-run only (`latestHandoff` for the active run), so
older handoffs are available only through the run handoff API; it is advisory
prior-run context and does not itself authorize or trigger any action.

## Context manifest audit (Q6)

The read-only **Context manifest audit (Q6)** card appears for the loaded task
and uses the coordinator Q6 listing:

`GET /api/v1/tasks/{taskId}/context-manifests?limit=100[&afterCursor=<opaque>]`
(the API also accepts an optional `runId` filter; the card loads all runs and
keeps query strings untouched through the proxy).

- **When it loads.** Opening a task with **Load**, opening it from the task list
  and clicking **Refresh context audit** fetch Q6; switching to another task
  resets the card and fetches the new task. The 2-second auto-refresh does not
  re-poll Q6 (so loaded pages, P3 drafts, approvals and P4 controls are not
  disturbed); use Refresh context audit or reload the task to pick up new
  manifests. Manual refresh logs its result to Activity; background loading
  does not.
- **Bounded pages + Load more.** Q6 returns insertion order (oldest first).
  The card auto-fetches up to 5 pages × 100 records (500 records) and displays
  them newest first. If more records exist beyond those pages, a bounded-view
  notice appears and **Load more records** fetches the next up-to-5 pages using
  `afterCursor`, extending the view and keeping newest-first order among
  fetched records. A repeated/non-advancing `nextCursor` is detected,
  duplicated pages are ignored, and Load more is disabled with an explanatory
  notice instead of looping. Because Q6 pages forward from oldest, when the view
  is truncated, records in not-yet-fetched pages are newer than the top of the
  bounded list; Load more is needed to include them.
- **Summaries shown.** One row per manifest displays: `manifestId`,
  `goalVersion`, `runId`, `commandId` (— when absent), `planRef`, `p0Digest`,
  `manifestDigest`, token estimate (`<value> tokens (<method>)` or "not
  reported"), renderer (`<name> <version>` or —), evidence counts (`included N`
  with a per-kind breakdown for GOAL/CONSTRAINT/EVIDENCE/HISTORY/POLICY,
  `omitted N`, `summary sources N`) and the record `createdAt`. Rows expose
  summary metadata only.
- **No raw content or credentials.** The UI never renders `manifest` JSON,
  included/omitted/summary `ref` values or digests, cookies, authorization
  headers or node tokens. The authorized Q6 response still contains the raw
  manifest for API consumers, but the browser builds rows from a summary-only
  projection and the DOM contains only counts and summary fields. The card is
  read-only: there is no upload, edit, delete or retention control (E3 node
  upload `POST /api/v1/runs/{runId}/context-manifests` is not exposed through
  the web proxy).
- **Empty, loading and errors.** Empty tasks show "No ContextManifest audit
  records for this task yet. The node uploads one manifest per model step;
  summaries appear here after the first step." A 403 (`FORBIDDEN`) explains
  that Q6 requires the task creator, a matching project claim or the assigned
  node, and reminds operators that in trusted deployments the **web/edge
  allowlist must also expose `GET
  /api/v1/tasks/{taskId}/context-manifests`**. A 404 explains that the task may
  be gone or the web/edge allowlist or proxy does not expose the Q6 path (dev
  mode proxies all `/api/*`). Other failures show a generic `Context audit
  failed` notice. Errors appear in the audit card (never replacing task
  details); a failed manual refresh keeps the previously loaded summaries
  visible with a warning and can be retried with Refresh.
- **Authorization and edge requirement.** Q6 uses the same task-read
  authorization as task/events: task creator with active device binding,
  trusted project claim for the task project, or assigned node. Through the
  trusted web proxy only `GET` on `/api/v1/tasks/{taskId}/context-manifests` is
  allowed, with `runId`/`afterCursor`/`limit` forwarded; trusted
  subject/project headers are injected and browser
  `X-Actor`/`X-Node-Id`/`X-Node-Token` are never forwarded. The Caddy edge must also allow this read-only Q6 GET in
  `@public_api_read`; until it does, the UI's 403 notice includes the allowlist
  hint. Dev mode keeps its unrestricted `/api/*` passthrough.

Limits: summaries only (no raw evidence contents or artifact inspection); the
card has no run-filter UI (it loads all runs; `runId` can be passed by API
clients); fetch is bounded at 5 pages per batch (initial auto-load and each
Load more); no automatic Q6 polling beyond task open/manual refresh; no
retention/delete/upload controls; Q6 is append-only and still returns raw
manifests to authorized API readers, so this card is a presentation-layer
guard against accidental raw-content display, not a replacement for
authorization. Trusted deployments require both the web proxy and the edge
allowlist to expose the read-only GET route.

## Console shell (Stage 1A)

Stage 1A introduces a no-build ES-module product console in `clients/web/console/` on top of the existing legacy operation engine (`app.js`). Per ADR-001 the legacy DOM/IDs/English text remain in `index.html` inside `#legacyShell`; `app.js` remains the single API client and state owner and exposes a minimal, VM-safe `globalThis.ACBridge` surface. The console only reads bridge snapshots and invokes bridge actions — no second API client, no new routes/allowlist/Caddy changes and no runtime Node dependency.

### Architecture and assets

- **Module layout (explicit routes + SW precache):** `console/main.js` (shell/views/events/scheduler), `console/wizard.js` (Stage 1B create wizard controller; pure DOM/event wiring, no direct `fetch`/storage), `console/console.css` (entry importing the feature stylesheets under `console/css/` in original cascade order: tokens/light-dark base, shell, components, pages, responsive, wizard, wizard-review, SOP/evidence, workbench, controls, overlays, primitives, compact, goal/review, default view, projects and final fixes), and `console/core/{dom,format,i18n,prefs,tasks,theme,goal,control,review}.js` (`goal.js` is the pure Stage 1B Goal model facade over the cohesive `goal/{constants,normalize,compiler,draft,validation,request,scenarios}.js` modules — preflight/key-matrix/draft behavior and the public export surface are unchanged; `i18n.js` is the facade over the cohesive `core/i18n/{en,zh}-*.js` feature dictionaries — same `LOCALES`, `STRINGS`, key order and helpers). Every file is listed in `clients/web/server/__init__.py::STATIC_ROUTES` (no-cache, correct JS/CSS types) and `sw.js::SHELL_PATHS`; the shell cache version is `ac-web-shell-v4`. Tests assert every console file is routed and precached and that the console never uses HTML sinks, `eval`, direct network calls, non-relative imports or browser storage outside `prefs.js`.
- **Legacy bridge (`ACBridge`, appended to `app.js`):** snapshots/getters (`getIdentity`, `getCurrentTask`, `getCurrentApproval`, `getTaskList`, `getTaskListPage`, `getOverview`, `getScenarioPacks`, `getProject`, `getActor`, `getDeepLink`, `ready`, `snapshot`, `on`/`emit`); actions (`api`, `refreshAll`, `refreshTaskView`, `loadTasks`, `loadMoreTasks`, `loadApproverQueue`, `loadMyTasks`, `loadOverview`, `loadScenarioPacks`, `loadNodes`, `openTask(taskId, approvalId?)` using safe IDs + pinned approval via the existing deep-link path, `openApproval`, `setProject`, `setActor` dev-only, `setAutoRefresh`, `legacyUrl`/`openLegacy`, `buildDeepLinkUrl`, `parseDeepLinkFromLocation`, `normalizeGoalCompilerResponse`, `scenarioPrefill`/`scenarioPrefillDraft`, `rotateClientTaskId`, `buildCreateTaskRequest`). No unguarded window/location/history/storage assumptions are added; the bridge resolves readiness at the end of the legacy startup/deep-link flow. Existing DOM tests still load `app.js` alone and pass unchanged.
- **Static/fallback shell:** `index.html` keeps all legacy IDs/text inside `#legacyShell`, adds `#consoleRoot`, `#consoleLegacyBanner`, the console stylesheet and `<script type="module" src="/console/main.js">`. Load order is `app.js` (defer) then the console module. Without JS the legacy page remains visible. `?legacy=1` adds `body.legacy-mode`, hides `#consoleRoot`, shows the legacy topbar/main unchanged and a small locale-aware banner linking back to the new console.
- **Limited storage exception:** `console/core/prefs.js` is the only web file allowed browser storage (the legacy `app.js` forbidden scan is unchanged; console tests allow `localStorage` only in `prefs.js`). Keys are versioned `ac.ui.v1.*` and scoped by sanitized actor + project; only `locale`, `theme`, `autoRefresh`, `approverQueue`, `defaultProject` and a structured `draft` are allowed. Drafts use an explicit top-level allowlist and reject tokens/secrets/claims/boundFacts/preview/manifest/server task-approval-evidence payloads at every depth, while allowing bounded safe unknown Goal/clause extension fields (for example `evidenceRefs`) to round-trip losslessly (the strict Goal contract still blocks unknown extension fields at create until removed). Drafts are capped at 32KB, every access is try/catch (private mode/quota/corruption), and Settings offers "Clear local preferences". No other console module accesses storage, cookies or IndexedDB.

### Design system, theme and i18n

- **Tokens/theme:** `console/console.css` defines light tokens on `:root` and dark tokens on `html[data-theme="dark"]` (surface/border/text plus state colors: waiting-human purple, running blue, done green, blocked/failed red, warning amber, idle gray). `theme.js` resolves `?theme=light|dark|system` override → stored preference → `system`; effective `data-theme` is applied to `<html>` (plus `color-scheme`), system changes are watched, and the topbar/Settings toggles persist the preference. No gradients, neon or imagery; system font stack; focus-visible outline; `prefers-reduced-motion`; 44px touch targets; responsive layouts at 1440/1024/390 with no horizontal scroll; mobile bottom navigation. Light/dark are overridable for screenshots with `?theme=`.
- **Time labels:** console times are formatted explicitly in UTC (`YYYY-MM-DD HH:mm UTC`). Task rows/workspace show `Updated … UTC` when `updatedAt` exists and `Created … UTC` otherwise; Needs-you queue rows carry `approval.createdAt` only and are labelled **Created**, never mislabelled Updated. Server enum values (phases, approval kinds/states in raw cards) remain English; console phase/state badges use localized labels while retaining `data-*` code attributes.
- **i18n:** `core/i18n.js` composes the complete `zh`/`en` dictionaries from `core/i18n/{en,zh}-*.js` feature modules for every new shell/list/Needs-you/overview/nodes/settings/advanced/workspace/empty/error/aria/title string (keys, values and per-locale key order preserved; `LOCALES`, `STRINGS` and all locale/phase helpers unchanged); locale resolves `?lang=zh|en` override → stored preference → browser language (`zh*` → `zh`, else `en`); toggles persist and set `document.lang`/`document.title`. Legacy cards remain English in Stage 1A (documented limit; Stage 3 migration). Legacy cards may be embedded untranslated inside the workspace; all new surfaces are fully bilingual.
- **Query overrides (screenshots/harness):** `?lang=zh|en`, `?theme=light|dark|system`, `?view=needs-you|in-progress|done|tasks|overview|nodes|settings|advanced|create` (aliases `needs|progress|all|list` accepted), `?project=<safe project id>` (e.g. `P10` for empty states; also `defaultProject` pref), `?task=<id>&approval=<id>` (deep link), `?legacy=1` (full fallback), and for the create wizard `?view=create&scenario=<pack-id>&step=1..4` (initial prefill/step only; `step` is updated as the user navigates and requires a restored draft or a scenario prefill when >1). **URL parameters** are allowlisted to `task`, `approval`, `project`, `view`, `step`, `scenario`, `lang`, `theme`, `legacy`: unknown parameters are stripped on boot and never copied by any URL sync; `scenario` and `step` are removed when leaving create or opening a workspace. View/project/task/approval/lang/theme query values are validated before use; query overrides win over stored preferences for the session; the console keeps `?task=&approval=` on the URL while a workspace is open (no path routing) and clearing/back removes them.

### Views and stable selectors

- **Shell:** `#consoleRoot` / `#consoleShell`; `#consoleSidebar` (`nav#consoleSidebar nav.ac-nav`, one unique navigation landmark; items `[data-nav="needs-you"|"in-progress"|"done"|"overview"|"nodes"|"settings"|"advanced"]`, counts `[data-nav-count]`, `aria-current="page"`); `#consoleTopbar` (`#consoleProject`, `#consolePendingIndicator` button to Needs you, `#consoleIdentity`, `#consoleNewTask`, `#consoleRefresh`, `#consoleLangToggle`, `#consoleThemeToggle`, `#consoleLegacyLink`); `#consoleMain`/`#consoleView` (title `#consoleViewTitle`, subtitle `#consoleViewSubtitle`, actions `#consoleViewActions`, notice `#consoleNotice`); `#consoleMobileNav` (five 44px+ items `[data-nav]`); `#consoleWorkspace`/`#consoleWorkspaceDetails` (`#consoleWorkspaceTitle`, `#consoleWorkspaceBadges`, `#consoleWorkspaceIssue`, `#consoleWorkspaceScenario`, `#consoleWorkspaceApproval`, `#consoleWorkspaceNote`, `#consoleBackButton`, `#consoleWorkspaceLegacyLink`).
- **Task list (`?view=tasks` or groups under Needs you):** grouped `Needs you` / `In progress` / `Done` (`[data-group-section]`, counts, hints); rows `[data-task-row][data-task-id][data-group][data-phase]` with title `[data-task-title]`, phase/pending/maker-checker/quorum/scenario/issue badges, goal/updated-or-created/time-unknown meta, and `Review` (`[data-action="review"]`, `data-task-id`, `data-approval-id` when a pending approval exists). Review opens the task + linked approval through the bridge (pinned, read-only, no auto-decision). Loading/empty/error states use `[data-state]` and `[data-empty]`. `Load more` (`#consoleLoadMore`) appears only when the Q2 page reports `hasMore` + `nextCursor`; the bridge appends pages. `Approver queue` / `My tasks` (`#consoleApproverQueueButton`) toggles and persists the approver-queue mode; role approvers default to the approver queue, env-allowlist approvers can enable it explicitly.
- **Needs you (`?view=needs-you`, default):** actionable approvals derived from the overview queue (state PENDING, safe IDs, unexpired/remaining > 0, task `pendingApprovalExecutable !== false`, deduped) enriched with task-list rows; rows `[data-needs-row][data-task-id][data-approval-id]` show approval/phase/quorum/partially-approved/maker-checker/scenario/issue badges, creator/remaining/time meta, and `Review` only (no one-click approve or fake rows). Empty states explain server actionability and link to Overview. No own maker-checker rows are invented; the server queue governs. When the overview queue is truncated the section shows `[data-needs-truncated]`; when the last overview refresh failed while old data is still displayed it shows `[data-needs-stale]`. Remaining time is rendered in a `[data-countdown="needs"][data-approval-id]` node and ticks in place without rebuilding rows.
- **Titles (no Goal JSON on list/Needs you):** `issueOrigin.title` → loaded/enriched detail `goal.instructionRef` first line (control-stripped, ~200 chars) → bounded detail cache (`taskId+rev`, concurrency ≤ 4, only visible tabs, failures cached, limit 100) → `clientTaskId`/`taskId`; missing becomes `Task <id>`/`Untitled task`. Detail reads are GET-only `/v1/tasks/{id}`, never fan out every 2s (cache hit until rev changes), and are skipped while hidden. No instruction body is rendered on list/Needs-you surfaces.
- **Overview (`?view=overview`):** read-only metrics from the bridge overview: tasks total/24h/7d, maker-checker, issues linked, approvals pending/partially approved/decisions recorded, actionable queue/length/limit/truncated/project pending, nodes online/offline, notifications, evidence bundles/handoffs, phase distribution (only real `byPhase`; no derived SOP stages), `generatedAt`, approver access hints. Stale (error + last data), loading, error-with-retry (`#consoleError`/`#consoleRetry`), empty note (`[data-empty="overview"]`) and refresh (`#consoleRefreshOverview`) are explicit; no writes.
- **Nodes (`?view=nodes`):** read-only P1 project nodes (`#consoleNodes`, `[data-node-id]`, online/offline, harness, capability, last seen) with refresh/error/empty states; no node selection/writes.
- **Settings (`?view=settings`):** trusted identity (mode/actor/roles/projects/role source/group prefix) or dev actor switch, project, language, theme (light/dark/system), auto-refresh, approver queue, clear local preferences, storage-unavailable notice; `#consoleSettingsProject`, `#consoleSettingsAutoRefresh`, `#consoleSettingsApproverQueue`, `#consoleActor`/`#consoleApplyActor`, `#consoleClearPrefs`, `#consoleSettingsNotice`.
- **Advanced (`?view=advanced`):** explains the legacy bridge, links to the full `?legacy=1` console (`#consoleAdvancedLegacyLink`), opens the legacy create form, and refreshes all data. No raw JSON or fake feature claims.
- **Workspace (`console-workspace`):** Review/deep link opens a console topbar + workspace header (title, phase/goal/maker-checker/approval badges, issue anchor, scenario, approval/quorum context, localized task/approval meta, creator/IDs/rev/time, deep-link notice) with the legacy task, handoff, Q6, control, takeover, steer, goal/P3 and approval cards embedded directly below; legacy topbar and nodes/create/tasks/overview/log sections are hidden via console-scoped CSS while legacy IDs stay intact. The embedded legacy cards keep their **original light surface** and are labelled `#consoleLegacySurfaceLabel` ("Legacy operation cards — original light surface (Stage 3 migration)"); they remain English/dense until Stage 3. Pending indicators are not duplicated: when an approval is open the pending count badge is omitted and a localized `Approval <kind> · <state>` badge + approval context carry the state (server enum kind/state codes remain in `data-*` attributes; `workspaceStatePending/Decided` labels localize PENDING/DECIDED). Back (`#consoleBackButton`) returns to the list; `?task=&approval=` opens the workspace automatically with the approval pinned and no auto-decision. **Context isolation:** `openTask` clears prior task/approval state, drops non-pinned stale approval inputs, validates that an explicitly requested approval belongs to the task (`APPROVAL_TASK_MISMATCH`), and reports failures as `{ok:false, error}`; `openApproval` loads and validates the owning task; `clearSelection` is called on New task/Back/project change. Console rendering ignores bridge task/approval objects whose `taskId`/`approvalId` do not match the workspace. **Errors:** workspace load failures render `#consoleWorkspaceError[data-workspace-error]` (`INVALID_DEEP_LINK` for unsafe/empty deep links, `APPROVAL_TASK_MISMATCH`, or `LOAD_FAILED`) with Retry (`#consoleWorkspaceRetry`, omitted for invalid links) and Back; invalid deep links strip `task`/`approval` from the URL and keep the error visible, while valid failing links retain the URL for retry. Legacy card actions (A3 decisions, P3, P4, takeover, steer, Q6, copy links) operate through the unchanged legacy engine.
- **Create (`?view=create` / New task):** opens the Stage 1B natural-language wizard inside the normal console shell (sidebar/topbar + `#consoleWizard`); the legacy create form is no longer the console main path and remains reachable through Advanced / `?legacy=1`. See "Create wizard (Stage 1B)" below for steps, selectors, preflight, key matrix, fallback and limits.
- **Single auto-refresh owner:** the console owns one 5-second scheduler (`autoRefresh` default on, persisted) that calls `bridge.refreshAll()` (health check + task/approval/list/overview refresh) only while the tab is visible; legacy auto-refresh is forced off in console mode and its checkbox hidden (`auto-refresh-label`). A 500ms in-memory snapshot poll re-renders only when the snapshot signature changes. **Focus/scroll stability:** `generatedAt`, `serverTime`, `remainingSeconds`, `expiresAt`, `ageSeconds` and countdown fields are excluded from list/overview/needs signatures; `renderApproval`, `renderTaskApprovals` and `renderApprovalAlert` keep their existing DOM when the approval id/rev/state/decisions/executable/choices are unchanged and tick countdown text (`[data-approval-countdown]`) in place; console needs/workspace countdown nodes (`[data-countdown="needs|workspace"]`) tick in place on the 500ms poll; `#consoleOverviewGeneratedAt` updates in place; any unavoidable console view/workspace rebuild captures and restores visible focus + scroll. This keeps keyboard focus on Review/ACCEPT and preserves input values/scroll across >5s refresh cycles without a second polling owner. Hidden tabs pause both timers and no log spam is introduced (bridge refresh calls are silent).

## Create wizard (Stage 1B)

`?view=create` (or New task) mounts `#consoleWizard` in `#consoleView` inside the normal console shell. It never requires Goal JSON, never auto-creates, and never expands permissions; all writes happen only when the user presses **Create task** (`#wizardCreateButton`) after checking `#wizardConfirmCreate`.

### Wizard entry, query hooks and selectors

- **Query hooks:** `?view=create`; optional initial `?scenario=<controlled-fix|dual-approval|frontend-change|read-only-query>` (applies only when no local draft exists) and `?step=1..4` (step > 1 is honoured only when a requirement is present from a restored draft or the scenario prefill). `step` is updated with `history.replaceState` on Next/Back/stepper; `scenario` and `step` are removed when leaving the wizard or opening a created workspace. Steps can also be clicked directly (`[data-wizard-step="1..4"]`, 1 always; 2+ require a non-empty requirement) and the golden path should use buttons/clicks. `?lang=`, `?theme=`, `?project=` apply as elsewhere.
- **Root/stepper/panels:** `#consoleWizard`; stepper `[data-wizard-step="1|2|3|4"]` (`aria-current="step"`, `data-complete`); panels `[data-wizard-panel="1|2|3|4"]` (all rendered; inactive ones hidden; no duplicate IDs: step-2 preflight is `#wizardPreflight`, step-4 preflight is `#wizardPreflight4`). Step titles/subtitles use `wizardStep*` i18n strings; step labels are visible text (no aria-label/visible-text mismatch).
- **Step 1 (describe):** `#wizardRequirement` (textarea, maxlength 8000, `data-wizard-field="requirement"`; multiline natural language is first-class — newlines/tabs are preserved, CRLF is normalized to LF, and only other C0 controls/DEL are rejected with `wizardErrRequirementControlChars`), `#wizardRequirementCount`, `#wizardExamples` with `[data-action="wizard-example"][data-example="1|2|3"]`, scenario cards `[data-scenario-pack="pack|custom"][data-pack-id="<pack or empty>"]` with select buttons `[data-action="wizard-select-scenario"]`, compile button `#wizardCompileButton` (`data-action="wizard-compile"`), status `#wizardCompileStatus` (`data-tone="ok|error"`), fallback banner `[data-compiler-fallback="true"]`, restored-draft notice + `[data-action="wizard-discard-draft"]`, Next `#wizardNext1`, Cancel `[data-action="wizard-cancel"]`.
- **Step 2 (confirm):** groups `[data-clause-group="allow|deny|requirements|acceptance"]`; cards `[data-clause-card]` carrying unique `data-clause-id` (one per card; edit/delete buttons use `data-clause-target` instead so `[data-clause-id]` is not duplicated per card); controls `[data-action="wizard-edit-clause"|"wizard-delete-clause"|"wizard-add-allow"|"wizard-add-deny"|"wizard-edit-requirement"|"wizard-delete-requirement"|"wizard-add-requirement"|"wizard-add-acceptance"|"wizard-remove-acceptance"]`; inline editor `[data-clause-editor="allow|deny|requirements"]` with `[data-clause-field]` inputs and `[data-action="wizard-save-clause"|"wizard-cancel-edit"]`; questions `#wizardQuestions` with `[data-question-id]` (answer = `[data-action="wizard-edit-requirement"]` → edit requirement → recompile; questions are never stored/auto-answered); compiler warnings `#wizardCompilerWarnings`; preflight `#wizardPreflight` (`data-state="ok|blocked"`, items `[data-preflight-item][data-severity="error|warning"][data-code]` and fix buttons `[data-action="wizard-fix"][data-step][data-target]`); Add acceptance input `#wizardAddAcceptanceInput`; recompile `#wizardRecompileButton`; Back `#wizardBack2`; Next `#wizardNext2`.
- **Step 3 (execution):** explicit harness selection comes first: `#wizardHarnessSection` (`data-wizard-harness`, `data-harness-selected`) with a `role="radiogroup"` of Codex/Claude options `#wizardHarnessCodex` / `#wizardHarnessClaude` (`[data-harness-radio]`, `[data-harness-option]`, initially none selected; a restored explicitly chosen custom value renders as a third option), guidance `#wizardHarnessHint` and `#wizardHarnessChangeHint`; runner guidance appears only under `#wizardNodeNone`/`#wizardNodeNoneGuidance` when no compatible node exists. Nodes are **not fetched or auto-selected until a harness is chosen**; while empty, `#wizardHarnessRequired` ("Select a harness first to see matching nodes.") is shown, `#wizardNext3` is disabled, and `#wizardNextBlocked` explains why. After selection, `#wizardNodes` `data-wizard-nodes` loads; node cards `#wizardNodes [data-node-id]` with `data-node-online`, `data-node-compatible`, `data-node-disabled`, `data-node-selected`, `data-node-recommended`, per-node reason `[data-node-reason]`, and select buttons `[data-action="wizard-select-node"][data-node-choice="<id>"]`; status `#wizardNodeStatus` (`data-online-compatible`), retry `[data-action="wizard-retry-nodes"]`; when no node is online/compatible, `#wizardNodeNone` explains the reason and `wizardHarnessRunnerGuidance` tells the reviewer to start a runner with `--harness codex` / `--harness claude` (the selected harness is never silently replaced by codex). Switching harness clears the selected node, resets compatibility and reloads nodes for the newly chosen harness. Policy box `#wizardPolicyBox` (`data-policy-source="scenario|custom|standard"`, read-only scenario notice `[data-policy-readonly="true"]`, custom `#wizardMakerChecker` + `#wizardRequiredApprovals` 1–5); collapsed advanced execution `#wizardAdvancedExecution` keeps `#wizardMode`, `#wizardCapability`, `#wizardSop` (harness is no longer under Advanced); Back `#wizardBack3`; Next `#wizardNext3`.
- **Step 4 (review/create):** `#wizardSummary` sections `[data-summary-section="requirement|execution|policy|idempotency"]`; node readiness (`[data-node-readiness="loading|error|blocked"]`, summary `[data-node-summary]` shows loading until the P1 node list settles and only names an online+compatible selected node; Create is disabled until then); client task id `#wizardClientTaskId`; key preview `#wizardKeyPreview`; confirmation checkbox `#wizardConfirmCreate`; Create `#wizardCreateButton` (`data-action="wizard-create-task"`, disabled until preflight is clean, the selected node is online+compatible **and** confirmation is checked; clicking while nodes are unsettled re-fetches and re-validates instead of posting an offline node); error block `#wizardCreateError[data-create-error-code]` with retry `[data-action="wizard-create-task"]` and, for `KEY_REUSED`, `#wizardNewClientTaskId` (`data-action="wizard-new-client-task-id"`); collapsed `#wizardAdvancedJson` with `#wizardGoalJson`, `[data-action="wizard-import-json"|"wizard-export-json"]`, `#wizardJsonError`, `#wizardJsonNotice`, unknown-field note `[data-json-unknown="true"]` (the author display rules do not override native closed-`<details>` hiding: `.ac-wizard-json:not([open]) > .ac-wizard-json-body { display:none !important }`, so the Goal JSON body has zero height until the drawer is opened); Back `#wizardBack4`. No auto-submit exists on any step.

### Compile, model, preflight and policy

- **Compile:** direct `POST /api/v1/goals/compile` through `bridge.api` (never legacy `compileGoalCandidates`, no `currentTask` dependency). Typing schedules one compile 700ms after the last change; the manual button compiles immediately; requests are sequence-guarded (`compileState.seq`), stale responses are ignored, a 15s timeout/any failure keeps the input and switches to the structured fallback editor (`fallbackDraft` infers AC/source refs and never adds clauses). Compile bodies are `{requirement}` initially and `{requirement, baseGoal, acceptanceRefs}` on recompile; **top-level `sourceRefs` is never sent as Goal objects** (the compile API accepts strings only); `baseGoal` carries `{ref, locator}` objects losslessly.
- **Lossless Goal model:** `core/goal.js` keeps every clause field (`clauseId`, `sourceRef`, `subject`, `polarity`, `objectRef`, `action`, `phase`, `conditions`, `exceptions`, `confirmedBy`, `verification`), `sourceRefs` objects, `acceptanceRefs`, `sopRef`, requirement guidance clauses, compiler candidates metadata, and unknown extension fields at Goal/clause/sourceRef level. Unknown fields are preserved in the local draft and JSON export but are **blocking preflight errors** until removed, so nothing is silently dropped or sent to the strict contract.
- **Preflight (blocking, deterministic, with fix links):** allow+deny conflict, absolute path, `..` traversal/unsafe path, allow outside the selected scenario template's allowed paths, duplicate objects (normalized), duplicate clause IDs, unmapped/ambiguous/wildcard-allow object refs, missing acceptance refs, missing/invalid source refs, invalid clause fields/subjects/polarities/lists, no clauses/requirements, unknown strict fields, missing node/client id on create. Unresolved questions and must-satisfy guidance are explicit non-blocking warnings; questions are not auto-answered or persisted. Fix buttons route to Step 1/2/3/4 or open the Advanced JSON drawer.
- **Step 2 grouping:** allow/deny → Goal `allow`/`deny`; compiler `REQUIREMENT` candidates → 必须满足/guidance (shown in summary, not sent as strict Goal clauses); acceptance refs → `acceptanceRefs` (AC01/AC02 inferred from the requirement when the compiler omits them; the user can add/remove refs). Source quote/span, EXPLICIT/IMPLIED, confidence and rationale are shown for compiler-derived clauses/candidates. Inline edit/add/delete mutates the draft losslessly (unknown fields on edited clauses are retained and continue to block until removed).
- **Scenario templates:** cards show risk, description, approval policy and acceptance note; selecting one prefills the requirement, allow/deny clauses, acceptance/source refs from `goalTemplate` and binds the pack; allow paths outside the template's allow list are blocked. Scenario policy is read-only (`maker-checker` + required approvals from the pack); **no `approvalPolicy` override is sent** and custom maker-checker flags are ignored. Selecting Custom restores the pre-pack custom draft snapshot when available. **Recompiling a scenario draft** (`#wizardRecompileButton`, including after restoring a pack draft) runs the compiler for questions/warnings/guidance but keeps the template's allow/deny scope authoritative: `scopeGoalToScenario` (`core/goal.js`) retains the template clauses (preferring in-scope user edits on the same object), keeps only in-scope manual/compiler ALLOW clauses, drops compiler ALLOW candidates outside the template's allow paths and any DENY that would conflict with a template allow, and appends a `SCENARIO_SCOPE_FILTER: dropped out-of-scope compiler clause(s) …` compiler warning (`#wizardCompilerWarnings [data-compiler-warning]`). Normal dual-approval recompile and restored-pack recovery therefore stay at 0 preflight errors (verified: allow `C-ALLOW-1 path:web/index.html`, deny `C-DENY-1 path:ac/store.py`, AC01; `path:frontend` dropped with warning).
- **Nodes (explicit harness):** no harness or node is ever defaulted (new tasks start with `execution.harness=""`, `harnessExplicit=false`, `selectedNodeId=""`; `defaults.harness`/`defaults.nodeId` are ignored for new drafts). The harness radio selection is an explicit user choice (`harnessExplicit=true`, `harnessSource="explicit"`): **only after** it is chosen does the wizard call `GET /v1/projects/{p}/nodes` and `GET /v1/projects/{p}/nodes?harness=<h>&requiredMode=<m>`; online+compatible nodes are selectable, offline/incompatible nodes are disabled with reasons, and the first online compatible node is recommended/auto-selected (an existing valid selection for the same harness is retained). Switching harness clears `selectedNodeId`/`execution.nodeId`, resets node state and reloads the list; if no node matches, `#wizardNodeNone` states the reason and the runner guidance names `--harness <selected>` (never a silent codex fallback). Mode/capability/SOP remain under Advanced; changing mode clears node selection and refetches compatibility only when a harness is chosen. On Step 4 a missing harness shows `#wizardHarnessRequired` / `data-node-readiness="blocked"` + Step-3 fix link and disables Create; a missing/invalid node blocks Create with guidance; the summary never shows the legacy default `N3`. Drafts with an explicit marker (`execution.harnessExplicit === true` or `harnessSource === "explicit"`) restore the selected harness/node; old drafts without the marker clear harness/node and return to Step 3 for reselection (`wizardHarnessReselect`). No synthetic nodes are invented. The Stage 2 web console consumes Q9/Q10 for existing/created tasks but does **not** expose an SOP catalog/definition browser in the wizard (the GET `/v1/sops*` routes are allowlisted for read-only consumers); `sopRef` is still sent as configured, and unknown refs degrade to `UNSUPPORTED_SOP_REF`.
- **Create + keys:** single primary "Create task"; confirmation checkbox required; **harness is required** and carried explicitly (`body.harness` = user-selected value; `buildCreateRequest` returns `HARNESS_REQUIRED` and `submitCreate` never POSTs while harness is empty). Custom keys: `ui-task:<id>` (standard), `ui-task:<id>:maker-checker:required` (N=1), `ui-task:<id>:maker-checker:required:approvals:N` (N=2–5; body `approvalPolicy: {makerChecker:true}` or `{makerChecker:true, requiredApprovals:N}`); scenario keys: `ui-task:<id>:<packId>:<packVersion>` (body carries `scenarioPackId` + `scenarioPackVersion`, no `approvalPolicy`). Body fields: `clientTaskId`, `projectId`, `nodeId`, `harness`, `mode`, `capabilityRef`, `sopRef`, `goal` (+ scenario or approval fields as above). `KEY_REUSED` offers "Use new client task id" (rotates id/key, keeps goal/draft, resets confirmation); 400/403/network errors preserve the form, draft and idempotency key for safe retry. Step 4 always resolves the node list and never sends the legacy default offline node; a click while nodes are unsettled re-fetches/re-validates first. On success the wizard clears only its local draft and opens the new task workspace (`?task=`); it never auto-decides approvals.
- **Draft:** only `console/core/prefs.js` stores a structured draft (`requirement`, structured Goal, requirements, execution/policy selections, scenario binding, clientTaskId, step, fallback flag) under `ac.ui.v1.<actor>.<project>.draft`; questions/warnings/compiler candidates/server responses are never persisted. Drafts restore on re-entry without clobbering non-empty input, are actor+project scoped, and are cleared on success or Discard. Confirmation is never persisted.
- **Restored drafts:** a restored draft is deliberately **unverified**: `restoreDraft` sets `compiler.source="restored"`, `compiler.ok=false`, `unverified=true`, clears `compiledRequirement`, and sets `needsRecompile=true`. Step 1 shows `wizardDraftUnverified` ("Restored draft — unverified. Recompile to refresh compiler questions/warnings before creating.") and preflight blocks with `RECOMPILE_REQUIRED` (fix button `data-target="recompile"` → Step 2 `#wizardRecompileButton`) so a draft that previously had unresolved questions/warnings cannot silently create; `buildCreateRequest` returns no request until a fresh compiler/fallback attempt runs. Restored fallback drafts stay unverified with the fallback banner and never display "Compiled: 0 clauses". Recompile preserves manually added `req-manual-*` must-satisfy guidance while refreshing compiler clauses (duplicate ids are not added twice). Draft restoration also preserves safe unknown Goal extension fields (`evidenceRefs`, etc.) — they remain blocking preflight errors on create until removed.
- **Keyboard/focus:** panels `#wizardPanel1..4`, headings `#wizardStepHeading1..4`, error blocks (`[data-step-error]`, `#wizardCreateError`), preflight (`#wizardPreflight`/`#wizardPreflight4`), compile status `#wizardCompileStatus` and fallback banners are focus targets; Next/Back/stepper focus the target `[data-wizard-panel]`, blocked Next focuses `#wizardPreflight` or the visible error block, compile failure focuses `#wizardCompileStatus`, create failure focuses `#wizardCreateError`; focus restoration skips hidden panels/closed drawers/disabled controls (and never restores to a hidden Next/Back button). Direct stepper jumps to 3/4 trigger `loadNodes()`; loading states expose an immediate retry button so a slow node list can never get stuck on "Loading nodes".
- **Fallback/limits:** compiler failure/timeout (or abstention) keeps the requirement and opens manual structured editing (add clauses/acceptance; recompile retries); creation is still gated by the same preflight. Compiler-fallback status is shown as an error/fallback notice (never "Compiled: 0 clauses"). New task is no longer the legacy create form in the console; the legacy form remains via Advanced/`?legacy=1`. The wizard does not claim SOP stages, evidence progress, AI thinking, permission expansion or fake permissions; the coordinator remains authoritative for validation/policy/approvals/execution. Advanced JSON is collapsed by default and never required; JSON import accepts any object and blocks unknown fields rather than dropping them.

### Stage 1 review fixes

- **Multiline requirements:** `
` and `	` are allowed in requirements/instructionRef (CRLF normalized; other C0/DEL rejected), source/ref/acceptance preflight unchanged; `summarizeDraft`/create requests preserve multiline text and UI summaries render `white-space: pre-wrap`.
- **Stale approval/task context:** documented under Workspace/Context isolation above. Browser checks cover Review `approval-5`/`task-7` → Back → Done → Review `task-4` (no approval-5, no ACCEPT/RETURN, bridge `currentApproval` null), New task → create (legacy approval input/card/choices cleared), cross-task `?task=task-4&approval=approval-5` (`APPROVAL_TASK_MISMATCH` error, no approval/choices), invalid/unsafe deep links (`INVALID_DEEP_LINK`, URL cleaned, Back), and missing task/approval (`LOAD_FAILED`, Retry then Back). A3 remains server-authoritative; no auto-decision is introduced.
- **Focus/scroll under auto-refresh:** >5s browser checks assert the same focused Review button node, the same focused ACCEPT button node (legacy approval card not replaced), preserved steer/project input values/focus, unchanged scroll position, and in-place countdown updates for needs rows/workspace approval and legacy callouts.
- **Restored draft honesty:** unverified status + `RECOMPILE_REQUIRED` gate described above; tests cover restoring a question draft, blocked Next/Create, recompile restoring questions, fallback status wording, and manual-requirement preservation.
- **Console accessibility:** `#consoleNotice` is `role="status" aria-live="polite" aria-atomic="true"`; the skip link targets `#consoleMain` or, in a workspace, focuses the workspace error/title (workspace shell is focusable); project input ignores Enter during IME composition and Escape inside editable fields no longer exits a workspace (Escape on the workspace title still does); `?legacy=1&lang=zh` sets `html lang="zh"`; `#consoleNewTask` and `#consoleLegacyLink` carry accessible names at ≤1120px where their visible topbar labels are hidden; unknown identity modes disable actor switching and explain it in Settings.
- **Deferred P2/debt:** dark-console workspace legacy cards keep their original light palette and are labelled with `#consoleLegacySurfaceLabel` (Stage 3 migration debt, not a theme bug); legacy cards stay English; legacy <44px controls remain a Stage-3 exemption; the ops harness's retryable static-asset health check remains a documented no-op safety net. Actor switching is dev-only; trusted-header fixtures do not exercise it (it is covered by the `client_behavior.cjs` bridge test which asserts actor-scoped overview reload). Error/offline screenshot coverage and provenance/capability-matrix/deferral-register updates remain ops task-126.

### Stage 2: SOP progress + evidence (read-only)

- **TaskSummary list N+1 removal:** `GET /api/v1/tasks` now always carries
  `instructionPreview` (first line of the current goal instruction, ≤200 chars,
  null when absent) and `pendingApprovalCount` (effective PENDING approvals,
  including partial quorum/expiry; old DB → 0). The console title order is
  `issueOrigin.title → instructionPreview → loaded detail → bounded detail
  cache → clientTaskId/taskId`; `[data-title-source]` reports
  `issue|preview|cache|detail|id`. Rows with an issue title or preview are not
  fetched through the detail cache (verified: 0 `GET /tasks/{id}` calls for
  summary-only list rows); remaining rows still use the bounded, rev-keyed
  cache. Row attributes `[data-pending-count]` (numeric) and
  `[data-pending-executable="true|false|unknown"]` are exposed; a zero
  summary count is reported as not executable, while a positive summary-only
  count has unknown executability — so the console never prints "Action
  needed" or offers a one-click approval claim; Review opens the task and the
  legacy auto-discovery/A3 flow remains authoritative. Legacy list rows keep
  task-id titles and issue badges; cursor Load-more/ordering are unchanged.
- **Panels & placement:** `#consoleWorkspacePanels` sits inside
  `#consoleWorkspace` above the embedded legacy cards and is hidden on
  create/invalid or failed task/approval loads. It contains
  `#consoleSopPanel` and `#consoleEvidencePanel`; both are read-only (the only
  buttons are retries) and render text via `textContent`/`el()` (no HTML).
- **SOP progress (`#consoleSopPanel`):** fetched from
  `GET /api/v1/tasks/{taskId}/sop` (no query params; default run/current goal)
  on workspace open and once per existing 5s workspace refresh (coalesced,
  in-flight deduped, skipped while hidden, 1.2s throttle, no 500ms-poll fetch;
  task switch resets state and a seq/taskId guard drops stale responses; retry
  buttons force an immediate refetch; Q9 and Q10 are independent). Header shows
  title, source badge `#consoleSopSourceBadge[data-source="sop-projection|sop-unavailable|sop-loading|sop-error"]`, state badge
  `#consoleSopStateBadge[data-sop-state]`, and panel attributes
  `data-sop-state`, `data-sop-profile`, `data-sop-degraded`,
  `data-sop-loading`, `data-sop-error`, `data-sop-stale`. `#consoleSopContext`
  shows Q9 profile/sopRef/plan/run/evaluatedAt (UTC)/factsCursor only. Stage
  rail `#consoleSopStages` renders **only** Q9 `stages` in returned order
  (S00–S80 when present) with `[data-stage-id][data-stage-state][data-stage-index][data-tone]`
  and localized `[data-stage-state-label]`; no stage names/IDs, percentages or
  ETAs are hardcoded. `UNVERIFIED`, `NOT_OBSERVABLE`, `NOT_STARTED` and unknown
  states use warning/idle (dashed) styling, never the green done tone; S20 is
  `NOT_OBSERVABLE`, and per-exit statuses (`[data-exit-evidence][data-exit-status]`)
  keep UNVERIFIED distinct from PASS. Current stage
  `#consoleSopCurrentStage[data-stage-id][data-stage-state]` (with attempt) is
  highlighted in the rail via `aria-current="step"`. Gates
  `#consoleSopGates` render `[data-gate-id][data-gate-status][data-gate-kind][data-gate-from][data-gate-to]`
  with PASS/WAITING/FAIL/UNKNOWN/CONFLICT/NOT_APPLICABLE labels, refs and
  reasonCode; evidence refs render `[data-sop-evidence-ref][data-evidence-kind][data-evidence-id][data-evidence-status]`.
  `allowedActions` render as non-interactive list items
  `[data-sop-action][data-action-id][data-actor][data-available]` plus
  `#consoleSopActionsNote` ("Advisory only — not buttons or authorization");
  no new write buttons, authorization or optimistic stage transitions exist.
  Degraded/legacy states show `#consoleSopDegraded[data-degraded-code]`
  with explicit copy ("SOP progress unavailable (legacy). No plan is pinned for
  this task; task phase and approvals remain authoritative." / unsupported
  variant) and no stage/gate/action sections; `BLOCKED`/`CONFLICT` show
  `#consoleSopBlockedReason[data-blocked-code]`. Initial load failure without
  data renders `#consoleSopError[role="alert"]` + `#consoleSopRetry`
  (`data-action="retry-sop"`); a failed refresh with data keeps the last
  projection marked `#consoleSopStale` with an inline retry. `#consoleSopLoading`
  covers loading; `[data-sop-truncated]` notes defensive bounds (≤64 stages/
  gates/refs, ≤32 actions, ≤16 exits, ≤8 gate refs).
- **Evidence & acceptance (`#consoleEvidencePanel`):** fetched from
  `GET /api/v1/tasks/{taskId}/evidence-bundles` with the same refresh/seq/dedupe
  rules (no `runId`/`limit` query → coordinator default current-run/current-goal;
  no prior-run mixing). The newest bundle (`bundles[0]`) renders as
  `#consoleEvidenceLatest[data-bundle-id][data-run-id][data-goal-version][data-plan-ref][data-workspace-rev][data-acceptance-eligible][data-created-at]`
  with `#consoleEvidenceEligibility[data-eligible="true|false"]` ("Acceptance
  eligible"/"Not acceptance eligible"; never claimed without a bundle), short
  digest `[data-evidence-digest]` (full in `title`), run/plan/workspaceRev/
  goalVersion/createdAt (UTC), and bundle count. Assertions render grouped by
  status in `#consoleEvidenceAssertions` (`[data-assertion-group="PASS|FAIL|UNKNOWN"][data-group-count]`,
  count badges `[data-assertion-count]`, rows
  `[data-assertion-id][data-assertion-status]` with
  `[data-assertion-expected]`/`[data-assertion-actual]` in `white-space: pre-wrap`
  and source/evidenceRef/verifier; expected/actual/source/refs/verifier/id are
  bounded defensively to ≤500 chars; unknown statuses map to UNKNOWN, never
  PASS). Unresolved/missing lists (`#consoleEvidenceUnresolved`,
  `#consoleEvidenceMissing`) render only when non-empty; `[data-evidence-truncated]`
  covers `truncated`/defensive caps (≤20 bundles, ≤500 assertions, ≤32 items);
  empty/legacy Q10 (`bundles: []`) shows `#consoleEvidenceEmpty` ("No evidence
  bundles for this task yet.") and keeps eligibility unknown. Initial failure
  renders `#consoleEvidenceError` + `#consoleEvidenceRetry`
  (`data-action="retry-evidence"`); stale-with-data shows `#consoleEvidenceStale`
  + inline retry. Only allowlisted Q10 fields are retained/rendered — raw
  artifact bytes, manifests, previews and unknown fields are dropped, and no
  raw workspace/artifact content is displayed. No fake PASS/percentages.
  Q10 additively exposes `contentRef/contentDigest/contentSizeBytes/
  contentKind/contentMediaType` for every bundle and assertion; the full
  immutable artifact is available from Q13
  (`GET /api/v1/tasks/{taskId}/evidence-artifacts/{contentRef}`) with
  `ETag`/`X-Content-Digest`/`X-Content-Kind` headers. The trusted proxy and
  Caddy allow only GET on that exact 64-hex path and forward those integrity
  headers. The evidence panel keeps the bounded Q10 fields as its inline
  summary and adds **Open full JSON** / **Open bundle JSON** links
  (`[data-assertion-content-ref]` / `[data-bundle-content-ref]`) that open Q13
  in a new tab; malformed content refs are dropped by the normalizer. The full
  JSON is not rendered inline in the panel (still bounded text only).
- **Read-only/authority guard:** Q9/Q10 are read-only SELECT projections; the
  web client never writes SOP/plan/stage/gate/evidence state, never adds stage
  transition endpoints, and never treats `allowedActions` as authorization.
  Server A3/P3/P4/P5/P6, approvals and evidence/execution authority remain
  unchanged. List stays phase-derived (no SOP fetched for list rows); Q9 current
  stage appears only in the workspace panels. Q9/Q10 200 payloads map to:
  `ACTIVE`/`DONE`/`BLOCKED`/`CONFLICT` with the Q9 stages/gates as-is;
  `LEGACY_UNAVAILABLE`/`UNSUPPORTED_SOP_REF` with `degraded` copy; malformed
  payloads render the error/retry state instead of fabricating a state.
- Browser checks exercise active, pending, completed and legacy tasks, including the unavailable and retry states.

### Stage 2 review fixes

- **Auto-refresh keeps panel DOM/focus/selection:** Q9/Q10 5s refreshes no longer
  rebuild the SOP/evidence panels wholesale when normalized content is
  unchanged. `sopContentSignature` (`core/sop.js`) excludes the volatile
  `evaluatedAt`/`factsCursor`/`taskRev`, and `evidenceContentSignature` covers
  only displayed bundle content; `renderWorkspacePanels` compares the rendered
  key (`panelRenderSignature` incl. task, locale, stale/error state) and skips
  `replaceChildren` when it matches. Volatile `[data-evaluated-at]`/`[data-facts-cursor]`
  text and loading/stale attrs are updated in place. A background refresh keeps
  an existing error/stale panel visible while in flight (`retryingError`), so a
  focused `#consoleSopRetry`/`#consoleEvidenceRetry` (or inline stale retry)
  stays focused across failed refresh cycles; on recovery focus falls back to
  the panel (`sop-panel`/`evidence-panel`, `tabindex="-1"`).
- **Rebuild safety:** when content genuinely changes (stage/gate/assertion/bundle
  update), the panel is rebuilt but `capturePanelsSnapshot`/`restorePanelsSnapshot`
  preserve window scroll and focus/text selection using `data-focus-key`:
  panels (`sop-panel`/`evidence-panel`), stage items/titles
  (`stage:<id>`/`stage:<id>:title`), gates (`gate:<gateId>`), current stage
  title, assertion rows/pre (`assertion:<id>`, `:expected`, `:actual`), and
  retries (`sop-retry`/`sop-retry-inline`, `evidence-retry`/`evidence-retry-inline`).
  Selection restore maps the keyed ancestor + character offset; it is exact
  when no rebuild occurs and best-effort on a changed rebuild. Browser checks
  (browser tests) focus a stage item, select title text and scroll, wait >5.5s,
  and assert same node/focus key/selection/scroll with exactly one Q9 + one Q10
  request and no writes; unchanged content skips DOM replacement, a persistent
  503 keeps Retry focused, and recovery falls back to the panel. Changed-content
  rebuild restoration via `data-focus-key` is best-effort and was **not**
  independently verified by a committed browser check (deferred S2-D23).
- **i18n polish:** advisory actions no longer hardcode `USER · available/unavailable`;
  `[data-sop-action]` keeps `data-action-id`/`data-actor`/`data-available` and
  renders `User · available` / `User · unavailable` (en) or `用户 · 可用` /
  `用户 · 不可用` (zh) via `sopActorUser`/`sopActionAvailable`/`sopActionUnavailable`
  (non-`USER` actors render raw). `acceptanceEligibleKnown:false` (missing or
  non-boolean `acceptanceEligible`) now renders **Unknown**:
  `#consoleEvidenceEligibility[data-eligible="unknown"]` ("Eligibility
  unknown"/"验收资格未知") and `#consoleEvidencePanel[data-evidence-eligible="unknown"]`,
  never "Not acceptance eligible"; known `true`/`false` keep the existing copy.
- **Stage titles are contract data:** the pinned Q9/SOP contract currently has
  no localized title field, so
  stage/current titles are shown exactly as returned (the built-in
  `timeline-change@1` titles are Chinese). No stage names are hardcoded or
  translated. In the English UI, CJK contract titles trigger the transparent
  note `#consoleSopTitleNote[data-sop-contract-titles="true"]`
  (`sopTitleContractNote`: "Stage titles are supplied by the pinned SOP
  definition (contract data) and are shown as returned."); the zh UI does not
  show the note. Optional localized titles remain a contract follow-up
  (deferral registered by browser tests).
- **Review pending-row pinning:** TaskSummary list rows do not include
  `pendingApprovalIds`. When a row has no approval id (`[data-approval-id]`
  absent), clicking Review opens `?task=<id>` only; the legacy `loadTask`
  auto-discovery then loads the first pending approval in memory, so the
  workspace approval context, legacy card and choices appear (verified on
  `--stage2` task-7: URL `?task=task-7`, approval-5 auto-discovered, ACCEPT/
  RETURN shown, no decision POST/auto-decide; `#approvalId` filled and
  `#consoleSopCurrentStage` S70). Rows/deep links that do carry an approval id
  keep exact pinning (`?task=…&approval=…`); no new API fields are assumed.
  `?view=tasks` renders the TaskSummary rows used for list/Review checks;
  `?view=needs` renders the Needs-you approvals queue (rows carry pinned
  approval ids from the overview queue). No CTA is required for either direct
  route.
- **Contract compatibility (no client derivation):** coordinator Q9
  semantics render as returned: FINAL expired/revoked/superseded → `sopState
  ACTIVE` + current S70 `UNVERIFIED` + `#consoleSopBlockedReason[data-blocked-code]`
  (`APPROVAL_EXPIRED`/`APPROVAL_REVOKED`/`APPROVAL_SUPERSEDED`) + FAIL gates +
  no advisory actions; A1 expiry/revocation in `WAITING_DECISION` → current S50
  `UNVERIFIED` + blocked reason + FAIL gates; `CONFLICT` → current null,
  UNVERIFIED stages/CONFLICT gates; lease-blocked → S10 `BLOCKED`/`UNKNOWN`
  later gates; E-S20-S30 `UNKNOWN`. Q10 additive truncation flags
  (`contentTruncated`, `projectionTruncated`, `assertionsTruncated`,
  `unresolvedEffectsTruncated`, `missingAssertionsTruncated`,
  `truncatedFields`) are ignored safely by the normalizer/UI — existing
  `truncated` (page/bundle count), ≤500-char text and ≤500-assertion bounds are
  still surfaced; newlines in bounded text are preserved.
- **Known limits/deferrals:** localized SOP stage titles are not available in
  the pinned contract (dark/zh/en UI shows contract titles + en note; deferred);
  Q10 additive truncation markers are not individually rendered (deferred);
  `?view=tasks` is the TaskSummary/Review list surface while `?view=needs` is
  the Needs approvals queue; pending-row Review auto-discovery depends on the
  server's deterministic sorted pending approvals for the task; best-effort
  selection restore on changed rebuilds is limited to keyed ancestors (stage/
  assertion/pre); Stage 2 focus/selection browser checks are added in browser tests.

### Stage 3A: native task workbench

The default workspace is a native console workbench built only from existing
APIs (`bridge` task detail/approvals/latestHandoff, `GET /v1/approvals/{id}`,
`POST /v1/approvals/{id}/decisions`, `GET /v1/tasks/{id}/events?limit=100`,
`GET /v1/tasks/{id}/context-manifests?limit=100`, `POST /v1/tasks/{id}/hold`).
No backend/contracts/Caddy route is added.

- **Placement & visibility:** inside `#consoleWorkspace` after the header, in
  order: `#consoleWorkbenchOverview[data-wb-section="overview"]`,
  `#consoleWorkspacePanels` (Stage 2 SOP/evidence, unchanged selectors), then
  `#consoleApprovals`, `#consoleActivity`, `#consoleContextAudit`,
  `#consoleHandoff`. Legacy migrated cards remain in `#legacyShell` but are CSS
  hidden in native mode (`#legacyTaskSection`, `#legacyApprovalSection` incl.
  preview, `#legacyLogSection`, `#handoffCard`, `#contextAuditCard`, old
  `#consoleLegacySurfaceLabel`) while their DOM/text/buttons stay intact and
  keep updating through the bridge (no capability or auto-discovery regression).
  P3/P4/P6/steer legacy cards are wrapped in `#consoleLegacyControls`; **Stage
  3B now retires them from the native default** (see the Stage 3B section below):
  the wrapper is hidden unless the explicit legacy-cards fallback
  (`body.console-legacy-cards`, `#consoleLegacyCardsToggle`) or `?legacy=1` is
  used. Workspace actions keep `#consoleWorkspaceLegacyLink`
  (`?legacy=1`) and add `#consoleLegacyCardsToggle[data-wb-action="toggle-legacy-cards"][aria-pressed]`
  ("Show legacy cards"/"Hide legacy cards"): toggling adds
  `body.console-legacy-cards`, revealing migrated legacy cards + the legacy
  surface label as an explicit fallback while native stays. `?legacy=1` runs
  the untouched legacy path (native workbench absent; P3/P4/P6/steer and all
  legacy cards as before). Legacy fallback small-screen safety: approval
  summary/code/digest rows, handoff summary/sections and the legacy create-form
  policy labels wrap at narrow widths (≤560px) so `?legacy=1` at 390×844 has no
  horizontal overflow; desktop two-column layouts are unchanged.
- **Overview / derived status (`#consoleWorkbenchOverview`):** fields
  `[data-wb-overview="title|phase|goalVersion|runId|epoch|node|scenario|issue|creator|updatedAt|sopState|currentStage"]`
  come only from the task/Q9 row (updatedAt from task/list, or "Unknown");
  `#consoleWorkbenchDerivedNote` marks the derived blocks advisory.
  `#consoleWorkbenchWhereNow` uses Q9 currentStage when present, else the real
  task phase with an explicit "no SOP projection"/SOP state note;
  `#consoleWorkbenchWaitingFor` derives from blockedReason, effective PENDING
  approvals (including "waiting for you", maker-checker self-block,
  already-decided, non-executable, expired), terminal/HOLDING/run phases and
  "no effective pending approval"; `#consoleWorkbenchNextStep` prioritises
  resolve-blocked → review/decide (server choices) → wait for approvers →
  advisory Q9 `allowedActions` → done/terminal/holding → Q10 ineligible
  evidence → run/approval-state fallback. No AI/ETA/percentages or invented
  facts are shown; `#consoleWorkbenchBlockedReason[data-blocked-code]` surfaces
  Q9 blocked reasons (including `sopState ACTIVE` + `APPROVAL_*`).
- **Hold (P5):** the coordinator only allows RUNNING → HOLDING, so Hold is
  gated on `holdEligibility(task)` (`phase === "RUNNING"`).
  `#consoleHoldArea[data-hold-available="true|false"][data-hold-phase="<PHASE>"]`
  wraps the area. RUNNING renders the legend/note, `#consoleHoldForm`,
  `#consoleHoldReason` (default `manual policy hold`, value preserved across
  refreshes/errors) and `#consoleHoldButton[data-wb-action="hold"][data-primary="false"]`
  (secondary styling — no `ac-primary`); non-RUNNING initial phases replace
  the legend/note/form/button with `#consoleHoldUnavailable[role="status"][data-hold-phase]`
  explaining that Hold is only available while Running, so no enabled/primary
  Hold is offered. `#consoleHoldNotice[role="status"]` and
  `#consoleHoldError[role="alert"][data-code]` are gated with the form while
  RUNNING, but a server-accepted notice (e.g. phase now HOLDING) or the last
  error remain visible for feedback after a phase change; `submitWorkbenchHold`
  also refuses to POST when the phase is not RUNNING. Sends
  `POST /v1/tasks/{taskId}/hold` with `{expectedTaskRev: task.rev, reason}` and
  idempotency key `ui-hold:<taskId>:<rev>`; the button is disabled in flight and
  the UI never changes phase/rev optimistically — acceptance appears only after
  `bridge.refreshAll()` reloads server state. 409/412/404/403/400/401/network
  map to actionable localized errors (REV_CONFLICT → conflict refresh;
  INVALID_TASK_STATE → state refresh) and the refreshed state is shown.
- **Approvals (`#consoleApprovals`):** list rows from task detail
  `approvals[]` (newest first) render
  `[data-approval-row][data-approval-id][data-kind][data-state][data-effective-state][data-executable][data-selected]`
  and `[data-wb-approval="kindLabel|stateLabel|quorum|expiry"]`; kinds map to
  business labels (CORRECTION → "Correction required"/"要求纠正", FINAL →
  "Acceptance"/"验收"; raw kind stays in `data-kind`) and choices likewise
  (raw server choice in `data-choice`). Quorum uses the legacy rules
  (`required · count · remaining`, 1..5, synthesized DECIDED decision);
  expiry renders `[data-wb-countdown="approval:<id>"][data-wb-deadline]` with a
  500ms in-place countdown and expiry-triggered gating refresh. Selecting
  `[data-wb-action="select-approval"]` (or deep link `?task=&approval=`, Review
  from list/Needs) loads the native detail via `GET /v1/approvals/{id}` (bridge
  `openApproval` so hidden legacy state stays in sync) and pins
  `?task=&approval=`; pending-row Review without an approval id keeps the
  Stage 2 `?task=`-only URL and relies on legacy auto-discovery (documented
  below). `#consoleApprovalDetail` exposes
  `[data-approval-id][data-kind][data-state][data-executable][data-can-decide]`,
  metadata `[data-wb-detail="approvalId|kind|state|approvalRev|taskRev|boundDigest|executable|quorum|expiry"]`,
  short bound digest `[data-wb-bound-digest]` (full in `title`), maker-checker
  note `#consoleApprovalMakerCheckerNote[data-maker-checker="true"][data-can-decide="true|false"][data-self-blocked="false"]`,
  merged self-block warning
  `#consoleApprovalSelfWarning[data-self-blocked="true"][data-maker-checker="true"]`
  (the only warning for maker-checker self-block; no duplicate note), already-decided
  `#consoleApprovalAlreadyDecided[data-already-decided="true"]`, non-executable
  `#consoleApprovalNotExecutable[data-executable="false"]`, decisions
  `#consoleApprovalDecisions [data-decision-row][data-actor][data-choice]`
  (≤10 + overflow), loading `#consoleApprovalDetailLoading`, isolated detail
  error `#consoleApprovalDetailError[role="alert"][data-code]` +
  `#consoleApprovalDetailRetry`, and no-detail prompt `#consoleApprovalNoDetail`.
  **Maker-checker copy** says "decisions are enabled" only when `canDecide`;
  non-self actors who cannot decide (expired/decided/already-decided/
  non-executable/no choices) get blocked copy with the concrete reason, and a
  self-blocked creator sees a single merged warning (actor/creator + cannot
  self-approve) instead of two duplicate warnings. **Choices** render only from
  server `approval.choices` (`[data-choice]` buttons); they are disabled unless
  the approval is effectively PENDING,
  executable, not maker-checker self-blocked, actor has not already decided,
  and not in flight (`data-denial` carries `SELF_APPROVAL_FORBIDDEN` /
  `APPROVAL_ALREADY_DECIDED` / `NOT_EXECUTABLE` / `EXPIRED` / `IN_FLIGHT` etc).
  Empty server choices show `#consoleApprovalChoicesEmpty` (no buttons).
  Decision POST body is exactly legacy parity
  `{choice, expectedTaskRev, expectedApprovalRev, boundDigest}` with key
  `ui-decision:<approvalId>:<choice>:<approvalRev>:<taskRev>`; an in-flight
  guard allows one POST, disables choices/selects and shows
  `#consoleDecisionStatus` ("Submitting …", no optimistic state). Partial
  quorum PENDING shows `#consoleDecisionNotice[data-partial="true"]` with
  counts and refreshes the approval/task; final decisions show
  `[data-partial="false"]` only after `bridge.refreshAll()` + detail reload
  (the UI never sets APPROVED/DECIDED/DONE locally). Errors render
  `#consoleDecisionError[role="alert"][data-code]` with localized maps for
  SELF_APPROVAL_FORBIDDEN, APPROVER_NOT_AUTHORIZED, FORBIDDEN, 409
  already-decided/conflict/stale (incl. 412), NOT_FOUND, INVALID_REQUEST,
  UNAUTHENTICATED and network failures; conflict/forbidden/not-found refresh
  server state; the selected approval/state is retained for review/retry.
  **Error retention:** a failed detail load (deep-link 5xx/network, failed
  row-select, or a Retry that keeps failing) keeps the target id in
  `state.wb.selectedApprovalId`: the row stays `data-selected="true"` and the
  error + `#consoleApprovalDetailRetry` stay visible while `#consoleApprovalDetail`
  has no `data-approval-id` (no fallback to "Select an approval…").
  `#consoleDecisionStatus`/`#consoleDecisionError`/`#consoleDecisionNotice` are
  rendered outside the detail branch, so an accepted notice or mapped error
  remains visible even when a post-mutation refresh leaves the detail
  unavailable; if the follow-up detail load fails after a decision/hold
  refresh, the target row stays selected and `#consoleApprovalDetailError` +
  `#consoleApprovalDetailRetry` are shown alongside the accepted notice (Retry
  reloads the detail while the notice stays). Retry/failed-load errors carry
  `data-code="LOAD_FAILED"` (or `NOT_FOUND` for 404). On restart/5s refresh the
  selected detail updates in place;
  unchanged content skips rebuilds, and in-flight decisions are not clobbered.
- **Advisory preview:** `#consoleApprovalPreview[data-preview-state="none|ok|malformed"]`
  renders from `approval.boundFacts.preview` only with legacy bounds (≤24
  files, ≤60 diff lines/12k chars per file, ≤48k total diff chars), summary
  `[data-wb-preview="workspaceRev|baselineDigest|generatedAt|previewDigest|fileCount|additions|deletions|truncated|redactions|schemaVersion"]`,
  localized warnings `#consoleApprovalPreviewWarnings` (`[data-preview-warning]`),
  per-file `[data-preview-file][data-path][data-status][data-truncated][data-protected][data-outside-allow][data-binary]`
  with `<details data-wb-diff><pre data-wb-diff-text>` textContent-only diffs
  and truncated/binary/omitted notes, malformed
  `#consoleApprovalPreviewMalformed`, no-preview `#consoleApprovalPreviewNone`
  and the advisory `#consoleApprovalPreviewNote`. Never renders raw artifact
  bytes, manifests, secrets or raw `boundFacts`/preview objects.
- **Activity (`#consoleActivity`):** `GET /v1/tasks/{id}/events?limit=100`
  once on open, on manual refresh and when the task revision changes (never
  in the 5s poll unless rev changes; no storm). Renders newest-first
  `[data-activity-row][data-kind][data-event-id][data-seq][data-run-id]` with
  `[data-wb-event="kind|time|runId|goalVersion|seq|payloadRef"]` (UTC time),
  the explicit note `#consoleActivityNote` ("Outbox envelopes only —
  tool-call/payload details are not available"), loading/empty/error+retry
  (`#consoleActivityError` + `#consoleActivityRetry`), refresh button, and a
  bounded note when `hasMore`. Raw payloads are never requested/rendered and
  no events are invented.
- **Context audit (`#consoleContextAudit`):** `GET /v1/tasks/{id}/context-manifests?limit=100`
  with the same open/manual/rev-change refresh policy. Summary rows
  `[data-context-row][data-manifest-id]` with
  `[data-wb-context="manifestId|goalVersion|runId|commandId|planRef|p0Digest|manifestDigest|tokenEstimate|renderer|evidence|createdAt"]`
  plus localized counts/badges (`includedByKind`/omitted/summary sources; kinds
  GOAL/CONSTRAINT/EVIDENCE/HISTORY/POLICY localized) via the legacy
  `summarizeContextManifest` semantics; token estimates render as localized
  "1200 tokens (method)" / "约 1200 词元（method）" and "not reported"/"未报告"
  (`data-token-known|value|method` attrs); `#consoleContextAuditNote` states
  "Summaries only. Full render preview and context control are not implemented
  in this stage."; loading/empty/error+retry/refresh/bounded note. Raw
  manifests/evidence contents/secrets are never copied into the DOM; bounded
  first page only (legacy Q6 Load more remains available via fallback cards/
  `?legacy=1`).
- **Handoff (`#consoleHandoff`):** native read-only summary of
  `task.latestHandoff` with legacy semantics/bounds (16 prior approvals,
  32 manifest digests, 16 missing assertions, 32 unresolved effects, 256-char
  refs; from/to run/epoch/goal, prior bundle eligibility/id/ref/digest,
  assertion summary, instruction refs, handoff digest/createdAt/truncated,
  warnings, run-mismatch advisory) rendered as
  `[data-wb-handoff="…"]` fields (booleans render localized Yes/No/"—"
  with `data-value="true|false|unknown"`, missing numeric/boolean fields render
  "—" and never fabricated 0; localized approval meta
  `decisionRef/approvalRev/created/updated` and assertion summary with missing
  values "—"; unknown sections use `wbHandoffManifestsUnknown`/
  `wbHandoffEffectsUnknown` instead of claiming zero) and sections `#consoleHandoffBundle`,
  `#consoleHandoffAssertions`, `#consoleHandoffApprovals`
  (`[data-handoff-approval]`), `#consoleHandoffManifests`
  (`[data-handoff-digest]`), `#consoleHandoffInstructions`,
  `#consoleHandoffEffects`, `#consoleHandoffWarnings`, plus `#consoleHandoffNote`
  (advisory only) and `#consoleHandoffMalformed` for malformed data. No
  `latestHandoff` → section hidden and `#consoleWorkbenchHandoffSummary
  [data-wb-handoff-state="none"]`; malformed → malformed state/summary and no
  fabricated fields; `#consoleWorkbenchHandoffSummary` shows a compact
  from→to/truncated line when present.
- **Refresh/focus/selection:** `openWorkspace` carries a generation token
  (`workspaceOpenSeq`); a superseded `bridge.openTask` result/error (e.g. a
  delayed task-11 detail settling after the user pressed Back and opened
  task-23) is ignored and can never overwrite the newer workspace with a
  stale-task error. The legacy bridge itself also guards `openTask` and
  `openApproval` with generation tokens (`taskOpenSeq`/`approvalOpenSeq`):
  a superseded load returns `"stale task load"`/`"stale approval load"`
  without clearing the newer task's auto-discovered `currentApproval`,
  approval input, or render state. Native sections are signature-cached; unchanged
  content skips DOM replacement (focus, text selection, scroll and hold
  reason/inputs survive the 5s refresh), volatile countdowns tick in place
  and crossing expiry triggers gating refresh. When content changes, section
  snapshots restore focus/selection/scroll by `data-focus-key` (hold
  input/submit, approval rows/selects, choice buttons, refresh/retry buttons,
  activity/context/handoff sections) with a section fallback. In-flight
  decisions/holds keep their in-flight status and ignore duplicate submits
  across 5s refreshes; mutations refresh via `bridge.refreshAll()` +
  `bridge.openApproval()` so the hidden legacy bridge state, list, approvals
  and Q9/Q10 panels stay in sync. Task switch resets workbench state and seq
  guards drop stale Q9/Q10/Q2/Q6 responses; deep-link invalid/mismatch
  handling stays as Stage 2 (workspace error + Retry/Back), while an explicit
  approval 5xx/network failure after the task loaded is isolated to the native
  detail error + Retry with the URL retained.
- **Header note:** `#consoleWorkspaceNote` describes the current native
  workbench (overview, approvals, activity, context audit, handoff) and notes
  that goal revision, task control, takeover and steer remain legacy controls
  until Stage 3B (no stale cards-below Stage-3 copy); the create
  header note points to the wizard and `?legacy=1` fallback.
- **i18n/theme/a11y:** complete zh/en keys (`wb*`), light/dark variables,
  responsive 1440/1024/390, 44px controls, `role="alert"`/`role="status"`/
  `aria-live`/`aria-busy`/`aria-current`, keyboard-operable choices/details/
  buttons, no HTML sinks (textContent/`el()` only), no storage outside
  `prefs.js`. Legacy cards remain unchanged/English under fallback or
  `?legacy=1`.
- **Tests/verification:** pure `tests/workbench_behavior.mjs` (14 checks:
  labels, quorum/expiry gating, self/already-decided/executable/choices,
  decision+hold body/key parity + hold RUNNING-only eligibility, error mapping
  403/409/412/404/400/401/network, preview bounds/warnings/malformed,
  activity/Q6/handoff normalization and raw-field omission, handoff
  missing-fields null/"—" and booleans, derived insight priority/fallback,
  zh/en parity incl. localized Q6/handoff/maker-checker/hold/bool copy);
  static guards in `test_web.py` (selectors, APIs only, server choices only,
  no optimistic mutation/HTML sinks, legacy wrapper/visibility, CSS fallback,
  i18n, review and retry contracts). Browser coverage uses `--stage3a`. Static guards cover
  the `workspaceOpenSeq`/`taskOpenSeq` race guards, legacy fallback wrap rules
  and empty-wrapper visibility.

### Stage 3B: native goal revision, controls, steer and takeover

Stage 3B replaces the legacy P3/P4/steer/P6 control cards with native console
sections using only existing endpoints: `POST /v1/goals/compile`,
`POST /v1/tasks/{id}/goals`, `POST /v1/tasks/{id}/commands`,
`POST /v1/tasks/{id}/takeover`, `GET /v1/projects/{id}/nodes` (plus existing
task/list refresh, activity/Q6 and handoff). No backend/contracts/Caddy route
is added.

- **Placement & retirement:** inside `#consoleWorkspace` after `#consoleHandoff`:
  `#consoleGoalRevision[data-wb-section="goal"]`,
  `#consoleControls[data-wb-section="controls"]`,
  `#consoleSteer[data-wb-section="steer"]`,
  `#consoleTakeover[data-wb-section="takeover"]`. Stage 3A sections/behavior are
  unchanged. In native default `#consoleLegacyControls` (and therefore
  `#goalRevisionCard`, `#taskControlCard`, `#steerCard`, `#takeoverCard`) is
  hidden via CSS (`body.console-workspace:not(.console-legacy-cards)
  #consoleLegacyControls { display:none !important }`) while the legacy DOM/JS
  remains intact and in sync (B11/legacy fallback). `?legacy=1` is the full
  legacy console unchanged; `#consoleLegacyCardsToggle` adds
  `body.console-legacy-cards` to reveal migrated cards **and** the legacy
  controls wrapper as an explicit fallback (no empty label/note is shown when no
  legacy card applies). `#consoleLegacyControlsLabel` /
  note now read "Legacy operation cards (fallback)" / "旧版操作卡片（回退）"
  (the obsolete "Stage 3B migration" copy is removed); `#consoleWorkspaceNote`
  lists the native workbench (incl. goal revision/controls/steer/takeover) and
  the fallback route.
- **P3 Goal revision (`#consoleGoalRevision[data-available][data-phase]`):**
  available only for `HOLDING`/`WAITING_DECISION` (`goalRevisionEligibility`);
  otherwise `#consoleGoalRevisionUnavailable[data-goal-phase]` + read-only
  `#consoleGoalCurrent` (no editor/submit). Current goal summary
  (`[data-wb-goal-current="goalVersion|instructionRef|allow|deny|acceptance|sources|scenario|issue"]`)
  comes from `task.goal` minus the digest. Context `#consoleGoalContext` and
  default reason reflect pending CORRECTION / DECIDED REPLAN / REQUEST_REVISION
  (`suggestedRevisionReason`); reason is editable and required.
  Structured editor (no JSON required): `#consoleGoalReason`,
  `#consoleGoalInstruction` (+count, max 8000), clause rows
  `#consoleGoalAllowRows`/`#consoleGoalDenyRows`
  (`[data-goal-clause][data-side][data-index][data-clause-id]` with
  `[data-goal-field="objectRef|action|subject|phase|verification|conditions"]`,
  add/remove `[data-wb-action="goal-add-clause|goal-remove-clause"]`), acceptance
  rows `#consoleGoalAcceptanceRows` (`[data-goal-ref="acceptance"]`), source rows
  `#consoleGoalSourceRows` (ref + locator) with
  `goal-add-ref|goal-remove-ref`. Clause/unknown fields are preserved losslessly;
  `clauseId`/`sourceRef`/`conditions`/`exceptions`/extras are not dropped.
  **NL revise:** `#consoleGoalRequirement` (≤8000) +
  `#consoleGoalCompileButton[data-wb-action="goal-compile"]` calls
  `POST /v1/goals/compile` with `{requirement, baseGoal?}` (baseGoal only when
  the draft is a clean known Goal; plus `acceptanceRefs`); response is
  normalized/applied via shared `console/core/goal.js`
  (`normalizeCompilerResponse`/`applyCompilerResult`). Candidate
  `#consoleGoalCandidate` renders instruction/allow/deny/acceptance/sources,
  questions `#consoleGoalCandidateQuestions`, warnings
  `#consoleGoalCandidateWarnings`; `#consoleGoalApplyCandidate` applies to the
  draft only when not stale (`#consoleGoalCandidateStale` when requirement or
  draft changed after compile); nothing auto-applies/submits.
  **Diff:** `#consoleGoalDiff` compares current `task.goal` vs draft
  (`diffGoals`): instruction old/new, allow/deny added/removed/changed with
  changed fields, acceptance/source refs added/removed, extension-field changes,
  `#consoleGoalChangesCount` and `#consoleGoalDiffEmpty`.
  **JSON drawer:** collapsed `<details id="consoleGoalJsonDrawer">` with
  `#consoleGoalJson` (digest excluded, unknown fields preserved),
  `#consoleGoalApplyJson`, `#consoleGoalJsonError`; optional advanced path.
  **Preflight:** `#consoleGoalPreflight` (`[data-goal-preflight="error|warning"]`)
  validates non-empty reason, instruction (required/max/control chars), at least
  one clause, per-clause objectRef/action/subject/conditions, duplicate
  clauseIds, allow/deny conflict on the same subject/object/action/phase,
  acceptance/source refs, and stale baseline
  (`GOAL_BASE_STALE` + `#consoleGoalStale[data-stale]` when the server
  goalVersion moved under a dirty draft; reset required). `#consoleGoalReset`
  re-bases from the current task; drafts are kept per task in memory and survive
  5s refresh/focus/selection and in-app task switches (full page reload clears
  them; no server data is stored). `#consoleGoalSubmit` posts
  `POST /v1/tasks/{id}/goals` with exactly
  `{expectedTaskRev, parentGoalVersion, goal, reason}` (goal without digest;
  expected/parent from the current task) and legacy key
  `ui-goal:<taskId>:<rev>:<parentGoalVersion>:<JSON.stringify({expectedTaskRev,parentGoalVersion,reason,goal}).length>:<fnv8>`
  (exact legacy `hashText`/`goalRevisionIdempotencyKey`). In-flight guard;
  success refreshes task/list/activity/Q6, clears the draft and shows
  `#consoleGoalNotice` (server-confirmed goalVersion/taskRev/phase/commandId,
  including when the new phase is QUEUED and revision is no longer available);
  errors map REV_CONFLICT/GOAL_VERSION_CONFLICT/INVALID_TASK_STATE/KEY_REUSED/
  FORBIDDEN/UNAUTH/INVALID_REQUEST/network, keep the draft, refresh for the
  legacy conflict/state codes, and render `#consoleGoalError[data-code]`. No
  optimistic goal/phase/command.
- **P4 Controls (`#consoleControls[data-available][data-phase]`):**
  `#consoleControlsNote`, phase/state `#consoleControlPhase`, busy
  `#consoleControlsBusy[data-busy="true"]`, unavailable
  `#consoleControlsUnavailable[data-phase]`. All three actions are rendered:
  `#consoleControlStop`, `#consoleControlCancel`, `#consoleControlReplan`
  (`[data-wb-action="control-open"][data-control-kind][data-denial]`), disabled
  with `data-denial` (`PHASE_NOT_ALLOWED`, `NO_ACTIVE_RUN`, `NO_EPOCH`, `BUSY`,
  `IN_FLIGHT`, `RETRY_REQUIRED`) per legacy rules: stop/cancel
  PREPARING/RUNNING/HOLDING/WAITING_DECISION/CORRECTING/VERIFYING/
  AWAITING_ACCEPTANCE; replan HOLDING/WAITING_DECISION; requires
  `currentRunId` + epoch (`taskEpoch` parity incl. `currentRunEpoch`, approval
  `boundFacts`, no event cache). Clicking an action opens inline
  `#consoleControlConfirm[data-control-kind][data-retry="false"]` with
  `#consoleControlConfirmText`, editable `#consoleControlConfirmReason`
  (prefilled legacy default `web client: request stop|cancel run|replan`;
  blank falls back to the default), `#consoleControlConfirmSubmit` and
  `#consoleControlConfirmCancel`; opening/cancelling sends nothing. Stale
  confirmation (task/rev/run/epoch/busy change) is cleared and reported
  (`#consoleControlError[data-code="STALE_CONFIRM"]`). Submission posts
  `POST /v1/tasks/{id}/commands` with
  `{expectedTaskRev, runId, epoch, kind, reason}` and key
  `ui-control:<taskId>:<kind>:<rev>:<runId>:<epoch>`; in-flight guard; no
  optimistic STOPPING/CANCELLED. Success shows honest queued copy
  `#consoleControlNotice`/`#consoleControlStatus` ("queued (PENDING) — not
  cancelled/delivered until the node returns APPLIED"), `#consoleControlReceipt`
  (`[data-status][data-kind][data-command-id]`) reflects
  PENDING/DELIVERED/ACCEPTED/APPLIED/REJECTED/UNSUPPORTED/UNKNOWN/EXPIRED, and
  the UI never claims CANCELLED before server state. **STOPPING retry:**
  `#consoleControlRetry[data-retryable="true"]` appears when phase STOPPING,
  run+epoch known, no busy control, and latest hard control is absent or
  degraded (UNSUPPORTED/REJECTED/UNKNOWN/EXPIRED); `control-retry` buttons for
  REQUEST_STOP/CANCEL_RUN open the same confirmation with `data-retry="true"`,
  legacy retry reason (`web client: retry stop/cancel run after <STATUS>`) and
  key `ui-control-retry:<taskId>:<kind>:<rev>:<runId>:<epoch>:<latestCommandId|none>`.
  Errors map INVALID_TASK_STATE/REV_CONFLICT/CONTROL_IN_PROGRESS/
  CONTROL_NOT_RETRYABLE/NO_ACTIVE_RUN/RUN_CONFLICT/EPOCH_STALE/KEY_REUSED/
  FORBIDDEN/UNAUTH/network; legacy refresh set is refreshed; `#consoleControlError[data-code]`.
- **Steer (`#consoleSteer[data-available][data-phase]`):** note
  `#consoleSteerNote` (soft guidance only, no permission override, delivery not
  confirmed until APPLIED; queued 202 ≠ delivery), textarea `#consoleSteerInput`
  (max 4000, draft preserved across refresh/task switches, IME-safe),
  `#consoleSteerCharCount`, validation `#consoleSteerValidation`, send
  `#consoleSteerSend`; disabled with `#consoleSteerUnavailable[data-phase]` or
  `#consoleSteerBusy[data-busy]` unless phase PREPARING/CORRECTING/RUNNING with
  run+epoch and no hard/steer busy (PENDING/DELIVERED/ACCEPTED) and not
  in-flight. Validation covers empty/whitespace, NUL, >4000 after trim. Submit
  posts `{expectedTaskRev, runId, epoch, kind:"STEER_RUN", instruction,
  reason:"web client: steer active turn"}` with legacy attempt/key parity
  `ui-steer:<taskId>:<rev>:<runId>:<epoch>:<instruction.length>:<fnv8>:<serial>`
  (same task/rev/run/epoch/instruction reuses key until accepted; new signature
  increments serial; accepted clears the input and next send gets a new serial).
  Success refreshes, clears the draft, shows `#consoleSteerNotice` + receipt
  `#consoleSteerReceipt[data-status]` with honest PENDING/DELIVERED/APPLIED/
  REJECTED/UNSUPPORTED/UNKNOWN copy; errors map STEER_IN_PROGRESS/REV_CONFLICT/
  FORBIDDEN/INVALID_TASK_STATE/KEY_REUSED/UNAUTH/RUN_CONFLICT/EPOCH_STALE/
  network, retain the draft, refresh where legacy does, show
  `#consoleSteerError[data-code]`. No optimistic delivery.
- **P6 Takeover (`#consoleTakeover[data-visible][data-available][data-phase]`):**
  visibility/eligibility parity (`takeoverEligibility`): HOLDING/
  WAITING_DECISION/AWAITING_ACCEPTANCE + run+epoch + no any control busy +
  no control/takeover request in flight + no takeover in progress
  (`latestTakeover` EXPORT_PENDING/READY or CLAIMED without currentRunId);
  visible for safe phases or existing `latestTakeover`; otherwise
  `#consoleTakeoverUnavailable`. Progress `#consoleTakeoverProgress[data-state]`
  renders bounded `latestTakeover` fields
  `[data-wb-takeover="takeoverId|state|sourceNodeId|targetNodeId|fromRunId|fromEpoch|fromGoalVersion|exportCommandId|startCommandId|toRunId|bundleDigest|bundleSize|error|reason|createdAt|updatedAt"]`,
  warnings `#consoleTakeoverProgressWarnings`, malformed
  `#consoleTakeoverProgressMalformed`, and honest state copy
  (EXPORT_PENDING/READY/CLAIMED/FAILED/QUEUED/unknown — no assumed completion).
  Form `#consoleTakeoverForm`: target `#consoleTakeoverTarget` (same-node
  default value `""`; other project nodes from `GET /v1/projects/{id}/nodes`,
  offline disabled, refreshed on open/`#consoleTakeoverRefreshNodes`; picker
  omitted with `#consoleTakeoverNoTargets` when no other nodes; nodes error
  `#consoleTakeoverNodesError`; source `currentRunNodeId` excluded), reason
  `#consoleTakeoverReason` (required, max 1000, editable, preserved across
  refresh), `#consoleTakeoverReview`; review opens inline
  `#consoleTakeoverConfirm[data-mode="same|cross"]` with
  `#consoleTakeoverConfirmText`, `#consoleTakeoverCheckbox` (required),
  `#consoleTakeoverConfirmSubmit`, `#consoleTakeoverConfirmCancel`; open/cancel
  sends nothing; Escape cancels; stale task/rev/run/epoch/target resets the
  confirmation (`data-code="STALE_CONFIRM"`). Submit posts
  `POST /v1/tasks/{id}/takeover` with `{expectedTaskRev, runId, epoch, reason}`
  (+ `targetNodeId` only for cross-node) and legacy key
  `ui-takeover:<taskId>:<rev>:<runId>:<epoch>${":"+target}:<reason.length>:<fnv8(reason)>:<serial>`
  (same signature reuses key until accepted; new signature increments serial;
  errors with status reset the attempt; KEY_REUSED resets). Success (only after
  server refresh) clears the form, shows `#consoleTakeoverNotice` (same-node
  QUEUED/new run; cross-node EXPORT_PENDING/takeoverId/export command — not
  complete), progress and resulting task/run state; takeover handoff appears in
  native `#consoleHandoff` after refresh. Errors map REV_CONFLICT/RUN_CONFLICT/
  EPOCH_STALE/INVALID_TASK_STATE/TARGET_NODE_UNAVAILABLE/KEY_REUSED/
  NO_ACTIVE_RUN/NO_NODE_TARGET/FORBIDDEN/UNAUTHENTICATED/NODE_FORBIDDEN/network;
  legacy refresh set refreshes task/list; TARGET_NODE_UNAVAILABLE also clears
  target/confirm and refreshes nodes; `#consoleTakeoverError[data-code]`. No
  optimistic QUEUED/CLAIMED/cancelled state.
- **Refresh/focus/guards:** Stage 3B sections are signature-cached like 3A;
  unchanged 5s refreshes skip DOM replacement and keep goal draft/focus/
  selection, control/takeover confirmations, steer text and focus; changed
  content restores focus/selection/scroll by `data-focus-key` (`goal-*`,
  `goal-clause:*`, `control-*`, `steer-*`, `takeover-*`). Task switching resets
  requests (seq guards) but keeps in-memory goal/steer/takeover drafts; stale
  control/takeover confirmations are cleared when rev/run/epoch/target changes;
  in-flight requests ignore duplicate submits; `Escape` cancels an open
  confirmation (and does not send). No events/Q6 storm from controls; mutations
  reload extras only when useful (Q2/Q6 on success). Legacy fallback/toggle and
  `?legacy=1` are unchanged.
- **i18n/theme/a11y:** complete zh/en `wbGoal*`/`wbControl*`/`wbSteer*`/
  `wbTakeover*` copy (incl. errors, denials, receipts, honest queued/APPLIED
  copy, diff/preflight, legacy fallback labels), light/dark, 1440/1024/390,
  ≥44px controls, keyboard-only flow (action → review/confirm → checkbox →
  confirm; Escape cancels; focus restored; `role=status`/`aria-live`/`role=alert`/
  `aria-busy`), textContent/`el()` only (no HTML sinks), no storage outside
  `prefs.js`.
- **Tests/verification:** pure `tests/stage3b_behavior.mjs` (12 checks: P3
  eligibility/context/summary, structured diff, preflight/conflicts/stale base,
  goal body+FNV idempotency parity, compiler request/error maps, P4
  eligibility/busy/retry, control body/retry keys/errors, steer gating/
  validation/attempt+key/receipt/errors, P6 eligibility/nodes/body+attempt+key,
  progress normalization (incl. absent `latestTakeover` → none, real malformed
  → malformed)/errors, empty source-ref editing/submit filtering, Stage 3B
  zh/en + retirement copy); static
  guards in `test_web.py`. Use the `--stage3b` fixture for revision, takeover and error handling. The legacy fallback is available via `?legacy=1`.
- **Review remediation:** Stage 3B renderers filter nullable nodes at
  every append/replaceChildren (`compactNodes`/`appendClean`/
  `replaceChildrenClean`), so no literal `null`/`undefined` text is rendered in
  goal/controls/steer/takeover (and optional receipt/compiler rows are skipped
  cleanly). `normalizeTakeoverProgress` returns `status:"none"` for
  null/undefined and `#consoleTakeoverProgressMalformed` only renders for a real
  non-null malformed `latestTakeover` payload (absent takeover → no progress /
  no false malformed warning; real malformed → `role="status"` warning). Steer validation maps
  empty/NUL/too-long/busy/phase to the matching error key/params
  (`#consoleSteerError[data-code="TOO_LONG"]`, `wbSteerValidationLong`; error
  clears on input). 3B notices store `{key, params[, phaseRaw]}` and re-render
  on locale switch. Empty source-ref rows are preserved while editing,
  blocked by preflight (`SOURCE_REF_EMPTY`), ignored by diff/compiler base and
  filtered from the submit payload. Duplicate legacy i18n keys were deduped
  (one definition per locale). Accessibility follow-ups: `#consoleGoalJson`
  has an accessible name (`wbGoalJsonLabel`), Stage 3B controls are ≥44px at
  ≤560px, and legacy fallback `.issue-badge` accessible names include their
  visible `GitHub #<n>` text (plus `role="region"` on `#consoleLegacyBanner`).
- **Limits/deferrals:** native controls only cover the legacy P3/P4/steer/P6
  semantics above; there is no ordered quorum, takeover cancel/retry/resume,
  steers history or P4 retry for REQUEST_REPLAN (legacy only retries stop/cancel
  while STOPPING). PREPARING steer eligibility is covered by pure/route-mock
  checks (fixture reaches RUNNING/CORRECTING; no PREPARING seed). Cross-node
  takeover requires another online node in the same project (fixture N10/N11;
  deploy must provide one). Goal drafts are in-memory per open console session
  (survive 5s refresh and in-app task switches; a full page reload clears them
  because no server data is stored); P3 diff/preflight are advisory and the
  server revalidates/recomputes the digest. JSON drawer retains unknown fields
  but does not validate arbitrary Goal contract extensions. P4/steer/takeover
  receipt/progress text is derived from the latest task projection only (no
  command-history UI); retry keys embed the latest degraded commandId. Legacy
  cards under fallback/`?legacy=1` remain original English/light/dense with the
  layout. Use `?legacy=1` for the full fallback.

### Stage 4: command palette, Needs-you dock, workbench nav, shortcuts, decision preflight, mobile/PWA

Stage 4 adds the control/utility layer on top of the native workbench. It is
read-only/navigation/refresh/prefs only: no backend or API changes, no server
search, no one-click approve/decision, no optimistic state, no extra polling or
storage outside `console/core/prefs.js`. New pure module
`console/core/control.js` (palette matching/scoring/grouping/limits over loaded
data, `g` sequence parser, section list, deterministic decision preflight)
is routed/precached and covered by `tests/control_behavior.mjs` (15 checks).

- **Command palette (`#consoleCommandButton`, Ctrl/⌘+K):** modal dialog
  `#consolePalette` (`role=dialog aria-modal`, `#consolePaletteBackdrop`,
  `#consolePalettePanel`, `#consolePaletteTitle`, `#consolePaletteClose`),
  combobox input `#consolePaletteInput` (`aria-controls=consolePaletteResults`,
  `aria-expanded`, `aria-autocomplete=list`, `aria-activedescendant`), listbox
  `#consolePaletteResults`, honest copy `#consolePaletteNote[data-loaded-count]`
  ("Searches loaded tasks only ({count} loaded) — no server search." / zh),
  bounded-copy `#consolePaletteLimited`, empty state
  `#consolePaletteEmpty[role=status]`; in the empty/no-match state the results
  container drops `role=listbox` and `aria-activedescendant` (no `option`
  children → no `aria-required-children` violation) and restores
  `role=listbox` + `aria-label` when options exist.
  Groups in order: Actions (new task, refresh, toggle theme, toggle language,
  open legacy, help; `data-palette-action`), Navigation (Needs you, In
  progress, Done, All tasks, Overview, Nodes, Settings, Advanced;
  `data-palette-nav`), Workbench sections (workspace only; `data-section-target`
  + `data-palette-group="sections"`), loaded Tasks (max 12; `data-task-id`,
  `data-client-task-id`), Needs you (loaded queue, max 8; `data-task-id`,
  `data-approval-id`, `data-approval-kind`). Hard cap is **30** results with
  fair group minimums (empty-query workspace: 6 actions + 8 nav + 11 sections +
  3 tasks + 2 needs; outside workspace: 6 actions + 8 nav + 12 tasks + 4 needs;
  a task/needs search exposes up to 12/8 matches). Selection runs the action,
  switches views, jumps to a section, opens a task, or opens a task+approval
  pinned (`Review` only — no approve/write); zero API calls from opening,
  searching or navigating. Keyboard: ↑/↓/Home/End/Enter/Esc, Tab trap, IME
  composition Enter ignored, Ctrl/⌘+K toggles, backdrop click closes, focus
  returns to the opener (`#consoleCommandButton` fallback). Items are 44px;
  mobile uses a bottom sheet at ≤640px; zh/en, light/dark.
- **Needs-you dock (`#consolePendingIndicator` → `#consoleNeedsDock`):** the
  topbar indicator keeps its exact `pendingIndicator` text and `data-count`
  semantics (adds `aria-expanded`/`aria-haspopup`; it no longer navigates
  directly). When the overview request failed with no data and no queued rows,
  the indicator shows **"Queue unavailable"** / "队列不可用"
  (`data-unavailable="true"`, `data-count="0"`, `aria-label` = same text) instead
  of "Nothing waiting"; the dock still shows its error + Retry. With valid
  queued data the existing text/data-count are unchanged
  (`data-unavailable="false"`). It opens a modal popover (`#consoleNeedsDockPanel`, mobile bottom
  sheet, backdrop, close, Esc/outside click, focus trap/return to indicator)
  listing `state.needsRows` from the server overview queue only: rows
  `[data-needs-dock-row][data-task-id][data-approval-id][data-kind][data-state][data-remaining-seconds]`
  with title, business kind label (FINAL→Acceptance, CORRECTION→Correction
  required), remaining time, creator/task; Review button
  `[data-needs-dock-review][data-action="review"]` opens the task+approval
  pinned (no approve/writes); `#consoleNeedsDockViewAll` closes and switches
  to Needs you; loading (`#consoleNeedsDockLoading`), error (`#consoleNeedsDockError`
  + `#consoleNeedsDockRetry` GET refresh), empty (`#consoleNeedsDockEmpty`) and
  read-only note (`#consoleNeedsDockNote`). 5s refresh updates rows while open
  preserving focus; no fake rows.
- **Workbench section nav (`#consoleWorkbenchNav`):** sticky (subtle) nav after
  the workspace header, hidden outside a valid workspace, horizontal scroll on
  mobile; buttons `[data-wb-section-nav][data-section-target]` for 11 targets:
  `consoleWorkbenchOverview`, `consoleApprovals`, `consoleSopPanel`,
  `consoleEvidencePanel`, `consoleActivity`, `consoleContextAudit`,
  `consoleHandoff`, `consoleGoalRevision`, `consoleControls`, `consoleSteer`,
  `consoleTakeover`. Click/palette jump scrolls the visible target and focuses
  its heading (`tabindex=-1`), sets `aria-current="true"` + `data-active="true"`
  on the item and clears the others; hidden/absent targets (e.g. no handoff or
  unsupported SOP) set `aria-current` and keep focus on the nav item without
  unhiding or hiding any content. Active section survives 5s refresh and is
  reset on task switch.
- **Deterministic decision preflight (`#consoleApprovalPreflight`, in
  `#consoleApprovalDetail`):** advisory section derived only from loaded server
  approval facts (`buildDecisionPreflight`), with
  `data-preflight-state`, `data-positive-choice`, `data-eligibility`,
  `data-bound-digest`, heading `#consoleApprovalPreflightTitle`, advisory text
  `#consoleApprovalPreflightAdvisory` and list
  `#consoleApprovalPreflightList` items
  `[data-preflight-item="state|quorum|positive|veto|eligibility|self|already|expired|non-executable|decided|no-choices|bound-digest|revalidate"]`
  (+ `data-positive-choice`/`data-bound-digest`/`data-eligibility` on items).
  Shows effective+raw state, quorum required·recorded·remaining, positive choice
  mapping (CORRECTION→CORRECT, FINAL→ACCEPT; unknown kind → no positive claim;
  known choice absent from server choices → explicit note), single-approver veto
  note for non-positive choices, eligibility recap (eligible/self/maker-checker,
  already decided, expired, non-executable, decided, no choices), short
  bound digest (full in `title`/`data-bound-digest`), and "Server revalidates
  boundDigest/revs on submit; resulting phase is server-determined". No fake
  next-state/ETA; updates with live approval and locale. **Blocked approvals**
  (self/maker-checker, expired, decided, revoked/non-executable, already
  decided, no choices, or `canDecide=false`) set `data-decidable="false"` and
  `data-positive-choice=""`, **omit the positive-choice and veto lines**, and
  show `[data-preflight-item="no-decision"]` — "No decision can be recorded
  now: {reason}." — while keeping state/quorum/eligibility/specific-recap/
  digest/revalidate context. Decidable approvals keep the full preflight
  (`data-decidable="true"`).
- **Keyboard shortcuts + help:** `#consoleHelpButton` or `?` (not in editable/
  IME and with no overlay open) opens `#consoleShortcutsDialog` (backdrop,
  close, focus trap/return, `[data-shortcut-row][data-keys][data-action]` rows,
  `#consoleShortcutsTimeout` 1.2s g-timeout hint). `g` sequences: `g n` Needs
  you, `g p` In progress, `g d` Done, `g t` All tasks, `g o` Overview, `g s`
  Settings, `g a` Advanced, `g e` Nodes; 1.2s timeout and any non-matching key
  resets the prefix; `#consoleShortcutHint` shows the pending `g…` hint.
  Ignored in inputs/textareas/selects/contenteditable, during IME composition,
  and while a dialog is open (Esc closes the topmost dialog/palette/dock; Tab
  traps focus); no writes. Ctrl/⌘+K toggles the palette from anywhere (except
  during IME).
- **Mobile/PWA/offline:** manifest `shortcuts` (Needs you `/?view=needs`, New
  task `/?view=create`); SW cache `ac-web-shell-v3` precaches
  `/console/core/control.js`; safe-area insets on topbar/mobile nav/sheets;
  `#consoleOfflineBanner[role=status]` shows "Offline — cached shell only;
  server actions unavailable." when `state.connection === "offline"` or
  `navigator.onLine === false`, hides online, no fake data/auto writes. It is
  an in-flow, `pointer-events: none` status bar above the console shell (the
  topbar/grid start below it), so it never overlaps or intercepts the topbar
  or palette/dock/help controls while offline at 1440/390/320. 320px
  narrow and 200% reflow keep no page-level horizontal overflow (code/pre
  scroll internally); palette/dock/help/nav targets ≥44px at 390/320;
  `#consolePendingIndicator` is ≥44px (95×44 at 390/320; at ≤640px the topbar
  becomes two rows with the full Needs-you badge on row 1 and 44px actions on
  row 2, and the legacy link is hidden at ≤340px so all actions fit; the
  section nav is non-sticky there to avoid fighting the taller topbar);
  zh/en, light/dark.
- **Refresh/performance:** palette open/query/focus/active item survive 5s
  refresh (loaded-count/rows update only when loaded data changes); dock rows
  and focus survive refresh; section nav keeps `aria-current`; shortcuts
  preserve open state. Palette closes on task switch/Back/create/section
  navigation; no extra API calls or double polling from palette/dock/nav;
  pure tests cover 200 loaded tasks (≤30 results, 12 tasks/8 needs caps).
- **Tests/verification:** `tests/control_behavior.mjs` (15 checks: tokenization/
  scoring, 200-task bounded palette with all groups, task/needs search + caps,
  actions/nav/tabs+sections, g-sequence mapping/timeout/reset, tab/section
  mapping, shortcut rows, overview queue state (unavailable/empty/loading/rows),
  FINAL/CORRECTION/unknown-kind/self/already/expired/decided/
  non-executable/no-choices preflight incl. blocked-vs-decidable line rules, no
  fabricated rows/approve actions, stable limits); Stage 5A review-note pure
  checks live in `tests/review_behavior.mjs` (11 checks); static contract in
  `test_web.py` (`test_control_behavior_script`, `test_stage4_static_contract`,
  `test_review_behavior_script`, `test_stage5a_static_contract`: routes/SW v3,
  manifest shortcuts, selectors/roles/copy, keyboard/IME/focus guards,
  read-only/no-write/no-API checks on the Stage 4 + review-note blocks, i18n
  parity, README). Use `--stage4` for palette navigation and `--stage5` for review behavior.
- **Limits/deferrals:** palette searches **loaded** tasks/needs only (no server
  search/AI); the loaded count reflects `state.tasks` (first page ≤50 until
  Load more/route pagination) and the result cap is 30 (empty-query workspace
  shows 3 tasks/2 needs so every group is represented — search narrows and
  exposes up to 12 tasks/8 needs); Needs dock is read-only and cannot approve;
  preflight is advisory and never predicts server phase/ETA; `?`/g shortcuts
  do not fire in editable fields or open dialogs; Ctrl/⌘+K may be reserved by
  some browsers/OS; offline mode caches only the shell (no task/approval data);
  app name is Sinan (technical identifiers keep
  the legacy AgentConsistency names); legacy
  fallback under `?legacy=1` keeps the original light/English/dense surface.

### Stage 5A: text-first review note helper + Stage 4 web P2 fixes

Stage 5A adds an in-memory, text-first review note helper to the native approval
detail plus the deferred Stage 4 web P2 fixes. **No backend/API changes, no
server-side note storage, no annotations/parallel approval, and no change to
approval decision semantics** (decision POST body and idempotency key are
unchanged and guarded by pure tests). Pure helpers/constants live in
`console/core/control.js` and are covered by `tests/review_behavior.mjs`
(11 checks); static contract in `test_web.py`
(`test_review_behavior_script`, `test_stage5a_static_contract`).

- **Where:** `#consoleReviewNote` (`section`, `aria-labelledby=
  "consoleReviewNoteTitle"`, `data-approval-id`, `data-task-id`,
  `data-goal-available`, `data-steer-available`) renders in
  `#consoleApprovalDetail` right after `#consoleApprovalPreview` whenever the
  approval detail is loaded — including DECIDED/EXPIRED approvals (the note is
  independent of the decision). It never replaces or alters the decision
  controls/choices; the existing decision POST body
  (`choice`/`expectedTaskRev`/`expectedApprovalRev`/`boundDigest`) and
  `ui-decision:<approvalId>:<choice>:<approvalRev>:<taskRev>` idempotency key
  are untouched.
- **Honest copy (`#consoleReviewNoteHonest`):** Stage 7B wording at that point
  (superseded by Stage 15 — see the Stage 15 section below) was
  "Review notes and comments are kept in this session only; comments are not
  persisted on the server. Notes and unresolved comments form a review batch:
  positive decisions send it as the decision reason when non-empty, and
  non-positive confirmations prefill an editable reason. Reasons appear in
  approval history and audit export and are delivered to the node as untrusted
  guidance; they never change permissions or approval authority. Structured
  annotation persistence (Stage 5B) remains deferred." / zh (审阅备注与批注仅
  保存在本会话中…原因会显示在审批历史与审计导出中，并作为不可信指导传递给节点；
  不会改变权限或审批权威。结构化批注持久化（阶段 5B）仍然延后。). No fake
  persistence, annotations, AI or ETA; nothing is auto-submitted; notes and
  comments are session-only, while the decision reason is server-confirmed and
  visible only via approval detail history / audit export as specified in
  Stage 7B-UI.
- **Note text (`#consoleReviewNoteInput`):** textarea `maxlength=500`, counter
  `#consoleReviewNoteCount` (`N / 500`); pure normalization converts CRLF→LF,
  strips C0 controls/DEL (except newline/tab), trims/collapses blank runs, and
  bounds to 500 (`TOO_LONG`); textContent-only (no HTML sinks).
- **File refs (`#consoleReviewNoteFiles`):** buttons
  `[data-review-file][data-path][data-review-action="add-file"]` for the loaded
  preview files (`boundFacts.preview.files[].path`, CORRECTION and FINAL),
  bounded/deduped to 24 file buttons, visible path truncated (full in `title`/
  `data-path`); click appends a plain `path` ref. No auto line numbers are
  parsed from diffs.
- **Line refs:** `#consoleReviewNoteFileSelect` (preview file paths),
  `#consoleReviewNoteLine` (1..999999), `#consoleReviewNoteAddRef` (disabled
  when no files) appends `path:Lx`. Validation: integer digits only 1..999999
  (`0`, `1000000`, `-1`, `1.5`, `abc`, empty → `#consoleReviewNoteError
  [role="alert"][data-code="LINE_INVALID"]`, no ref; no file → `REF_EMPTY`).
  Refs are normalized single-line paths bounded to 512 chars, deduped, max 12
  (`TOO_MANY_REFS`). The refs list `#consoleReviewNoteRefs` renders
  `[data-review-ref][data-ref]` rows with `[data-review-ref-remove][data-ref]`
  remove buttons (`data-review-action="remove-ref"`, 44px), empty hint
  `#consoleReviewNoteRefsEmpty`.
- **Copy note (`#consoleReviewNoteCopy`):** composes
  `normalizeReviewNoteText(text)` + a localized references block
  (`References:`/`引用` heading, `- ref` lines; pure `composeReviewNote`), then
  `navigator.clipboard.writeText` with a hidden-textarea `execCommand("copy")`
  fallback — **no network/external call**. Feedback in
  `#consoleReviewNoteStatus[role="status"][aria-live="polite"]
  [data-copy-state="copied|failed|empty"]`: "Copied note to clipboard." /
  "Copy failed — select the note text and copy it manually." / "Nothing to copy
  yet — write a note or add references."
- **Use in goal revision reason (`#consoleReviewNoteUseGoal`):** enabled only
  when P3 is available for the current task (HOLDING/WAITING_DECISION via
  `goalRevisionEligibility`) **and** the composed note is non-empty;
  `data-available`, `disabled`, hint `#consoleReviewNoteGoalHint[data-available]`
  explains the current phase when unavailable or "Add note text or references
  first." when empty. Click appends the note to the current P3 draft **reason**
  using single-line flattening (`appendReviewNote(..., {max:512,
  singleLine:true})`: bullets become `; `, blocks become ` · `, base kept, note
  clipped with `…` so the single-line reason input stays ≤512), sets
  `draft.reasonTouched = true`, re-renders the goal section, scrolls to and
  focuses **`#consoleGoalReason`**, and reports "Added to the goal revision
  reason draft (not submitted)." It **never** compiles/submits/POSTs; the
  existing `#consoleGoalSubmit` remains the only submit path.
- **Use in steer instruction (`#consoleReviewNoteUseSteer`):** enabled only when
  `steerEligibility(task).eligible` (PREPARING/CORRECTING/RUNNING with active
  run+epoch and no pending hard/steer control) **and** the composed note is
  non-empty; `data-available`, `data-denial` (steer denial code), hint
  `#consoleReviewNoteSteerHint[data-available]` gives phase + reason. Click
  appends the note to the steer draft within **4000** chars
  (`appendReviewNote(..., {max:4000})`), sets `touched`, clears steer
  validation/error, re-renders/syncs `#consoleSteerInput` + count, focuses
  **`#consoleSteerInput`**, and reports "Added to the steer instruction draft
  (not sent)." It **never** sends/POSTs; `#consoleSteerSend` remains the only
  send path.
- **In-memory state:** `state.stage4.reviewNotes[taskId::approvalId]` holds note
  text, refs, line/file selection, error code, status key/params and copy
  state. It survives the 5s refresh (approval detail re-renders read it back;
  focus is restored via `data-focus-key`), is per-approval within a task, and
  **resets on task switch / Back / create** (`resetWorkbenchState` clears the
  map). No `localStorage`/`sessionStorage`/server write, and the Stage 5A block
  is statically guarded against API/POST/storage calls. Approval availability
  in the signature (`reviewAvailability`) keeps goal/steer buttons honest when
  phase/run changes.
- **Stage 4/5A P2 fixes:** (a) indicator "Queue unavailable"/"队列不可用" on
  overview failure with no data (see Stage 4 dock bullet); (b) `g`/`?` ignored
  with Ctrl/Meta/Alt; (c) Escape with pending `g` clears the prefix and stays in
  the workspace; (d) blocked preflight hides positive-choice/veto and shows
  "No decision can be recorded now: {reason}." (see Stage 4 preflight bullet);
  (e) **P2-1 decision-reason copy** (Stage 5A wording superseded by Stage
  7B-UI: reasons can now be sent from the review-note batch and are displayed
  in approval history/audit as untrusted guidance; comments stay session-only);
  (f) **P2-2 Needs-you main view on
  overview failure/no data** — `needsSection()` uses pure
  `overviewQueueState({overview, needsRows, loadingOverview})`
  (`rows|loading|unavailable|empty`): `[data-section="needs"]` gets
  `data-needs-state` + `data-unavailable`; the unavailable state shows count
  **"—"** (`[data-needs-count][data-unavailable="true"]`) and a dedicated
  `#consoleNeedsSectionError[role="alert"][data-needs-error="unavailable"][data-code="QUEUE_UNAVAILABLE"]`
  ("Queue unavailable"/"队列不可用" + `needsQueueUnavailableBody` with the error
  message) and `#consoleNeedsSectionRetry[data-action="refresh"][data-needs-retry="true"]`
  (GET refresh) — never "Needs you 0"/"No approvals are waiting". The normal
  empty state (`emptyBlock` + count 0 + Open Overview CTA, `data-needs-state="empty"`)
  renders only when `overview.data` loaded successfully (e.g. empty P10
  project); rows/loading and the topbar indicator/dock error+Retry are
  unchanged.
- **Tests/UX:** `tests/review_behavior.mjs` (11 checks: normalization/control
  chars/≤500, path bounds, line 1..999999/`path:Lx`, dedupe/remove/max 12,
  preview-file extraction, compose, single-line 512 goal append + clipping,
  4000 steer append, immutability/determinism, unchanged decision body/key,
  limits). Static guards cover selectors/copy/roles/focus/read-only/no-storage,
  i18n parity, CSS 44px targets, README. Browser probes (Chrome): preview files
  + refs/line validation/remove/copy (clipboard stub + fallback), goal append
  focus/no-POST, steer route-mock RUNNING append focus/no-POST (44-char
  instruction), 5s refresh note/refs/focus retention, task-switch reset, blocked
  vs eligible preflight, modifier/Esc shortcuts, overview-503 indicator+dock,
  390/320 zh/dark axe 0 with no horizontal overflow. Rename/P2 static guards
  live in `test_sinan_rename_and_stage5a_p2_static`.
- **Limits/deferrals:** notes/comments are **not persisted** anywhere
  (in-memory only; reload/task switch clears them); since **Stage 7B-UI** the
  review-note batch can be sent as the decision `reason` (positive direct
  choices when non-empty; veto/non-positive confirm dialog prefilled/editable,
  empty → omitted) and server-confirmed reasons are displayed in approval
  history/audit export and delivered to the node as untrusted guidance — they
  never change permissions or approval authority (decision body stays the
  legacy 4 fields when empty and appends only `reason` when non-empty; the
  `ui-decision:` key format is unchanged). Structured annotations/threads and
  native-track note persistence remain deferred to Stage 5B (or later) and
  require separate API/contract work; the note helper is advisory and never
  submits; goal/steer buttons are disabled with an
  explanation when the task phase/run does not allow P3 or steer; the goal
  reason is a single-line 512-char input so appended notes are flattened and
  clipped there (the steer draft allows 4000 chars and multi-line); clipboard
  copy depends on browser permission and falls back to `execCommand` with
  failure feedback; file refs are plain preview paths (no diff line extraction);
  line refs are manually entered (1..999999); notes are not shared across
  approvals/actors/devices.

### Stage 6A: shared interaction primitives + workbench tabs + simplified Overview/Approvals

The workbench groups tasks into **4 tabs** with progressive disclosure.
The shared UI primitives live in `console/core/ui.js`. The service worker
precaches this module together with the rest of the shell. User
prefs keys stay `ac.ui.v1.*`. Pure checks: `tests/ui_behavior.mjs` (12);
`control_behavior.mjs` 15; static guards in
`test_ui_behavior_script` / `test_stage6a_static_contract`.
**6A scope boundary:** shared `#consoleConfirmDialog` is used for
**approval non-positive/veto choices only** (positive `ACCEPT`/`CORRECT` remain
direct primary submits in the approval detail). P3 goal submit, P4 stop/cancel/replan/
retry, Hold, Steer and P6 takeover keep their current flows inside the **Goal &
Controls** tab until **Stage 6B** unifies them onto the shared confirm dialog and
form/field primitives (documented deferral below).

- **Primitives (`console/core/ui.js` + `console/console.css`):**
  - **Overlay/dialog controller** (`createOverlayController`, neutral `trapFocusIndex`):
    one active dialog at a time for `#consolePalette`, `#consoleNeedsDock`,
    `#consoleShortcutsDialog` and `#consoleConfirmDialog`; shared backdrop click,
    Tab trap, Esc close/cancel, initial focus, focus return to opener/fallback,
    body class, mobile bottom sheets (`.ac-overlay`), and `canClose` guarding so
    an in-flight confirm cannot be closed/backdropped/Escaped or replaced by
    another dialog. No nested dialogs.
  - **Buttons `.ac-btn`** (`ac-btn-primary/-secondary/-ghost/-danger/-link`,
    `ac-btn-sm/-md`, `aria-disabled`, busy/disabled-reason, 44px ≤640px).
    Overview and Approvals each have **at most one `.ac-btn-primary`** (Overview
    `#consoleOverviewPrimaryAction`; Approvals the positive choice). P3/P4/Steer/
    Takeover legacy buttons migrate in 6B.
  - **Fields `.ac-field`** (`uiField`: label above, required mark, hint,
    `role="alert"` error + `aria-describedby`, counter, ids map override) and
    **states `.ac-state[data-state=loading|error|empty|unavailable|ready]`**
    (`uiStateView`, error with code + Retry), **notices `.ac-notice[data-tone]`**
    (`uiNotice`, role status/alert, no auto-dismiss).
  - **Confirm contract** (`normalizeConfirmOptions`, `validateConfirmInput`,
    `normalizeConfirmText`, `confirmStateReducer`): title, summary, bounded
    consequence list, optional reason (required/optional, hint, counter,
    control-char stripping, max), optional target select/toggle, inline
    `#consoleConfirmError[role="alert"][data-code="ERROR|STALE"]`, verb confirm
    label, danger variant, `submitAttrs`, stale hook + in-flight/error lifecycle.
- **Tabs (`#consoleWorkspaceTabs`, replacing the old `#consoleWorkbenchNav`/11-item
  section nav):** `role=tablist`; tabs `[role="tab"][data-tab="overview|approvals|evidence|goal"]`
  with ids `#consoleTab-overview|approvals|evidence|goal`, `aria-selected`,
  `aria-controls`, roving `tabindex`; labels Overview / Approvals / Evidence &
  SOP / Goal & Controls (zh 概览 / 审批 / 证据与 SOP / 目标与控制). Panels
  `#consoleTabPanel-overview|approvals|evidence|goal`
  (`role=tabpanel`, `aria-labelledby="consoleTab-<tab>"`,
  `data-tab-panel`, hidden toggled, DOM preserved) with headings
  `#consoleTabHeading-<tab>`; ArrowLeft/Right/Up/Down wrap, Home/End,
  automatic activation, and focus moves to the panel heading. URL `?tab=` via
  `history.replaceState` (`overview` default omitted; invalid normalized out);
  `?approval=` / Review always opens **Approvals**; task switch resolves from
  URL/approval, else Overview; 5s refresh preserves tab, disclosures, drafts and
  focus; `?tab=evidence|goal` deep links work.
  - **Panel contents:** Overview = `#consoleWorkbenchOverview` + handoff
    disclosure + SOP/evidence cards; Approvals = `#consoleApprovals`; Evidence &
    SOP = `#consoleWorkspacePanels` (`#consoleSopPanel`, `#consoleEvidencePanel`),
    `#consoleActivity`, `#consoleContextAudit` (current renderers pending 6B);
    Goal & Controls = `#consoleHoldMount` (Hold), `#consoleGoalRevision`,
    `#consoleControls`, `#consoleSteer`, `#consoleTakeover` (current renderers
    pending 6B). All inner IDs preserved.
  - **Palette:** `sections` group header "Workbench tabs & sections" lists 4
    tab items (`[data-kind="tab"][data-tab-target][data-section-target]`) + 9
    sub-targets (`[data-kind="section"][data-tab-target][data-section-target]`
    for SOP, evidence, activity, context, goal, controls, steer, takeover and
    handoff → Overview handoff disclosure; Stage 6B added handoff and distinct
    sub-target labels). Selecting switches tab then scrolls/focuses the target
    (or panel heading). Empty-workspace palette composition: 6 actions + 8 nav +
    13 tabs/sections + 2 tasks + 2 needs = 31 (`PALETTE_MAX_RESULTS=31`,
    `PALETTE_MAX_SECTIONS=13`).
- **Shared task header (`#consoleWorkspaceDetails`, final compact pass):** the
  header is the **single visible source** of task identity/state; Overview does
  not repeat it. `.ac-workspace-top` keeps compact Back / `Legacy cards` /
  `Legacy console` actions (`#consoleBackButton`, `#consoleLegacyCardsToggle`,
  `#consoleWorkspaceLegacyLink`, IDs/behaviors unchanged; labels shortened to
  Legacy cards/Legacy console, zh 旧版卡片/旧版控制台; Back is icon-only ≤380 with
  `aria-label` and keeps a 44×44 touch target). `#consoleWorkspaceTitle` renders once in
  `.ac-workspace-title-row` next to `#consoleWorkspaceBadges` (**phase badge
  only** — goal/maker-checker/pending pills removed from the header). Compact
  approval chip `#consoleWorkspaceApproval` (hidden with no approval; the old
  "No approval loaded" line is removed): badge `Approval {kind} · {state}` (zh
  `审批 {kind} · {状态}`) + `approval-28` id + quorum `0 of 2 approvals recorded`
  + countdown, as wrap-safe flex items (`data-approval-pending/-id/-state` and
  existing countdown attrs retained). `#consoleWorkspaceMeta` is one wrap-safe
  meta line: Creator, Scenario (`#consoleWorkspaceScenario`), Issue
  (`#consoleWorkspaceIssue`, compact), `run · epoch · node`, `task · rev`,
  Updated. `#consoleWorkspaceNote` is contextual only — `workspaceDeepLinkNotice`
  ("Opened from a deep link; approval pinned, no auto-decision.") and/or
  `workspaceNotExecutable`; **hidden when empty**. The stale "native task
  workbench (overview, approvals, …)" intro paragraph is **no longer rendered**
  (`workspaceLegacyNote` kept in i18n only for compatibility/pure tests); Stage
  3A/3B header-note wording assertions were adapted by ops to contextual-note +
  compact Legacy actions/tabs. Hidden `#consoleOverviewCompat` under
  `#consoleWorkspace` preserves the Stage 3A reader fields (`data-wb-overview`:
  title, phase, phaseBadge, goalVersion, runId, epoch, node, scenario, issue,
  creator, updatedAt, sopState, sopStateBadge) without visible duplication;
  visible `currentStage` / `evidenceEligible` / `blockedReason` remain in the
  Overview cards. CSS wraps at every width (`flex-wrap`, `min-width: 0`,
  `overflow-wrap: anywhere`, approval badge `white-space: normal`, reduced mobile
  padding). Measured: 1440 header 160px, 1024 header 160px, 390 zh/dark header
  246px, 320 header 331px; **0 overlapping header children** at 320/390/1024/1440
  and no horizontal overflow.
- **Overview (`#consoleWorkbenchOverview`, default tab):** no visible title/
  status/meta row and no `h2` of its own — the only visible heading is the tab
  heading `#consoleTabHeading-overview` (compat `#consoleWorkbenchOverviewTitle`
  is a hidden `ac-sr-only` span for `aria-labelledby`/readers); the 12-field grid
  is gone. Starts with `#consoleWorkbenchDerivedNote`, then three compact cards
  `#consoleOverviewCurrent` / `#consoleOverviewWaiting` / `#consoleOverviewNext`
  (reusing `#consoleWorkbenchWhereNow` / `#consoleWorkbenchWaitingFor` /
  `#consoleWorkbenchNextStep` + `data-wb-derived`), `#consoleWorkbenchBlockedReason`
  when blocked, and **one primary next action** `#consoleOverviewPrimaryAction`
  (`data-overview-action`): `review-approval` (switch to Approvals + select
  default pending), `open-evidence` (blocked or evidence not-eligible/allowed
  actions), `revise-goal` (P3 available), or `#consoleOverviewNoPrimary` text.
  SOP/evidence summary cards `#consoleOverviewSopCard` / `#consoleOverviewEvidenceCard`
  (secondary `[data-overview-action="open-evidence"]` links to the Evidence &
  SOP tab; evidence card never repeats "No evidence bundle yet"). Handoff:
  `details#consoleOverviewHandoffDetails` (`#consoleOverviewHandoffSummary`,
  `#consoleHandoff` inside with `data-handoff-state` preserved; appears once).
  When there is no handoff (`state=none`) the disclosure is **hidden** and no
  "No handoff recorded" row is shown (summary stays in the DOM with
  `data-wb-handoff-state="none"` for readers; it is only revealed on demand via
  palette `consoleHandoff`/`focusWorkbenchSection`). Handoff ok/malformed stays
  visible, collapsed by default. Default A1 page height drops from ~13.6k px to
  **~0.94k px** at 1440 (header 160 + tabs; Overview 398px, 3 controls, 1
  primary).
- **Approvals (`#consoleApprovals`):** compact selector (`#consoleApprovalList
  .ac-approval-selector`, rows `[data-approval-row]` with `data-approval-id/kind/
  state/effective-state/executable/selected`, `aria-current`; select button
  `button.ac-btn[data-wb-action="select-approval"]`); opening Approvals without a
  selection auto-selects the first decidable executable PENDING approval (fallback
  first executable PENDING) and loads its detail; `?approval=` wins; decided/
  expired/self rows stay selectable with disabled choices. Detail keeps metadata,
  warnings, compact preflight `#consoleApprovalPreflight` (same data attrs/items,
  two-column compact list), decisions `#consoleApprovalDecisions`, and choices
  `#consoleApprovalChoices`: positive choice for the kind (`FINAL`→`ACCEPT`,
  `CORRECTION`→`CORRECT`) is a **direct primary** `[data-wb-action="decide"]
  [data-positive-choice="true"][data-confirm="false"]` using the existing
  submission path; non-positive choices are `[data-confirm="true"]
  [data-destructive="true|false"]` and open `#consoleConfirmDialog` (RETURN/
  CANCEL danger; REPLAN/REQUEST_REVISION non-danger; unknown kind all confirm).
  Workspace preview lives in collapsed `details#consoleApprovalPreviewDetails`
  (`#consoleApprovalPreviewSummary`, content `#consoleApprovalPreview`); review
  note lives in collapsed `details#consoleReviewNoteDetails`
  (`#consoleReviewNoteSummary`, content `#consoleReviewNote`); disclosure state
  is stored per approval (`state.wb.disclosures`) and survives 5s refresh.
  Review-note Use-in-goal / Use-in-steer now switch to Goal & Controls
  (`?tab=goal`) and focus `#consoleGoalReason` / `#consoleSteerInput` (draft +
  status retained; 0 POST).
- **Confirm dialog `#consoleConfirmDialog` (approval veto/destructive choices):**
  `role=alertdialog`, `aria-modal`, labelledby `#consoleConfirmTitle`, describedby
  `#consoleConfirmSummary` + `#consoleConfirmConsequences` (`#consoleConfirmSummary`
  is `{approvalId} · {kind}`, e.g. "approval-28 · Correction required" — no
  doubled "approval"); backdrop
  `#consoleConfirmBackdrop`; panel `#consoleConfirmPanel`; close
  `#consoleConfirmClose`; consequences `[data-confirm-consequence]`; `#consoleConfirmError
  [role="alert"][data-code="ERROR|STALE"]`; `#consoleConfirmCancel`
  (`data-confirm-action="cancel"`) + `#consoleConfirmSubmit`
  (`data-confirm-action="confirm"`, `data-confirm-kind="approval-veto"`,
  `data-choice`, `data-destructive`, `data-confirm-verb`; danger for CANCEL/
  RETURN, primary otherwise; verb "Record <choice>" / "记录 …"). Initial focus:
  `#consoleConfirmCancel` when no fields (6A veto has **no reason field** — the
  decision body stays the 4-field `choice/expectedTaskRev/expectedApprovalRev/
  boundDigest` + `ui-decision:` key and no reason is sent); optional
  reason/target/toggle fields are supported by the primitive for 6B and tested
  purely/static. In-flight: submit busy (`confirmSubmitting`, disabled,
  `aria-busy`), Cancel/Close/Esc/backdrop blocked, no duplicate submit. Stale:
  pre-submit drift detection (captured taskRev/approvalRev/boundDigest) shows
  `confirmErrorStale` + refresh hint, refreshes data and **sends 0 POST**, submit
  disabled until close; a server 409/conflict shows the mapped message + refresh
  hint, sends exactly **1 POST**, refreshes data, disables submit and never
  auto-replays; network error shows inline error, dialog stays open and retry is
  allowed. Success closes the dialog, updates from refreshed server state (never
  optimistic), shows `#consoleDecisionNotice` and focuses it; Cancel/Esc/backdrop
  return focus to the opener choice. Positive choices keep the existing direct
  path/focus (`#consoleDecisionStatus` / `#consoleDecisionNotice` /
  `#consoleDecisionError`).
- **Tests/UX:** `tests/ui_behavior.mjs` (12 checks: tabs normalize/resolve/URL,
  Arrow/Home/End wrap, button classes/primary budget, field ids/counter/state,
  state+notice models, confirm options/limits, text normalization, validation,
  lifecycle reducer, trap index, overlay controller single-active/return and
  in-flight `canClose` blocking); `control_behavior.mjs` 15; static guards for
  tabs/panels/URL/focus/palette mapping, Overview primary matrix and no literal
  `null`, Approvals disclosures/choice split/default selection, confirm contract/
  no-reason veto/1-POST stale rules, one-primary-per-panel, overlay controller
  registration, header single-source/no visible Overview title-status/overview
  compat fields, handoff-none hidden, confirm summary no doubled "approval", CSS
  wrap guards, route/SW asset listing, i18n and keyboard focus. Browser checks
  cover header geometry, selection, tabs and confirmation behavior.
- **Limits/deferrals (6A):** Evidence & SOP, Goal, Controls, Steer, Takeover and
  Hold retain their current renderers inside their tabs (no capability lost);
  their compaction, one-line unavailable states, unified fields/notices, and
  migration of P3/P4/Hold/Steer/Takeover writes (incl. takeover two-step, P4
  inline confirm, P6 checkbox, goal submit, hold inline form) onto
  `#consoleConfirmDialog` + `.ac-field`/`.ac-state` are **Stage 6B** per plan
  §5 — 6A's zero-blank-form and confirmation-unification claims apply to the
  default Overview/Approvals surfaces and approval non-positive decisions only.
  Old `#consoleWorkbenchNav`/11-item section nav and the Overview 12-field grid
  are removed; all capabilities remain reachable via tabs/disclosures/palette
  (old section anchors are not promised; Stage 1–5 browser checks are adapted by
  ops to tab/disclosure/confirm helpers only, without deleting assertions).
  Legacy `?legacy=1`/toggle remain unchanged. Known 6A leftovers: one legacy
  button remains inside the collapsed review-note disclosure
  (`#consoleReviewNoteAddRef`, `ac-button ac-subtle`); review-note button/field
  migration is 6B. The header workbench/legacy intro copy is removed; its old
  i18n key `workspaceLegacyNote` is retained only for compatibility and pure
  string tests. Stage 3A/3B browser checks that asserted the intro wording are
  adapted by ops to contextual notes + tabs/Legacy actions. Not in 6A: Stage 5B structured
  annotations, native track, pairing UI, context-control, backend/contract
  changes (A3 reason visibility/delivery was later delivered in Stage 7B-UI;
  structured annotations remain deferred). Review note remains in-memory; all
  server writes remain server-authoritative with no optimistic updates.

### Stage 6B: simplified Evidence & SOP + Goal & Controls, unified shared confirm/forms/states

Stage 6B completes the simplification round per plan §5: the Evidence & SOP and
Goal & Controls tabs are compacted, P3 goal revision becomes NL-first with
advanced editors behind disclosures, P4/Steer/Takeover/Hold render only eligible
actions and route **every** state-changing write through the shared
`#consoleConfirmDialog` (approval veto included), and unavailable capabilities
render one-line reasons with **0 editable controls** instead of blank forms.
Scope is `clients/web` only; no backend/API/contracts/deploy changes; no
`?legacy=1` changes. Gate 6A carry-overs are included: browser
Back/history, task-vs-approval deep-link notes, palette sub-target labels +
handoff, approvals empty dedupe, real CANCEL veto support, header actions
migrated to `.ac-btn`. Pure checks: `tests/stage6b_behavior.mjs` (8); static
guard `test_stage6b_static_contract`; `control_behavior.mjs` 15; Stage 6A/3B/4/5
static assertions adapted (no coverage removed).

- **Shared confirm for all writes (`#consoleConfirmDialog`, one overlay controller):**
  `data-confirm-kind` = `approval-veto | goal-revision | control-command |
  steer | takeover | hold`; `#consoleConfirmContent` (new optional block),
  `#consoleConfirmConsequences`, `#consoleConfirmFields`, `#consoleConfirmError`
  (`ERROR|STALE`), Cancel/Close/Submit, Tab trap, Esc/backdrop/Cancel return
  focus, in-flight lock, and pre-check/409 stale rules reused from 6A. Every
  action keeps its legacy body + idempotency key:
  - **Goal revision:** `#consoleGoalSubmit` ("Review & revise goal") validates
    preflight first, then opens the dialog with title "Revise goal?", summary
    `Task … · goal v{current} → v{next}`, consequences, `#consoleConfirmGoalDiff`
    (`#consoleConfirmGoalDiffList` up to 8 rows + "+N more"), and
    `#consoleConfirmGoalReasonEcho` (the `#consoleGoalReason` value echoed, not
    re-editable); no reason input in the dialog, Cancel focused; confirm
    "Revise goal"; body/key from `goalSubmitSpec`, `POST /v1/tasks/{id}/goals`.
    Pre-check compares taskId/taskRev/goalVersion + staleness/eligibility;
    conflict → 1 POST, inline stale error + refresh, no replay.
  - **P4 controls:** only eligible action buttons render (`#consoleControlStop`,
    `#consoleControlCancel`, `#consoleControlReplan`, `[data-wb-action="control-open"]`);
    STOPPING retry renders `#consoleControlRetry` with `#consoleControlRetryStop`
    / `#consoleControlRetryCancel`. Each opens "Confirm {action}?" with
    `#consoleConfirmControlText` (legacy explanation), consequences, optional
    `#consoleConfirmReason` (max 240, prefilled default; blank falls back to the
    default), `data-control-kind`/`data-retry`/`data-destructive`; Cancel/stop
    variants (danger only for CANCEL_RUN); confirm label Request stop / Cancel
    run / Request replan / Retry stop / Retry cancel; body/key from
    `controlSubmitSpec(..., {retry})`, `POST /v1/tasks/{id}/commands`. No inline
    confirm remains (`#consoleControlConfirm*` removed). If no action is
    eligible: `#consoleControlsUnavailable` one-line (`wbControlsNone`), zero
    buttons/fields; latest receipt compact in `#consoleControlReceipt`
    (`[data-wb-control-receipt]`, reason/native receipt in small disclosure).
  - **Steer:** eligible renders `#consoleSteerForm` (`#consoleSteerInput`
    `maxlength=4000`, required, counter `#consoleSteerCharCount`, validation,
    `#consoleSteerSend` "Review & send steer" — opens the dialog, never posts
    directly). Dialog: required `#consoleConfirmReason` (label
    "Instruction (max 4000)", prefilled from the form, editable, counter
    `/4000`, required), `#consoleConfirmSteerText` echo preview, consequences,
    confirm "Send steer"; body/key from `steerBody`/`prepareSteerAttempt` using
    the confirm instruction; success clears the draft and shows
    `#consoleSteerNotice`. Ineligible/busy → `#consoleSteerUnavailable`
    one-line, no textarea/button. Local empty/NUL/too-long validation still
    shows `#consoleSteerValidation` before any dialog/POST.
  - **Takeover:** eligible renders compact `#consoleTakeoverForm` summary
    (`#consoleTakeoverSummary`, `#consoleTakeoverTargets`, refresh nodes,
    `#consoleTakeoverReview` "Takeover run" — opens the dialog), no target/reason
    form fields, no checkbox. Dialog: `#consoleConfirmTarget` required select
    (option `""` = same node; other loaded nodes with `data-node-id`/`data-online`
    and offline nodes disabled), required `#consoleConfirmReason` (max
    `TAKEOVER_MAX_REASON`, prefilled `manual takeover` or prior reason),
    `#consoleConfirmTakeoverText` (mode + first effect, updated with the target)
    and 4 `#consoleConfirmConsequences` rows (same/cross effects, supersede/
    in-flight expire/goal unchanged, queue/fail-closed); confirm "Takeover run"
    (initial focus target); body/key from `takeoverBody`/`prepareTakeoverAttempt`
    with confirm values; success refreshes takeover/handoff and focuses
    `#consoleTakeoverNotice`; target change updates mode + first consequence.
    `#consoleTakeoverTarget`, `#consoleTakeoverReason`, `#consoleTakeoverReasonCount`,
    `#consoleTakeoverCheckbox`, `#consoleTakeoverConfirm*` are removed; latest
    progress is compact in `#consoleTakeoverProgress` with full coordinator
    fields in collapsed `#consoleTakeoverProgressDetails` (all `[data-wb-takeover]`
    attrs retained), warnings/malformed/no-progress states kept. Ineligible/
    in-progress → one-line `#consoleTakeoverUnavailable`/`#consoleTakeoverInProgress`,
    no form/buttons.
  - **Hold:** available (`RUNNING`) renders `#consoleHoldButton` (opens dialog);
    dialog has title "Place task on hold?", summary `Task … · phase → manual
    hold`, 3 consequences, optional `#consoleConfirmReason` (max 200, prefilled
    `manual policy hold`), confirm "Hold task"; body/key from
    `holdRequestBody`/`holdIdempotencyKey`; success shows `#consoleHoldNotice`.
    `#consoleHoldForm`/`#consoleHoldReason` removed; unavailable renders
    `#consoleHoldUnavailable` one-line; notice/error retained.
  - **Approval veto:** unchanged (no fields, Cancel focus, exact 4-field body +
    `ui-decision:` key; real CANCEL decision covered by ops Stage 6B checks).
  - **Stale/error mapping hardening:** `controlErrorInfo`, `goalErrorInfo`,
    `steerErrorInfo`, `takeoverErrorInfo` now treat HTTP 409/412 as
    conflict/stale + `refresh:true` even when `error.code` is absent, so pre-check
    drift → inline stale + refresh + **0 POST** and server 409 → mapped inline
    error + refresh + **1 POST/no replay** + disabled submit until close. Server
    code-specific keys (`CONTROL_NOT_RETRYABLE`, `GOAL_VERSION_CONFLICT`,
    `TARGET_NODE_UNAVAILABLE`, ...) are preserved.
- **Evidence & SOP tab:** SOP is ~683 px at 1440 (was 1,698–2,128): `#consoleSopHero`
  (label, `#consoleSopCurrentStage` id/title/state/reason, degraded/blocked notes),
  compact 2-column stage rail `#consoleSopStages` (10 rows with
  `[data-stage-id/-state/-tone/-current]`, `[data-stage-state-label]`); stage
  exit evidence moved to one collapsed `details#consoleSopStageExitsDetails`
  (`#consoleSopStageExits`, all `[data-exit-evidence]` attrs); inline
  `#consoleSopGateSummary` shows FAIL/CONFLICT/WAITING + current-stage gates
  (same `[data-gate-id/-status]` attrs) and `#consoleSopGatesSummaryNone` when
  clear; all 14 gates in `details#consoleSopGatesDetails` (`#consoleSopGates`);
  `#consoleSopContext` + `#consoleSopTitleNote` in
  `details#consoleSopContextDetails`; `#consoleSopEvidenceRefs` in
  `details#consoleSopRefsDetails`; `#consoleSopActions` + `#consoleSopActionsNote`
  in `details#consoleSopActionsDetails`; loading/error use shared `.ac-state` +
  `.ac-btn` retry. Evidence: summary bar `#consoleEvidenceLatest` (eligibility,
  `#consoleEvidenceAssertionCounts` PASS/FAIL/UNKNOWN counts, digest, bundle,
  generated, run/goal/plan/workspace) + `#consoleEvidenceContextNote`;
  **FAIL + UNKNOWN assertions stay inline in `#consoleEvidenceAssertions`**
  (expected/actual, source/ref/verifier attrs) with `#consoleEvidenceAllClear`
  when none; **PASS rows move to collapsed `details#consoleEvidencePassDetails`**
  (`#consoleEvidencePassSummary`, body `#consoleEvidencePassAssertions`, same
  `[data-assertion-id/-status]` + expected/actual attrs); unresolved/missing
  lists inline; empty/loading/error/stale/truncated via shared states + Retry.
  Panel heights: A1 evidence 2016 px (from 3,887, −48%); HOLDING similar; `done`
  rich PASS state ~2.1–2.2k reported separately by ops.
- **Activity / Context:** Activity keeps latest **5** rows in
  `#consoleActivityList` (all rows keep `[data-activity-row]`/`[data-event-id]`
  attrs) and puts rows 6..N in `details#consoleActivityAllDetails`
  (`#consoleActivityAllSummary` "Show all (N)", `#consoleActivityAllList`; no
  disclosure when ≤5); Q2 only in the note `title`/data, default copy plain.
  Context audit shows count summary + latest **1** row in
  `#consoleContextAuditList` and rows 2..N in `details#consoleContextAllDetails`
  (`#consoleContextAllSummary`, `#consoleContextAllList`; Q6 only in metadata);
  both use explicit `.ac-state` loading/error/empty + `.ac-btn` refresh/retry.
- **Goal tab (NL-first):** `#consoleGoalRevision` (`data-available/data-phase`).
  When P3 is ineligible: one-line `#consoleGoalRevisionUnavailable`
  (`goalUnavailablePhase`) + read-only `#consoleGoalCurrent` + status/notice/
  error only — **no editor/form/buttons**. When eligible: compact
  `#consoleGoalCurrent` summary (version/scenario/issue, instruction, allow/
  deny, acceptance/sources with `data-wb-goal-current` attrs); NL-first composer
  `#consoleGoalEditor` (`#consoleGoalComposerTitle`, `#consoleGoalInstruction`
  textarea, `#consoleGoalRequirement` textarea + counter, `#consoleGoalCompileButton`
  → `#consoleGoalCandidate` with `#consoleGoalCandidateAllow/Deny/Questions/
  Warnings`, `#consoleGoalApplyCandidate`, stale hint → `#consoleGoalDiff`
  compact with `#consoleGoalChangesCount`/`#consoleGoalDiffEmpty`/
  `[data-goal-diff-item]`); reason `#consoleGoalReason` (required, `.ac-field`,
  review-note target, echoed in confirm); compact `#consoleGoalPreflight`
  (`[data-goal-preflight]` errors/warnings); **primary `#consoleGoalSubmit`
  "Review & revise goal"** + secondary `#consoleGoalReset`; structured clause/
  ref editor in collapsed `details#consoleGoalAdvancedClauses` (all
  `#consoleGoalAllowRows/DenyRows/AcceptanceRows/SourceRows`, add/remove
  `data-wb-action`s, `[data-goal-clause][data-goal-field]`, `[data-goal-ref]`
  preserved; `.ac-field`-migrated); JSON in collapsed
  `details#consoleGoalJsonDrawer` (`#consoleGoalJson`, `#consoleGoalApplyJson`,
  `#consoleGoalJsonError`). Draft/IME/5s retention and error retention preserved.
  **`aria-disabled` is cleared when preflight becomes valid** (`#consoleGoalSubmit`
  and `#consoleGoalApplyCandidate`), so filling a previously-empty reason
  enables the button for AT and Playwright.
- **Header / navigation carry-overs (Gate 6A):** header actions migrated to
  `.ac-btn ac-btn-ghost ac-btn-sm` (0 `ac-button` in header/6B surfaces);
  **browser Back** — `openWorkspace` pushes the list URL (or previous task URL
  for switches) via `history.pushState` before `replaceState`-ing the workspace
  URL, `popstate` restores list/tab/workspace state (`onPopState`), tab changes
  keep `replaceState`; clean list → Review → tab → Back returns to the list with
  sane URL; deep links don't push duplicates. **Deep-link notes split:**
  task-only `?task=` → `workspaceDeepLinkTaskNotice` ("Opened from a task deep
  link.") + `data-deep-link-kind="task"`, only approval links → the pinned
  approval notice (`kind="approval"`). **Palette** = 4 tabs + 9 sub-targets
  (handoff selectable → Overview disclosure), separate tab/sub-target labels
  (SOP, Evidence, Activity, Context, Goal, Controls, Steer, Takeover, Handoff),
  empty palette 31. **Approvals empty** shows one message only (header badge
  omitted, detail placeholder not appended when there are no approvals).
- **Tests/verification:** `stage6b_behavior.mjs` (8 checks: palette 13/31 +
  handoff + distinct labels, confirm 4000-char steer limits, takeover target
  metadata/required reason/hold optional reason, 409/412 error mapping for all
  writes, plain-copy code scan, deep-link copy split, 6B i18n coverage);
  `test_stage6b_static_contract` + `test_stage6b_behavior_script`; existing
  behavior/static suites adapted (Stage 3A/3B/4/6A static guards now assert
  shared-confirm flows instead of the removed inline forms, no coverage lost).
  Check the legacy view separately with `?legacy=1`.
- **Limits/deferrals (6B):** `#consoleControlConfirm*`, `#consoleTakeoverConfirm*`,
  `#consoleTakeoverCheckbox`, `#consoleTakeoverTarget`, `#consoleTakeoverReason`,
  `#consoleHoldForm`, `#consoleHoldReason` are intentionally removed (replaced by
  shared-confirm fields); `#consoleGoalSubmit` now opens the dialog (wrapper
  `submitGoalRevision` kept, also opens the dialog); SOP exit evidence/gates/
  context/refs/actions and Evidence PASS rows are behind disclosures; Activity
  and Context show 5/1 rows inline; Goal JSON/clauses collapsed; header is
  single-source; Stage 6C owns final terminology/a11y/visual polish, performance
  and any residual consistency pass. Evidence/SOP refresh behavior unchanged
  (Q9/Q10 still fetched on Evidence-tab/workspace activation and 5s refresh);
  `#legacyShell` empty bottom padding remains. Not in 6B: Stage 5B structured
  annotations/A3 reason delivery, native track, pairing/context-control UI.
  Review note remains in-memory; all writes server-authoritative with no
  optimistic state or auto-decisions.

### Stage 6C: Gate 6B P1 fix (Goal Apply) + copy/duplication pass

Use `tests/stage6c_behavior.mjs` and `test_stage6c_static_contract` for the Goal editor and copy rules.

- **P1 — Goal NL Apply no longer marks the candidate stale:** after
  `draft.goal` is replaced by the compiled candidate on
  `goal-apply-candidate`, `draft.compileDraftSig` is updated to
  `goalDraftSignature(draft.goal)` (the applied candidate signature). Verified
  cycle: compile → candidate (stale hidden/`data-wb-compiled-stale="false"`,
  Apply enabled) → **Apply** → `#consoleGoalCandidateApplied` ("Candidate
  applied to the draft. Review the diff and preflight before submitting."),
  `#consoleGoalCandidateStale` `hidden` / `data-stale="false"`,
  `#consoleGoalApplyCandidate` enabled, `#consoleGoalSubmit` enabled, diff +
  preflight updated → **manual edit** removes the applied message, sets
  `#consoleGoalCandidateStale` visible / `data-stale="true"` and disables Apply
  (`aria-disabled="true"`) → **recompile** clears stale + enables Apply →
  **Apply again** succeeds. `refreshGoalDerivedDom` also removes the applied
  message when `candidateApplied` is cleared by an edit.
- **P2 — domain-aware STALE copy (recovery deduped):** generic
  `confirmErrorStale` says **"The task changed while this dialog was open;
  close and review the latest task state before trying again."** and
  `confirmErrorRefreshHint` is the short refresh statement **"Data was
  refreshed."** (zh "对话框打开期间任务已发生变化…" / "数据已刷新。");
  approval/approval-veto confirms use `confirmErrorStaleApproval` ("This
  approval changed while the dialog was open; close and review the updated
  approval.") and `confirmErrorRefreshHintApproval` ("Data was refreshed.")
  via hooks `staleErrorKey`/`refreshHintKey`. `confirmStaleCopy` dedupes
  recovery: server 409/conflict outcomes already carry a conflict code plus
  one "refreshed; review/retry" sentence (`wb*ErrorConflict`), so they are
  shown alone; pre-check drift (no server message) shows the stale sentence
  plus the short refresh hint; approval internal stale fallbacks use the
  approval key. Conflict code strings (`wbGoalErrorConflict`,
  `wbControlErrorConflict`, `wbSteerErrorConflict`,
  `wbTakeoverErrorConflict`, `wbHoldErrorConflict`) contain no approval
  wording. Tests assert no "approval"/"审批" in non-approval stale/409 copy
  and that the refresh hint does not repeat "review … before trying again".
- **P2 — duplication removed:**
  - **P4 confirm:** the long `#consoleConfirmControlText` paragraph is removed;
    the dialog is title + summary (`Task … · run … · epoch …`) + two
    consequences (action-specific effect + shared server-authority sentence) +
    optional reason + Cancel/confirm.
  - **Takeover confirm:** `#consoleConfirmTakeoverText` is one clear mode
    statement (`Same-node takeover: workspace fork on this node.` /
    `Cross-node takeover: workspace bundle relay to the selected node.`, zh
    同节点/跨节点接管…); consequences are distinct: (1) closes the current run
    and queues a new run on the target (plain "Same node" via
    `wbTakeoverSameNodeShort` / node id, updated when target changes), (2) new run starts from the workspace snapshot captured at
    takeover (later edits not included), (3) pending approvals superseded /
    in-flight controls expire / goal version retained, (4) queues until claimed
    and fails closed — "fork"/"派生" appears once in the confirm; no duplicated
    "Mode:" or "Closes the current run…" text.
  - **Steer confirm:** instruction-preview echo removed; `#consoleConfirmSteerText`
    is short guidance ("Review or edit the instruction below before sending."),
    the editable `#consoleConfirmReason` field is the only instruction copy, and
    the field hint is "Empty instructions are rejected.".
  - **DONE/unavailable controls:** `#consoleControlPhase` is `hidden` whenever
    no control action is available, so `#consoleControlsUnavailable` ("No
    manual controls available in this phase.") is the single visible message;
    `#consoleControlPhase` stays in the DOM with `data-phase` for readers.
    Control-state copy is humanized (`Done — no further control actions.`,
    `Blocked — the task cannot proceed.`, `Stopping — …`, `Queued — …`,
    `Waiting for a decision — …`).
  - **Approvals heading:** panel `#consoleApprovalsTitle` is visually hidden
    (`ac-sr-only` + `hidden`, `data-heading-dedupe="approvals-tab"`); the visible
    heading is the tab heading `#consoleTabHeading-approvals` (one visible
    "Approvals" heading; ID kept for `aria-labelledby`/readers).
  - **Goal current-goal summary:** `#consoleGoalCurrent` now shows version/
    scenario/issue, objective, clause/ref counts (`allowCount`/`denyCount`/
    `acceptanceCount`/`sourceCount`), and key constraints (first 2 allow/deny
    clauses + "+N more"); the full clause/acceptance/source dump moved into
    collapsed `details#consoleGoalCurrentDetails` (summary
    `#consoleGoalCurrentDetailsSummary` "Full goal clauses (N)"), preserving
    `[data-wb-goal-current="allow|deny|acceptance|sources"]` for readers; the
    default Goal text no longer exposes raw acceptance IDs (`AC01` etc.).
  - **Advanced editor:** clause/ref rows use `.ac-field` label-above fields and
    `.ac-btn` actions. `#consoleRoot label` sets row direction with ID
    specificity, which squeezed `label.ac-field` spans and wrapped labels
    mid-word ("Actio n"); `#consoleRoot label.ac-field` now stacks
    label-above-control (`flex-direction: column; align-items: stretch`), and
    advanced/confirm labels use `overflow-wrap: normal; word-break: normal` (no
    `overflow-wrap:anywhere` mid-word breaking; labels wrap only at word
    boundaries). Geometry probes at 1440/1024/390/320 confirm labels are not
    mid-word-broken and rows/grid stay within the viewport (`ac-wb-goal-clause-grid`
    auto-fit, ref rows flex/wrap, mobile column).
- **P2 — humanized phase codes in unavailable one-liners:** `wbHoldUnavailable`
  ("Hold is only available while the task is running. Current phase: Done."),
  `wbSteerUnavailable` ("…preparing, correcting or running with a known run and
  epoch…"), takeover PHASE_NOT_ALLOWED reason ("…holding, waiting for a
  decision, or awaiting acceptance (current: Done)"), control-state callouts
  and takeover busy/in-progress status/state labels use readable labels
  (`controlReceiptStatusText`, `takeoverStateText`). Phase codes remain in
  `data-phase`/metadata for readers and diagnostics.
- **Tests/verification:** `stage6c_behavior.mjs` (6: domain stale copy
  en+zh, humanized unavailable/control copy, trimmed confirm copy, Goal current
  summary/i18n keys, new 6C i18n coverage, plain-copy code scan);
  `test_stage6c_static_contract` (apply signature fix + applied-message removal,
  domain stale helper/hooks, removed P4 content, takeover/steer/Goal-current/
  approvals/control-DONE structure, humanized copy, CSS, README/counts); 6B
  static guard adapted (`consoleConfirmControlText` now absent); workbench
  `wbHoldUnavailable` assertion humanized. Browser probes: full Apply cycle
  (compile/apply/edit/recompile/apply, `data-stale` + Apply/Submit states);
  DONE single unavailable + no uppercase phase codes; approvals visible h2
  count = 1; P4/takeover/steer confirm trimmed; non-approval drift stale copy
  contains no "approval", approval 409 stale contains approval; advanced editor
  at 390 zh/dark (all `.ac-field`/`.ac-btn`, no overflow); 5s retention; axe;
  legacy unchanged.
- **Limits/deferrals:** Verify terminology, accessibility, visual layout and native support on the target devices. Legacy `?legacy=1`,
  positive-approval direct submit, in-memory review note, and server-authority/
  no-optimistic rules are unchanged. `confirmSteerEcho` and
  `controlConfirmText` helper/i18n strings remain unused for compatibility;
  `#consoleConfirmControlText` is intentionally absent from the DOM.

### Explicit harness selection — no implicit codex default

User-priority change layered on top of Stage 6C/7A WIP: Web no longer assumes
`codex` anywhere. Scope `clients/web` only; no backend/contracts/deploy changes;
legacy `?legacy=1` updated only for the harness requirement.

- **New console (`console/core/goal.js`, `wizard.js`):** `createEmptyDraft` no
  longer falls back to `"codex"` and no longer copies `defaults.nodeId`:
  new tasks start with `execution.harness=""`, `harnessExplicit=false`,
  `harnessSource=""`, `selectedNodeId=""`. Step 3 now starts with an explicit
  harness selector (`#wizardHarnessSection`, radios `#wizardHarnessCodex` /
  `#wizardHarnessClaude`, initial none; an explicit custom value from a
  restored draft renders as a third option) before nodes. No node API call or
  auto-selection happens while the harness is empty; `#wizardHarnessRequired`
  says "Select a harness first to see matching nodes.", `#wizardNext3` is
  disabled and `#wizardNextBlocked` repeats the reason. Selecting a harness
  sets the explicit marker, fetches nodes for that harness, and enables Next
  only when an online compatible node is selected. Switching harness clears
  `selectedNodeId`/`execution.nodeId`, resets compatibility and reloads nodes;
  no compatible node shows `#wizardNodeNone` with the reason and runner
  guidance (`--harness <selected>`, e.g. `--harness codex` / `--harness claude`),
  never a silent codex fallback. `step3Valid`, `nodeSelectionReady`,
  `updateCreateButton` and `submitCreate` all require the explicit harness and
  node; `buildCreateRequest` returns `HARNESS_REQUIRED` (step 3 / target
  `harness`) when empty and the create body carries the selected `harness`
  value; an empty harness never POSTs. The harness input was removed from
  `#wizardAdvancedExecution` (mode/capability/SOP remain there).
- **Drafts:** only a session choice with the explicit marker
  (`execution.harnessExplicit === true` or `harnessSource === "explicit"`)
  survives `serializeDraft`/`restoreDraft`. Old drafts without the marker
  (including those that stored `harness:"codex"`/a node) clear harness/node,
  return to Step 3 (`wizardHarnessReselect`) and require reselection; new
  tasks never inherit harness/node from defaults, cached prefs or node lists.
- **Legacy path:** `index.html` no longer has `value="codex"` on `#nodeHarness`
  or `#harness` (`#harness` is empty with an explicit placeholder + required
  hint `#harnessRequiredHint`); `app.js::getCreateDefaults` returns `""` when
  the harness input is empty (no `|| "codex"`). `createTask` validates the
  explicit harness before building the body/POST: empty shows a clear
  `HARNESS_REQUIRED` error (`#createTaskAlert`, "Harness is required: enter the
  harness explicitly (for example codex or claude). Nothing was submitted; the
  form was preserved.") and performs **no POST**; the input event disables
  `#createTask` and shows the hint while empty. Legacy node filter defaults
  unfiltered: `loadNodes` sends no query when `#nodeHarness` is empty and only
  adds `harness=<selected>` (plus `requiredMode`) when an explicit filter is
  entered — never an implicit codex filter.
- **Tests/README:** `wizard_behavior.mjs` (now **17 checks**) covers empty
  drafts/no defaults, explicit harness in the create body, `HARNESS_REQUIRED`,
  explicit custom harness preservation, explicit draft round-trip and old-draft
  clearing; `client_behavior.cjs` (now **85 checks**) adds legacy explicit
  harness (empty blocks create/no POST, hint/disabled, empty body harness,
  unfiltered node filter, explicit harness carried); `test_console_wizard_stage1b_contract_and_entry`
  and `test_index_and_static_assets_are_served` add static guards for the new
  IDs, `HARNESS_REQUIRED`, no `|| "codex"`/`value="codex"` in production, draft
  markers and README wording. Residual search: no `|| "codex"` or
  `value="codex"` remains in `clients/web` production files; `codex` remains
  only as an explicit choice/example and in existing API/fixture/test data.
- **Limits:** harness values remain server-validated strings; the selector
  offers Codex/Claude plus any explicitly restored custom value, and unknown
  explicit values are sent as-is (no silent rewrite). Node compatibility and
  create authority remain server-side; the browser only gates UI/POST. Legacy
  cards remain English; only the harness requirement/error copy changed there.
  No backend/contract/API changes; Stage 7B decision-reason and Stage 5B
  persistence remain deferred.

### Stage 7A: Orca-style review workbench

Stage 7A adds an Orca-inspired review UI to the approval preview **without new
APIs, runtime dependencies, syntax highlighting or server persistence**. It
parses the existing bounded `preview.files[].diffText`; comments and reviewed
progress live in page memory only. Scope is `clients/web` only; no
backend/contracts/deploy changes; legacy `?legacy=1` unchanged.
Use the `--stage7` fixture for review checks.

- **Pure module `console/core/review.js`** (routed in `clients/web/server/routes.py`, precached by
  `sw.js`; no DOM/network/storage): unified diff parser (`@@ -a,b +c,d @@`;
  old/new line numbers; context/add/remove; `\ No newline` marker; binary and
  malformed/unparsed/truncated detection; bounded rows/fields), unchanged-run
  folding (`UNCHANGED_FOLD_THRESHOLD=4`, boundary rows kept, changes never
  folded), F7 change list + wrap-around stepping, whitespace marker
  visualisation (`·`/`→`), narrow-force-unified mode (`DIFF_NARROW_MAX=700`),
  comment text normalization (plain text, CRLF→LF, controls stripped, ≤500,
  empty/too-long/max-12/total-6000 errors), anchor labels (`path:Lx`,
  `path:Lx-Ly`, file `path`), line selection/shift-range/extend helpers,
  viewed progress/next-unviewed, batch composition (note + refs + unresolved
  comments only, resolved excluded), and pending-approval queue summaries.
- **Rich diff viewer (`#consoleApprovalPreview` / `#consoleReviewDiff`):**
  preview remains **collapsed by default** (`#consoleApprovalPreviewDetails`);
  expanding shows summary `#consoleReviewDiffSummary` ("N files · +A −D"),
  `#consoleReviewViewedProgress` ("Viewed x/y files"), `#consoleReviewCommentCount`
  (singular/plural), session-only note `#consoleReviewProgressNote`, toolbar
  `#consoleReviewDiffToolbar` (`#consoleDiffPrevChange`/`#consoleDiffNextChange`
  + `#consoleDiffChangePosition`, `#consoleDiffWrapToggle`,
  `#consoleDiffWhitespaceToggle`, `#consoleDiffModeUnified`/`#consoleDiffModeSplit`
  with split disabled at ≤700px + `#consoleDiffNarrowHint`, `#consoleDiffExpandAll`/
  `#consoleDiffCollapseAll`, F7 hint), file tree `#consoleReviewFileList`
  (directory groups, path/status/+−/binary/protected/outside/truncated markers,
  Viewed checkbox, Comment-file and jump buttons), and per-file sections
  `[data-preview-file]` (existing `data-path/status/truncated/protected/outside-allow/binary`
  attrs retained) with collapse toggle, hunk/line rows (`[data-diff-hunk]`,
  `[data-diff-row]` with `data-path/hunk-index/row-index/row-type/old-line/new-line/
  data-change/data-selected`), dual line numbers, semantic add/del/context
  colours, fold rows (`[data-diff-fold]` "N unchanged lines — show"), no-newline
  rows, raw fallback and existing `[data-wb-diff-text]` preserved in a collapsed
  "Raw diff" details. Side-by-side renders old/new columns above 700px only;
  narrow screens always render unified (`data-narrow-forced="true"`). File
  binary/omitted/truncated/malformed notices remain honest; the preview grid,
  warnings (`#consoleApprovalPreviewWarnings`), malformed and none states keep
  their existing IDs/fields.
- **Selection across folded context (reviewer P1/P2 fixes):** Shift-click extends
  from the remembered anchor in **either** direction (upward click yields the
  full range, e.g. L8–L21, instead of collapsing to the anchor); clicking the
  anchor again collapses to a single row. `ExtendUp`/`ExtendDown` step over
  **visible** rows only (`nextVisibleRow`), skipping folded context runs, so the
  range endpoint and inline composer always land on a rendered row. Opening a
  composer for a range whose anchor sits inside a folded run auto-expands that
  fold (`reviewEnsureRowVisible` / `reviewExpandedFoldsFor`), and a fallback
  composer container (`[data-review-composer-fallback]`) guarantees the input
  is never silently dropped; `#consoleReviewCommentSelected` / `c` / row
  Comment always open a visible composer that can save.
- **In-memory review comments:** hover/focus per-row **Comment** button
  (`[data-review-action="diff-row-comment"]`), file-level comment button
  (`[data-review-action="diff-file-comment"]`), line click/shift-click range in
  the same hunk, and accessible range controls in `#consoleReviewSelectionBar`
  (`#consoleReviewCommentSelected`, `#consoleReviewExtendUp`/`Down`,
  `#consoleReviewClearSelection`; `c` shortcut when not in an input/dialog/open
  overlay, selecting the first change when nothing is selected). Desktop uses
  inline composer (`#consoleReviewCommentComposer`, `#consoleReviewCommentInput`
  maxlength 500, `#consoleReviewCommentCounter`, `#consoleReviewCommentError`,
  `#consoleReviewCommentSave`/`Cancel`); narrow screens (≤700px) open the
  composer in a **bottom sheet via the shared overlay controller**
  (`#consoleReviewCommentSheetDialog`/`Panel`; `#consoleReviewCommentSheetInput`,
  `#consoleReviewCommentSheetCounter`, `#consoleReviewCommentSheetError`,
  `#consoleReviewCommentSheetSave`/`Cancel`; Escape/backdrop cancel, focus lands
  on the panel so scrolling never raises the keyboard). Comment cards
  `[data-review-comment]` show anchors (`[data-review-comment-anchor]`
  `path:Lx`/`path:Lx-Ly`/file path), plain-text body (`textContent` only,
  newlines preserved), Edit/Delete/Resolve/Reopen; resolved comments collapse
  into `[data-review-comment-resolved]` details; `#consoleReviewStatus`
  announces actions. Max 12 comments, ≤500 chars, total ≤6000, plain text only.
- **Memory keys and reset:** comments, viewed files, selection, composer draft
  and diff view prefs live under `state.wb.review`, keyed by
  `taskId+approvalId+boundDigest+previewDigest(+paths)`; they survive tab
  switches and 5s refreshes, and reset on task switch/Back/reload, approval
  switch or a new boundDigest/previewDigest. No `localStorage`/server writes.
  Copy was refreshed in Stage 8 P2 and updated in Stage 15: session drafts
  (not yet submitted), resolved/file-level/unsubmitted comments and viewed
  progress stay session-only; when a decision is recorded, unresolved non-empty
  line comments are **saved as structured annotations with the decision** and
  visible to other approvers, while a note batch sent as a decision reason is
  also stored with the decision (approval history/audit export) and delivered
  to the node as untrusted guidance (`reviewCommentSessionOnly` /
  `reviewDiffSessionNote` / `reviewBatchHonest`).
- **Batch apply ("Send N notes"):** inside the existing review-note disclosure
  (`#consoleReviewNoteDetails`), `#consoleReviewBatch` summarizes unresolved/
  resolved comments, offers `#consoleReviewBatchSend` ("Send N note(s)" for
  unresolved comments only; disabled when none), produces
  `#consoleReviewBatchPreview` and actions `#consoleReviewBatchCopy`,
  `#consoleReviewBatchUseGoal`, `#consoleReviewBatchUseSteer`; the freeform
  note (`#consoleReviewNoteInput`), file refs, and unresolved comments form the
  batch, resolved comments are excluded, and the existing Stage 5A IDs/buttons
  (`#consoleReviewNoteCopy`, `#consoleReviewNoteUseGoal`,
  `#consoleReviewNoteUseSteer`, files/line/refs, Copy, apply to P3 reason /
  steer) remain and now operate on the same batch (note-only behavior is
  unchanged when there are no comments). **Decision-reason wiring is delivered
  by Stage 7B-UI** (see below): positive choices send the batch as `reason`
  when non-empty; non-positive confirm dialogs prefill it as an editable
  optional reason; reasons appear in approval history/audit and reach the node
  as untrusted guidance. Comments are persisted only as decision annotations
  in Stage 15 (below); a batch alone does not save annotations.
- **Viewed progress + review queue:** per-file Viewed checkbox
  (`[data-review-viewed]`), progress `Viewed x/y files`, `#consoleReviewNextUnviewed`
  (expands/scrolls to the next unviewed file), `#consoleReviewViewedReset`;
  never blocks decisions. Approvals tab adds compact `#consoleReviewQueue`
  (`#consoleReviewQueueSummary` "N pending · kinds · earliest <countdown>")
  **only when >1 task-local PENDING approval** (single-pending Approvals
  layout/height stays identical to Stage 6C), together with
  `#consoleNextPendingApproval`
  (`data-next-approval-id`, cycles through the task's PENDING rows; a
  non-executable pending row loads honestly with disabled choices; no server
  queue/write changes). Default pending selection is unchanged.
- **Mobile (390/320):** unified only (split disabled + hint), 44px rows/line
  buttons/comment buttons/toolbar/file rows/sheet controls, code scrolls inside
  the focusable row button with no page horizontal overflow, comment composer in
  the shared bottom sheet, axe 0 critical/serious/moderate at 390 (preview +
  sheet) and 320 no overflow.
- **Tests/docs:** new pure `tests/stage7a_behavior.mjs` (14 checks),
  `test_stage7a_behavior_script` and `test_stage7a_static_contract` cover routing, review notes and offline assets.
- **Limits/deferrals:** Stage 7A's in-memory comments/viewed progress remain;
  Stage 15 (below) now persists unresolved, non-empty, line-anchored comments
  as decision annotations (5B v0); resolved/file-level/viewed progress stay
  session-only. Decision-reason send/display is delivered by **Stage 7B-UI**
  (below); no syntax highlighter, no
  runtime dependencies, no new API/build tooling; no PR/Issue/GitHub
  integration, no multi-pane/Design Mode. Preview/diff bounds, truncation,
  redaction and advisory semantics are unchanged; the viewer only parses the
  already-bounded `diffText`. Legacy `?legacy=1` and all Stage 1–6C behavior are
  unchanged. Stage 7C owns attention/density/palette/inbox.

### Stage 7B-UI: reviewer decision reasons — send/display

Stage 7B-UI wires the coordinator 7B contract into the web review surface
(`clients/web` only; no backend/contract/deploy changes). It builds
on Stage 7A's in-memory review-note batch and keeps legacy `?legacy=1`,
explicit-harness selection, and all Stage 1–6C/7A behavior unchanged.

- **Review note → decision reason:** the batch = freeform review note
  (`#consoleReviewNoteInput`) + file refs + **unresolved** in-memory comments
  (resolved excluded), composed by `reviewNoteComposedFor` and normalized like
  the coordinator (CRLF/CR→LF, C0 controls except `\n`/`\t` stripped, trimmed;
  `normalizeDecisionReason`, max **2000**, **never silently truncated**).
  Positive direct choices (`CORRECT`/`ACCEPT`, `data-confirm="false"`) submit
  directly and send the batch as `reason` **only when non-empty**:
  - empty/whitespace batch → exact legacy **4-field** body
    `{choice, expectedTaskRev, expectedApprovalRev, boundDigest}` (no `reason` key);
  - non-empty batch → **5-field** body `{...4, reason}` (normalized text);
  - idempotency key stays `ui-decision:<approvalId>:<choice>:<approvalRev>:<taskRev>`
    (format unchanged; reason is part of the server payload digest);
  - batch >2000 → **no POST**; inline `#consoleDecisionError[data-code="REASON_TOO_LONG"]`
    with `wbErrorReasonTooLong` (count/max) and focus on the error; nothing is
    truncated or optimistically recorded;
  - the long-standing choices hint `#consoleApprovalChoicesHint`
    (`wbApprovalVetoDirectHint`) explains that positive choices send the batch
    as the reason and non-positive choices open a confirmation with an
    optional prefilled reason.
- **Veto / non-positive confirmation:** `openDecisionVetoConfirm` uses the
  shared `#consoleConfirmDialog` with an **optional multiline**
  `#consoleConfirmReason` field (`maxlength=2000`, counter
  `#consoleConfirmReasonCount` "n / 2000", over-limit marked
  `data-over="true"`), label `confirmDecisionReasonLabel` ("Reviewer reason
  (optional, max 2000)"), hint `confirmDecisionReasonHint` (visible in
  approval history/audit; delivered as untrusted guidance; never changes
  permissions/approval authority), placeholder `confirmDecisionReasonPlaceholder`.
  It is **prefilled with the full current batch** (even when >2000: counter
  shows over-limit and inline `#consoleConfirmReasonError` blocks submit until
  shortened — no silent truncation), editable, and may be cleared. Empty/
  whitespace → reason omitted (4-field body); non-empty normalized → 5-field
  body (`data-confirm-kind="approval-veto"`, `data-reason-max="2000"`).
  Consequences (including updated `confirmVetoConsequence3`), danger style,
  stale pre-check/409 no-replay, in-flight busy, network-error retry, focus,
  Esc and close behavior are preserved; server-confirmed only (no optimistic
  DECIDED state).
- **Decision history (server facts only):** `approvalQuorum` carries each
  server `decisions[].reason` (bounded ≤2000; null/missing/legacy → `""`);
  synthetic legacy DECIDED with no rows exposes no reason. In
  `#consoleApprovalDecisions`, each `[data-decision-row]` gets
  `data-has-reason="true|false"`; non-empty reasons render a
  `[data-decision-reason]` block (`data-reason-length`,
  `data-decision-reason-long`) with label `[data-decision-reason-label]`
  ("Reviewer reason"/"评审意见") and `[data-decision-reason-text]` (textContent
  only; multiline preserved with `white-space: pre-wrap`). Short reasons show
  inline; long reasons (>280 chars or >4 lines) render inside a collapsed
  `<details data-decision-reason-details>` with summary
  `wbDecisionReasonLongSummary` ("Reviewer reason (N chars)") — expandable.
  Partial/quorum approvals show each actor's own reason; legacy/null shows no
  reason node. The top-level `decisionReason` is not separately rendered
  (per-decision rows are authoritative); no optimistic insertion — the history
  updates from the refreshed server detail, including after 5s refresh.
- **422 / error handling:** `mapDecisionError` maps `422`/`VALIDATION_ERROR` to
  `wbErrorValidation` ("Decision rejected ({code}): {message}…", no refresh,
  message shown) while 409/412/stale conflict/KEY_REUSED mappings keep their
  refresh/no-replay behavior; network failures keep inline retry semantics.
- **Honest copy (en+zh):** `reviewNoteHonest`, `reviewBatchHonest`,
  `reviewBatchNote`, `reviewBatchDecisionHint`, `wbApprovalVetoDirectHint` and
  `confirmVetoConsequence3` replaced: notes/unresolved comments form a batch
  that is sent as the decision reason for positive decisions (or prefilled and
  editable in the veto confirmation); reasons appear in approval history and
  audit export and are delivered to the node as untrusted guidance; they never
  change permissions or approval authority; at 7B time comments/annotations
  themselves were session-only — this is superseded by Stage 15: unresolved
  non-empty line comments are now saved with the decision as structured
  annotations (visible to other approvers); resolved/file-level/unsubmitted
  comments stay session-only. Outdated "submits decisions without a reason /
  A3 reason visibility/delivery not enabled" copy is removed from current
  UI/README wording (kept only as historical context where explicitly marked).
- **Tests/docs:** new pure `tests/stage7b_behavior.mjs` (8 checks: reason
  normalization/≤2000/no truncation, 4-vs-5-field body, unchanged key,
  partial/quorum/legacy reasons, display threshold, 422/409 mapping, long
  batch blocking) + `test_stage7b_behavior_and_static_contract` in
  `test_web`. Exercise the four-field and five-field request bodies and verify history across a refresh.
- **Limits/deferrals:** reviewer reasons are bounded untrusted human text
  (≤2000 normalized; client never truncates silently); they are server-confirmed
  and visible only in approval detail history/audit export (overview/needs/
  notifier still exclude them); they never expand permissions, override goal/
  write boundaries or change approval authority; Stage 5B v0 annotation
  persistence is delivered by Stage 15 (below); annotation threads/editing
  saved annotations/P3-STEER annotations/node annotation delivery, reason
  editing after submit, per-decision reason search/export UI, and native/AT
  verification remain deferred; no
  backend/contract/deploy changes (delivered separately by coordinator/node
  7B); comments remain session-memory. Stage 7C (attention/palette/inbox/
  settings) is not part of this freeze.

### Stage 8: Approver default view redesign — decision card, Next-step hero, low-noise chrome

The default view emphasizes the decision. Review tools remain one click away.

**Approvals default = decision card** (`#consoleApprovalDetail`, same
`data-approval-id/kind/state/executable/can-decide` attrs):
- `#consoleApprovalDetailTitle` → human title (`Correction requested` / `Final
  result awaiting acceptance` / `Decision recorded` / `Approval expired`);
  `#consoleApprovalStatus` badge (`Waiting for a decision` / `Decided` /
  `Expired`); one human countdown `#consoleApprovalCountdown`
  (`Expires in ~14 min` / `约 14 分钟后过期`; `<1 min` / `不到 1 分钟`;
  `~2 h` / `约 2 小时`; no seconds anywhere default; raw values stay in
  `data-*`/technical details).
- `#consoleApprovalChangeSummary` shows `scenario · N files · +A −D` **without
  expanding preview** (computed from normalized preview; no preview →
  `... · No file preview`; malformed → `... · Preview unavailable`).
- `#consoleApprovalWho` = creator sentence (`asked for a correction` /
  `submitted this result for acceptance`) + reviewer position (`You are an
  approver, not the creator.` / `You can decide this approval.` / creator-block
  sentence) + `#consoleApprovalQuorum` (`2 people need to approve · 0 recorded ·
  2 remaining`, `1 approver needed`, complete wording). **Gate 8 P1 consequence
  line** `#consoleApprovalConsequence` (`data-consequence="approve|accept"`):
  CORRECTION "Approving records your vote; the task continues once all required
  approvals are recorded. Other choices let you ask for a new plan, request a
  revision, or cancel the task."; FINAL "Accepting records your vote and
  completes the task; sending it back asks for revision." (visible default, 0
  tokens, one advisory). Pending partial adds
  `#consoleApprovalLatestDecision`; DECIDED adds `#consoleApprovalOutcome`
  (`Decision recorded: Accept result · erin@example.com`); unavailable/decided/
  expired/self shows one `#consoleApprovalBlockedReason` with no choice buttons
  (`#consoleApprovalChoices` hidden/empty).
- `#consoleApprovalChoices`: CORRECTION = primary `CORRECT` (`Approve
  correction`) + `<details id="consoleApprovalOtherChoices">` (summary
  `#consoleApprovalOtherChoicesSummary` `Other choices`) with `REPLAN` /
  `REQUEST_REVISION` / `CANCEL`; FINAL = primary `ACCEPT` (`Accept result`) +
  direct secondary `RETURN` (`Send back for revision`). All six choices remain
  reachable; every button keeps `data-wb-action="decide"`, `data-choice`,
  `data-confirm`, `data-positive-choice`, `data-destructive`, `data-approval-id`
  and `data-focus-key`. Choice labels per 29 §4.5; API choice values unchanged;
  confirm titles use semantic base (`Cancel task as a veto?`) and are
  kind-specific: **FINAL RETURN** is `Send back for revision?` with a "Sends the
  result back for revision; the server decides…" consequence (no veto/quorum
  wording), while CANCEL (and CORRECTION non-positive choices) keep the
  single-approver veto/quorum consequence. Shared dialog,
  `#consoleConfirmReason*` (≤2000, prefill/edit/clear), 4/5-field bodies,
  422/409/stale/no-replay/no-optimistic semantics are unchanged.
- `#consoleReviewChangesToggle` (in `#consoleApprovalActions`, after
  `#consoleApprovalChoices`; `aria-expanded`/`aria-controls`) opens on-demand
  `#consoleReviewChanges` (always in DOM, `hidden` until open; state persisted
  in `state.wb.disclosures["<id>:review-changes"]`; resets with approval/task).
  Inside is the existing `#consoleApprovalPreviewDetails`/`#consoleApproval
  PreviewSummary` ("Changed files & diff"), auto-opened on first open, with ALL
  7A capability unchanged: file tree/stats, dual line numbers, fold, F7/Shift+
  F7, wrap, whitespace, unified/split, Viewed, comments (≤500/max12/unresolved
  batch/Copy/P3/steer/resolve/edit/delete), mobile bottom sheet. **≤700 never
  renders F7 prev/next, the F7 hint, the Unified/Split switch, or the narrow
  hint** (unified only; toolbar = wrap/whitespace/expand/collapse). Default
  page renders no diff toolbar; preview is closed inside the hidden region.
- `#consoleReviewNoteDetails` remains default-closed (outside Review changes,
  before it) with summary `#consoleReviewNoteSummary` = "Add a note for the
  record (optional)" and all `#consoleReviewNote*` / `#consoleReviewBatch*` IDs;
  `#consoleApprovalChoicesHint` (honest decision-reason guidance) moved inside
  this disclosure. P2 copy at Stage 8 time said notes/comments are
  session-only and not saved as structured annotations; **superseded by
  Stage 15**: unresolved non-empty line comments are saved with the decision
  and visible to other approvers, while resolved/file-level/unsubmitted
  comments stay session-only; the note batch sent as a decision reason is
  stored with the decision (approval history/audit export) and delivered to the
  node as untrusted guidance; never changes permissions/approval authority.
- Disclosures (all default closed; native `<details data-wb-disclosure>`):
  `#consoleApprovalDetails` (moved `#consoleApprovalList`, maker-checker/self/
  already-decided/not-executable alerts, `#consoleApprovalPreflight`),
  `#consoleApprovalTechnicalDetails` (full `[data-wb-detail]` meta grid + raw
  approval id/kind/raw state/revs/digests/executable + task id/rev/raw phase/
  run/epoch/node/creator/scenario + preview metadata/flags + `#consoleTechnical
  Json`, `#consoleTechnicalCopy`), `#consoleApprovalDecisionsDetails`
  (`#consoleApprovalDecisions` 7B rows/reasons/long-collapse/legacy null/
  partial/quorum unchanged; summary `Decisions (N)`; **auto-opens after a
  successful decision**; reloaded DECIDED shows outcome in card, history one
  click). `#consoleDecisionStatus` / `#consoleDecisionError` /
  `#consoleDecisionNotice` stay visible in the default layer (422/409/stale/
  in-flight feedback never hidden). Queue (`#consoleReviewQueue`,
  `#consoleReviewQueueSummary` "N approvals need attention",
  `#consoleNextPendingApproval`) remains only for >1 pending, compact and
  without a second countdown. Empty: `#consoleApprovalsEmpty` "Nothing needs
  your decision right now" + `#consoleApprovalsEmptyTasks`.
- One advisory per view: `#consoleApprovalAdvisory` ("Preview and reviewer
  guidance are advisory; the server decides."); old preflight/preview/derived
  advisories are inside closed disclosures; no default raw enums/ids/digests/
  `raw PENDING`/`truncated`/`schema`/`executable`.

**Overview default = Next-step hero** (`#consoleOverviewHero`):
`#consoleOverviewCurrent` status sentence (plain language: Correction requested
— waiting for your decision / … waiting for another approver / On hold / In
progress / Task completed / blocked / queued), `#consoleOverviewCountdown`
(human, one), `#consoleOverviewWaiting` quorum or plain waiting line,
`#consoleOverviewNext` next-step sentence, one primary
`#consoleOverviewPrimaryAction` (`Review approval` / `Revise goal` / `Review
evidence`; `+ New task` is list-only, never a second primary in workspace),
`#consoleOverviewAdvisory` (one). SOP/evidence/derived note/handoff move into
`#consoleOverviewProgressDetails`, `#consoleOverviewEvidenceDetails`,
`#consoleOverviewTechnicalDetails` (+ existing `#consoleOverviewHandoffDetails`
summary now "Run handoff" with no run ids/advisory); `#consoleOverviewSummary`,
`#consoleOverviewCurrent`, `#consoleOverviewWaiting`, `#consoleOverviewNext`,
`#consoleWorkbenchWhereNow`, `#consoleWorkbenchWaitingFor`,
`#consoleWorkbenchNextStep`, `#consoleOverviewPrimary`,
`#consoleOverviewPrimaryAction`, `#consoleWorkbenchBlockedReason` retained;
`#consoleOverviewCards` wrapper and duplicate `Open Evidence & SOP` buttons
removed; SOP/evidence cards keep `#consoleOverviewSopCard` /
`#consoleOverviewEvidenceCard` inside disclosures. `#consoleOverviewCompat`
remains hidden. HOLDING/RUNNING/DONE/queued use plain-language hero lines and
unavailable rules preserved; no blank forms; previous 6C/7A heights are
superseded.

**Global chrome / profile menu:** default topbar = `#consoleTopbarBrand`,
`#consoleTopbarNav` (`#consoleTopbarTasks`, `#consoleTopbarNeeds` +
`#consoleNeedsCount` — the single needs count), `#consoleRefresh`, profile
`<details id="consoleProfileMenu">` (`#consoleProfileMenuButton` summary) with
`#consoleProject`, `[data-lang-choice]`, `[data-theme-choice]`,
`#consoleCommandButton`, `#consoleHelpButton`, `#consoleMenuSettings`,
`#consoleMenuAdvanced`, `#consoleLegacyCardsToggle`, `#consoleLegacyLink`,
`#consoleMenuAbout`. Esc closes menu + focuses summary; outside click closes;
native keyboard available. Overlay focus return skips hidden menu openers
(`core/ui.js::focusableTarget`) and falls back to the visible
`#consoleProfileMenuButton`; palette/shortcuts opened from the profile menu
return focus there on Esc (verified; confirm Esc returns to the invoking choice;
dock returns to its button). `#consoleNewTask` is visible only in list views
(hidden in workspace; not a primary competitor). Legacy cards/console and
Advanced/Developer are no longer in the default layer (menu only;
`?legacy=1` unchanged). Workspace header is Back + human title + fixed
one-time deep-link toast (`#consoleDeepLinkNotice` + `#consoleDeepLinkDismiss`;
session state, no layout height; `#consoleWorkspaceNote` keeps only non-exec
warnings). Dismissal is in-memory SPA state (no new storage; reload shows the
toast again) — recorded as a **P2 deviation**. The visible header title uses the
human scenario name (e.g. `Dual approval change`; fallback pending approval
title, else `Task`); raw task title/instruction ref live in `Technical details`
(`wbTechTaskTitle`, `wbTechInstructionRef`). Mobile comment-sheet
Esc/Cancel/backdrop returns focus to the invoking Comment/Edit control (or
row/file/comment-card fallback); `core/ui.js` skips hidden menu openers.
`#consoleWorkspaceBadges`, `#consoleWorkspaceApproval`,
`#consoleWorkspaceMeta` stay in DOM hidden as compatibility anchors; raw task
metadata lives in Technical details. Sidebar is hidden in workspace (already
styled); needs dock remains via `#consoleOpenNeedsDock` in the Needs view; the
old `#consolePendingIndicator` / `#consoleLangToggle` / `#consoleThemeToggle`
stay hidden compatibility nodes. All old IDs not listed above remain (tabs,
palette, wizard, review, confirm, etc.).

**Copy/i18n (en+zh):** choice labels updated per 29 §4.5 (`Approve correction`,
`Accept result`, `Send back for revision`, `Ask for a new plan`, `Request a
revision`, `Cancel task (veto)`); `confirmVetoTitle` semantic base; human
deadline keys `wbDeadlineLtMin/Min/Hour` + `wbDefaultExpired`; new disclosure/
status/blocked/hero/technical/empty/outcome keys; P2 honest copy refreshed
(`reviewNoteHonest`, `reviewBatchHonest`, `reviewBatchNote`,
`reviewBatchDecisionHint`, `reviewCommentSessionOnly`, `reviewDiffSessionNote`,
`wbApprovalVetoDirectHint`); `wbHandoffTitle` no longer says advisory; stale
"submits decisions without a reason / A3 not enabled" copy remains absent.

**Tests/docs:** new pure `tests/stage8_behavior.mjs` (10 checks: human
countdown, choice partition/reachability, title/status keys, change summary,
blocked reasons, reviewer position, Overview hero status/next mapping) +
`test_stage8_behavior_and_static_contract`. Browser checks use the Approvals
review card and the Overview hero to verify the default layer at desktop and
mobile sizes. Inspect all critical actions at 320 CSS pixels.
**Limits/deferrals:** at Stage 8 time 5B structured annotation persistence
was deferred; it is now delivered as v0 by Stage 15 (below). 7C attention/
palette/inbox/settings search and 29 §8 open questions remain deferred; P3/
STEER annotations, node annotation delivery, editing/deleting saved
annotations, full 5B browser recapture and hunk/line cross-check against preview
are U in Stage 15. Legacy `?legacy=1` behavior unchanged (legacy decision
reasons still not displayed/sent); fake/summary counts are never invented
(preview-less approvals say `No file preview`).

### Stage 15: 5B structured annotation persistence v0

Review annotations persist with an A3 decision and are visible to other approvers.
The coordinator requires migration 020. Only a server response confirms persistence.

- **Submit mapping (`annotationsFromReviewComments`):** at decision-submit time
  only, unresolved, non-empty, **line-anchored** 7A comments are mapped in
  session order to the pinned `annotations[]` (`path, side, line, endLine, hunk,
  body, previewDigest`; strict seven keys). Side/range come from the selected
  parsed hunk rows: all old-only → `side:"old"` with old-line min/max; otherwise
  `side:"new"` with new-line min/max (mixed old+new selections use the
  new-side range). `hunk` is the truthful `@@ -a,b +c,d @@` header locator;
  `previewDigest` is included only from normalized `boundFacts.preview.
  previewDigest` when present (schema-validated `sha256:<64>`; omitted
  otherwise — server fails closed on a supplied mismatch). Resolved comments,
  file-level comments and whitespace-only comments are **excluded** and remain
  session-only (no fake line 1). UI limits stay 12 comments ×500 chars (total
  6000); the client preflights the contract's canonical UTF-8 16KB bound and
  blocks invalid anchors/over-limit payloads with an inline error (no silent
  drop). Empty set → `annotations` omitted → exact legacy **4-field** body /
  **5-field** body with reason; non-empty adds the `annotations` field (6
  fields with reason). `decisionRequestBody(approval, choice, reason,
  annotations)`; `ui-decision:` key unchanged (server digest owns annotations).
- **Server-confirmed only:** the POST response shape is unchanged; after
  success the UI refetches approval/task state and reads
  `decision.annotations` from all decisions (`normalizeDecisionAnnotations` →
  `approvalQuorum`). Nothing is shown as saved and no comment is removed while
  the decision is pending or after a failure (drafts remain `Session draft — not
  saved yet`). On confirmed success the submitted comments are removed from
  session memory (`clearSubmittedReviewComments`) so they are no longer
  presented as unsaved drafts; file-level/resolved/unsubmitted comments stay
  session-only. Decisions auto-open when any decision has persisted
  annotations, so a second approver sees the first approver's annotations after
  refresh without an extra click.
- **Saved annotations — persisted read-only display:** `persistedAnnotationEntries`
  builds the read-only view (decision actor + honest anchor + body + side/hunk; no
  per-annotation actor is invented). `#consoleApprovalDecisions` rows render
  `[data-persisted-annotation]` lists (`#consoleDecisionAnnotations-<i>`,
  actor/anchor/body, `data-actor/path/side/line/end-line/hunk/preview-digest`);
  `#consoleReviewChanges` also lists all saved annotations in
  `#consoleReviewPersistedAnnotations` (diff review area). Missing path/line
  falls back honestly (`Anchor unavailable` / `line unavailable`), never a
  fake `Lx`. No edit/delete controls (immutable with the decision).
- **Honest copy (en+zh):** `reviewCommentSessionOnly`, `reviewCommentSaved`,
  `reviewCommentSheetHint`, `reviewDiffSessionNote`, `reviewBatchHonest`,
  `reviewBatchNote`, `reviewBatchDecisionHint`, `reviewBatchCommentsNote`,
  `reviewNoteHonest`, `reviewBatchResolvedExcluded`, `wbApprovalVetoDirectHint`
  and `confirmDecisionReasonHint` now distinguish **session drafts (not saved
  until a decision)** from **structured annotations saved with decision and
  visible to other approvers**, and state that resolved/file-level/unsubmitted
  comments stay session-only; old "Stage 5B deferred" wording is removed from
  current copy. New keys: `wbPersistedAnnotationsHeading`,
  `wbPersistedAnnotationsReviewHeading`, `wbPersistedAnnotationReadOnly`,
  `wbPersistedAnnotationSideOld/New`, `wbPersistedAnnotationAnchorUnavailable`,
  `wbPersistedAnnotationLineUnavailable`, `wbErrorAnnotationsTooLarge/TooMany/
  BodyTooLong/Anchor`.
- **Preserved:** all 7A in-memory behaviour/IDs (comments, selection, composer,
  sheet, Viewed, F7, wrap, whitespace, split, batch, queue, resolved collapse)
  and 5A note helper / 7B reason send/display are unchanged; viewed/resolved
  state remains session-only; `?legacy=1` untouched; no new API/route/SW cache
  change and no browser storage.
- **Tests/docs:** new pure `tests/stage15_behavior.mjs` (18 checks: old/new/
  mixed side+line mapping, file-level/resolved/empty exclusion, hunk/
  previewDigest, limits + canonical bytes, 4/5/6-field parity, all-decision
  persisted view, honest missing anchors, post-success clearing vs pending/
  failed drafts); `test_stage15_behavior_and_static_contract` in
  `test_web.py` also checks the review and decision copy.
- **Limits/U (5B v0):** P3/STEER annotations; node delivery of annotations
  (only reason guidance is delivered); editing/deleting saved annotations;
  @mentions; per-annotation actor/seq (actor is at decision level); hunk/line
  cross-check against the preview (backend validates string bounds only;
  previewDigest binds the preview); old production DB migration rehearsal
  (existing U1); full 5B UI capture/full browser Gate. These remain unverified/
  deferred while the v0 path above is implemented and tested.

### Stage 16: 7C-slim attention palette + approval badge + Stage 8 P2/P3 cleanup

Stage 16 is a scoped, honest subset of deferred 7C (approval attention badge +
Jump Palette only) plus the recorded Stage 8 P2/P3 cleanup; full 7C (inbox,
unread counts, browser notifications, settings search, full task-list density
redesign) remains unverified/deferred. No backend/API/approval semantics change;
no new dependencies or storage.

- **Approval attention badge (7C-slim):** `approvalQueueBadgeState` derives the
  topbar/Needs count from real overview/queue facts only: numeric count for
  `ok`/`empty`/`stale`, `…` while loading, `—` for unavailable/offline (never a
  fabricated 0). Topbar `#consoleNeedsCount`/`#consoleTopbarNeeds` carry
  `data-count-state`, `data-queue-total`, aria-label/title in every state;
  Needs header mirrors the state and shows `#consoleNeedsQueueGap` when the raw
  server queue is larger than the loaded `needsRows` (actionable-count gap is
  stated, not silently truncated). There is still one Needs count (no
  duplicate nav badge, preserving Stage 8's single-count default).
- **Jump Palette (7C-slim):** empty-query order is needs → recent tasks
  (non-DONE newest `updatedAt` first) → done tasks → actions → navigation →
  tabs/sections; search queries keep relevance/group order. Tab bar
  `#consolePaletteTabs` (All + Actions/Tasks/Needs/Tabs; arrow/Home/End keys),
  `Ctrl/⌘+1–6` quick jump for the six visible loaded items with
  `data-palette-quick`/`kbd` badges, order frozen at open
  (`applyPaletteFrozenOrder` + `frozenIds`; background refresh cannot reshuffle
  numeric targets), `#consolePaletteSeeMore` expands all loaded matches (cap
  100) and never searches the server, no-result `#consolePaletteNewTaskFallback`
  button + Enter fallback, and the loaded-only note stays. Existing palette IDs,
  actions, nav/section targets and keyboard behaviour remain.
- **Stage 8 P2/P3 cleanup:** blocked/expired Overview now passes
  `blockedCode` with precedence (`LEASE_EXPIRED`/`APPROVAL_EXPIRED`/blocked) so
  the hero + waiting line no longer claim "in progress"/"waiting for a
  decision" over the real blocked banner; confirm default summary is human
  `{summary} · {kind}` (scenario · kind) with the raw approval id confined to
  Technical details (also removed from the veto consequence copy); the mixed
  review-note batch heading is deduped (the honest session-only note remains);
  `consoleOverviewHandoffDetails` moved inside Overview Technical details (all
  real IDs/content kept; `consoleHandoff` palette target opens Technical
  details then the handoff disclosure). Deep-link dismiss across reload stays
  the documented P2/U (no browser storage added); A1/A2 wording shorthand is a
  launch-doc note, not a UI rename.
- **Tests/docs:** new pure `tests/stage16_behavior.mjs` (5 checks: palette
  attention order, tabs, frozen order, honest badge states, blocked/expired
  hero keys); `test_stage16_behavior_and_static_contract` in `test_web.py`;
  control/stage8 copy assertions updated; `node ...stage16_behavior.mjs` added
  to the test list. Check focus, badge visibility, the empty-query palette and the tabs in both themes.
- **Limits/U (Stage 16):** full 7C (inbox/unread/favicon counts/browser
  notifications/settings search/task-list density) remains deferred; full
  Stage 8 capture matrix was not re-run on this digest (U13); deep-link
  dismiss across reload remains a documented P2/U; S1–7B/Stage 15 behaviour is
  re-run through `test_web` but no new full browser Gate was captured.

### Stage 19: DONE delivery guidance — node-local export command

Stage 19 adds low-noise, read-only delivery guidance for **DONE** tasks: a
command template for the existing node-local accepted-result export CLI. There
is **no backend, no new API/network call, no server download and no fake
"exported" state**; this section only tells an operator what to run on the node
host. Run exports on the node host.

- **Placement / DONE-only:** `renderDeliveryGuidance(task)` is appended inside
  the Overview **Technical details** disclosure body (`#consoleOverviewTechnical
  Details`, after the handoff disclosure) — never in the Stage 8 default hero/
  approval layer. It returns `null` for non-DONE tasks (and `deliveryExportCommand`
  returns `""` for any phase other than `DONE`), so non-DONE views have no
  `#consoleDeliveryGuidance` node at all. No Stage 8 default-layer markup or
  approval behaviour changes.
- **Command:** pure `deliveryExportCommand(task)` in `core/defaultview.js`
  builds the node-local template with the actual shell-safe task id:

  ```
  uv run python -m node.export_result \
    --task <task-id> \
    --coordinator "<COORDINATOR_URL>" \
    --store "<NODE_STORE_PATH>" \
    --workspace-root "<NODE_WORKSPACE_ROOT>" \
    --source "<BASELINE_SOURCE_DIR>" \
    --node-id "<NODE_ID>" \
    --out "<NEW_EXPORT_DIR>" --json
  ```

  UPPERCASE placeholders are clearly marked and quoted; an unsafe task id
  falls back to `<TASK_ID>` (never raw shell text). `--run <RUN_ID>` is optional
  when the accepted run is ambiguous; node token uses `--node-token`/
  `--node-token-file` or the existing env and is never printed.
- **DOM / copy:** `#consoleDeliveryGuidance` (`data-delivery-guidance="true"`,
  `data-readonly="true"`, `data-task-id`), `#consoleDeliveryGuidanceTitle`,
  `#consoleDeliveryGuidanceIntro`, focusable `#consoleDeliveryCommand` pre,
  `#consoleDeliveryCommandCopy` (`data-action="copy-delivery-command"`),
  polite `#consoleDeliveryCommandCopyStatus`, `#consoleDeliveryGuidanceLimits`,
  `#consoleDeliveryGuidanceDocs`. Copy reuses the existing clipboard/fallback
  helper and sets only `Command copied — nothing is exported yet. Run it on the
  node host.` (or the copy-failed message) — never an "Exported/Delivered"
  success state.
- **Limits shown:** requires DONE (CLI re-checks coordinator with a read-only
  GET and fails closed otherwise); run on the node host with that node's local
  store, workspace root and a clean baseline source matching the workspace
  baseline; export is a snapshot only — not merge/release/commit/push/GitHub
  writeback/coordinator mutation (apply `result.patch` and verify yourself);
  node store read-only, only a new `--out` directory is written; no server
  download or automatic export; replace placeholders; docs pointer
  `node/README.md` → “Accepted-result export v0” and `docs/acceptance.md#export-the-accepted-change`.
- **Tests:** new pure `tests/stage19_behavior.mjs` (4 checks: DONE command/
  taskId/placeholders, non-DONE empty, lowercase done + unsafe task id,
  copy-only/no export claim) + `test_stage19_delivery_guidance_behavior_and_static`
  in `test_web.py`. The Web client cannot execute the export.

### Stage 21: takeover FAILED → BLOCKED guidance (UI-only)

Stage 21 adds a low-noise, **read-only** explanation when a task is `BLOCKED`
and its `latestTakeover.state` is `FAILED`. It is UI-only: no state machine,
permission, approval, network, retry or recovery operation is added; the task
remains BLOCKED. No backend/contract/API change.

- **Pure helper:** `takeoverBlockedGuidance(task)` in `core/stage3b.js` returns
  `null` unless `task.phase === "BLOCKED"` **and** normalized
  `latestTakeover.state === "FAILED"`; no takeover/non-BLOCKED → no guidance.
  Fields: taskId/takeoverId/sourceNodeId/targetNodeId (≤128), bounded error
  (≤240) and reason (≤200) with `errorTruncated`/`reasonTruncated`,
  `bundleSize` (int or null); error/reason text has credential-shaped fragments
  redacted (`Bearer …`, `token=…`, `secret`, `password`, `api_key`; no raw
  secrets); missing source/target/bundle remain empty/null (never fabricated).
- **Placement:** `renderTakeoverBlockedGuidance(task)` appends
  `#consoleTakeoverBlockedGuidance` right after `#consoleOverviewHero` in the
  Overview task detail, only when the helper returns data — the Stage 8 default
  Approvals/decision layer is untouched. Non-BLOCKED / no failed takeover tasks
  have no guidance node in DOM.
- **DOM:** `data-takeover-blocked-guidance`, `data-takeover-state="FAILED"`,
  `data-source-node`/`data-target-node`, `data-readonly`; bounded failure detail
  `#consoleTakeoverBlockedError`, route `#consoleTakeoverBlockedSource` →
  `#consoleTakeoverBlockedTarget`, optional `#consoleTakeoverBlockedBundle`,
  explicit `#consoleTakeoverBlockedNoRetry` ("No automatic retry occurred.
  There is no takeover cancel or retry operation for this BLOCKED task…"),
  operator steps `#consoleTakeoverBlockedNextSteps` (inspect coordinator
  audit/logs; default 8 MiB / 8,388,608-byte bundle cap plus file/uncompressed
  caps; create a new task or contact operator per runbook), docs pointer
  `#consoleTakeoverBlockedDocs` → `docs/acceptance.md#blocked-takeover` and this
  README's Run takeover section, copyable `#consoleTakeoverBlockedOperatorNote`
  + `#consoleTakeoverBlockedCopy` (`data-action="copy-takeover-blocked-note"`)
  + polite `#consoleTakeoverBlockedCopyStatus`. Copy reuses the existing
  clipboard/fallback helper; status is `Operator note copied — the task is
  still BLOCKED; nothing was retried.` (or copy-failed). There are **no retry/
  cancel buttons** and no `CANCEL_BLOCKED`/recovery operation or implication in
  UI copy; the only button is Copy.
- **Tests:** new pure `tests/stage21_behavior.mjs` (4 checks: BLOCKED+FAILED
  fields, absent for non-BLOCKED/non-FAILED/malformed, bounded + redacted text,
  honest missing fields/no recovery) and `test_stage21_takeover_blocked_guidance_behavior_and_static` in `test_web.py`.
- **Limit:** the task stays BLOCKED. There is no `CANCEL_BLOCKED` takeover
  retry or resume operation. The guidance cannot unblock a failed transfer.

### Stage 23: B9 code health — selector registry and module boundaries

Stage 23 is a bounded **code-health** slice: add a frozen selector registry and
document real module boundaries/sizes. It does **not** perform a full
`main.js`/`test_web.py` split, does not add a build chain or query framework,
and changes no behavior, approval semantics, API or state.

**Selector registry — `clients/web/console/core/selectors.js`**
- Exports `SELECTORS` (`Object.freeze`, 40 semantic key → existing DOM id
  entries; values unique, keys camelCase `^[a-z][A-Za-z0-9]*$`) and
  `SELECTOR_KEYS` (frozen keys). Coverage: Stage 19 delivery guidance (7),
  Stage 21 takeover-blocked guidance (11), Overview hero/Technical details (7),
  Stage 16 approval badge + Jump Palette (10), Stage 15 review-note /
  persisted-annotation touchpoints (5). Examples: `deliveryGuidance:
  "consoleDeliveryGuidance"`, `takeoverBlockedGuidance:
  "consoleTakeoverBlockedGuidance"`, `overviewHero: "consoleOverviewHero"`,
  `overviewTechnicalDetails: "consoleOverviewTechnicalDetails"`,
  `needsCount: "consoleNeedsCount"`, `paletteTabs: "consolePaletteTabs"`,
  `reviewPersistedAnnotations: "consoleReviewPersistedAnnotations"`.
- **Asset routing (new module):** `/console/core/selectors.js` is explicitly in
  `clients/web/server/__init__.py::STATIC_ROUTES` (JavaScript, `no-cache`, exact bytes) and in
  `sw.js::SHELL_PATHS`; `test_console_assets_are_explicitly_routed_precached_and_safe`
  covers it. The shell cache name stays `ac-web-shell-v3`: an updated SW
  installs and `cache.addAll(SHELL_PATHS)` adds the new asset to the existing
  shell cache (network-first shell; no cache-name bump needed, and v3 is pinned
  by existing SW tests/docs).
- Usage (Stage 19/21 render + copy helpers only, minimal): `import { SELECTORS }
  from "./core/selectors.js";` then `id: SELECTORS.deliveryGuidance` /
  `id: SELECTORS.takeoverBlockedGuidance`, `byId(SELECTORS.deliveryCommand)`,
  `byId(SELECTORS.takeoverBlockedOperatorNote)`, etc. That is 18 `id:
  SELECTORS.*` definitions + 4 `byId(SELECTORS.*)` lookups; the other 22
  registry ids stay literal in existing render code (no mass rename). The
  registry is **data only** — no `document`/`window`/`fetch`/`querySelector`;
  it is not a runtime selector API. Existing DOM ids and behavior are
  unchanged.
- Tests: new `tests/stage23_behavior.mjs` (5 checks: frozen/15–40 unique
  semantic keys/values; every registry id has exactly one literal-or-registry
  DOM id definition and no duplicate conflict; Stage 19 render/copy use the
  registry; Stage 21 render/copy use the registry; existing overview/Stage
  selector ids remain visible) and `test_stage23_selector_registry_behavior_and_static`.

**Module boundaries**

- **No build chain.** Register browser modules in both `STATIC_ROUTES` and
  `SHELL_PATHS`. The service worker must cache the same files the server serves.
- `console/core/i18n/` holds the `en-*.js`/`zh-*.js` dictionary slices behind
  the `core/i18n.js` facade, and `console/css/` holds the feature stylesheets
  `@import`ed by `console/console.css` in cascade order. Source-level tests
  read these as composed contracts through
  `tests/web_cases/sources.py::{i18n_source, console_css_source}`.
- `console/core/goal/`, `console/core/workbench/`, `console/core/stage3b/`,
  `console/shell/projects/`, `console/wizard/simple/` and
  `engine/controls/` hold the pure/helper modules behind the `goal.js`,
  `workbench.js`, `stage3b.js`, `projects.js`, `simple.js` and classic
  `engine/controls.js` facades (the classic helpers load before the controls
  facade). Source-level tests read the console facades and their nested
  modules as composed contracts through
  `tests/web_cases/sources.py::module_paths` (`{goal,workbench,stage3b,simple}_source`;
  the `engine/` classic chain is composed from `index.html` by
  `classic_source`).
- `console/main.js` wires the shell and owns the workspace/create/list
  lifecycle; `console/app/` holds state, controller assembly, global events,
  history, project switching and boot. User commands live in
  `console/actions/`, views in `console/panels/` and review interactions in
  `console/review/`. Simple-mode wizard helpers live in `console/wizard/`.
  Pure helpers in `console/core/` include the Stage 19 and Stage 21 guidance.
- `tests/test_web.py` keeps the unittest entry points. Browser contract
  cases live in `tests/web_cases/`. Use `tests/stage23_behavior.mjs` to
  check the registry and `quality/ui/run_refactor_checks.mjs` to check loading.
### Stage 25: Agent-drafted goal contract — choose Codex/Claude first, review, then create

Stage 25 adds the "choose an agent first, let it draft the structured contract,
human reviews it as the delivery standard" workflow to the create wizard:

- **Where:** Step 1 of the wizard, under the requirement textarea, a new
  section "让 Agent 先生成合同草案 / Let an agent draft the contract" offers
  **Use Codex to draft contract** (`#wizardAgentDraftCodex`) and **Use Claude to
  draft contract** (`#wizardAgentDraftClaude`) buttons. Clicking one is also an
  explicit harness choice for the task (it sets `draft.execution.harness` and
  clears any previous node selection; step 3 still shows the chosen harness).
- **Backend (local helper):** `POST /api/v1/goal-drafts` is handled by the web
  server itself (not the coordinator) and is **not** a task/approval/authority
  operation. It validates `{requirement, harness, acceptanceRefs?, materials?}`, builds a
  prompt with the requirement and reference-material excerpts marked as untrusted data, runs the selected CLI
  (`codex exec --sandbox read-only --ephemeral --output-schema ... -o ... -` or
  `claude -p --output-format json --json-schema ... --strict-mcp-config --tools ""`) in a temporary
  directory, and returns a **compiler-shaped draft**:
  `{schemaVersion, compilerVersion:"agent-draft:<harness>/1.0", policy,
  requiresConfirmation:true, clauses, unresolvedQuestions:[],
  warnings:["AGENT_ASSUMPTION: ..."], suggestedGoal:{instructionRef, allow,
  deny, acceptanceRefs, sourceRefs}, agentDraft:{harness, assumptions}}`.
  The model is asked for only `{instruction, allowPaths, denyPaths,
  acceptanceRefs, assumptions}` (at most 4 short assumptions); the server validates every path (repo-relative,
  no absolute/`..`/backslash/control/whitespace; ≤32 each; no overlap; at least
  one allow/deny), derives `allow`/`deny` clauses and `clauses` candidates from
  the existing Goal schema (subject DEVELOPMENT, action write, phase IMPLEMENT,
  conditions), and defaults a missing AC ref to the first allowed ref
  (e.g. AC01) with a visible warning.
- **Human review:** the wizard applies the draft through the same
  `applyCompilerResult` path as the rule compiler; the requirement text is set
  to the agent's normalized instruction, `questions` is empty, and the wizard
  advances to step 2 (clauses/acceptance) so
  the human can inspect/edit/delete clauses or acceptance refs and rerun
  preflight before creating the task. **Nothing is created by drafting**; the
  usual preflight and explicit Create task confirmation still apply. The
  agent's draft cannot grant permissions beyond what the human confirms in the
  Goal (allow clauses are still enforced by normal runtime policy).
- **Enablement:** `AC_WEB_GOAL_DRAFT`: in `dev` identity mode the endpoint is
  enabled by default (local demo); set `AC_WEB_GOAL_DRAFT=0` to disable. In
  `trusted-header` mode it is **off by default**; enabling requires
  `AC_WEB_GOAL_DRAFT=1`, the agent CLI on the web host, and explicitly
  exposing `POST /api/v1/goal-drafts` at the edge (the shipped Caddy allowlist
  does **not** expose it). It is an operator/local helper, not a new
  production service.
- **Errors:** `GOAL_DRAFT_DISABLED` 403, invalid body/JSON 400/413, invalid
  requirement/draft 422 `GOAL_DRAFT_INVALID`, CLI missing/timeout/non-zero or
  unparsable output 502 `GOAL_DRAFT_FAILED`. No tokens/secrets are echoed
  (stderr is bounded and redacted). The draft endpoint never writes the
  coordinator DB and never changes task/approval state.
- **Tests:** `clients/web/tests/test_goal_draft.py` (21 tests: schema/validation,
  path safety, AC defaults, fake Codex/Claude CLI end-to-end, fenced/envelope
  parsing, bounded material prompt handling, endpoint success/validation/disabled/405, UI/i18n wiring, Stage 25
  behavior), `clients/web/tests/test_materials.py` (9 tests for the local
  material resolver and endpoint) and `clients/web/tests/stage25_behavior.mjs` (applyCompilerResult
  + preflight with an agent-shaped response). Real model CLI invocation is not
  exercised by automated tests (fake CLI only); a manual demo with Codex/Claude
  is the operator check.
- **Limits:** local development only. There is no server-side model provider/API
  key; no production Caddy allowlist; agent output is a draft only and may
  require human edits; no automatic retry/streaming; requirement is sent to
  the selected CLI (data leaves the host according to that CLI's policy); it
  does not create a task, approve, or bypass preflight; only Codex and Claude
  are accepted harness names. Material excerpts are bounded draft context; in
  simple mode their IDs, digests and sources are persisted in Goal
  `sourceRefs` and checked by `material_citations`.

### Personal task creation and review

See the [personal guide](../../docs/personal-guide.md) for the end-to-end flow.

- The simple panel displays online project tools from node discovery. Only
  Codex and Claude have local draft drivers. The code and document starters prepare
  bounded plans locally for a writable tool such as OpenCode. Other tools
  without a draft driver can use the advanced wizard. A read-only worker uses
  `READ_ONLY` and cannot be given write grants. See [adapters](../../docs/adapters.md).
- The user reviews check descriptions. Internal references remain in requests
  and diagnostics. The node picker refreshes the selected worker, scope and
  catalog before submission. Changes require a new review. An old draft response
  cannot replace newer text or material selections.
- The selected scenario and custom approval policy survive mode changes.
  Missing or replaced templates block creation. The independent preview accepts
  the project's own policy. Legacy approval templates cannot silently substitute
  another policy in this flow.
- Original input, delivery type, document path, and development session are
  scoped to the account and project. Re-add materials after reload. Review
  decisions are never saved as draft defaults.

- The [project setup flow](../../docs/projects.md) lets the owner review,
  validate and explicitly enable a document or code starter. An existing
  configuration takes precedence. The document starter selects analysis
  and disables code changes. A code starter requires a separate trusted
  test run. Selection changes discard the validation in the browser.
- A matching code catalog on a writable tool enables a local plan. A single
  literal source file in the request can be applied with one click. The
  code-only form omits the redundant delivery-type picker. The
  declared source root and manually chosen paths remain stable while typing.
  New starters protect a disjoint test directory and require a nonempty
  change in scope plus passing regression tests on both snapshots. The
  two-check legacy format is recognized only for its original layout.
  The browser rechecks the worker and catalog before submission.
- Built-in pytest uses the trusted Host installation. [Local adapters](../../examples/code-adapters/README.md)
  require an explicit warning about user-level file and network access.
  The Web form submits only the Host revision and confirmation fields.
- A personal task with an inconclusive test result can display its earlier
  confirmed diff in the overview. This uses the existing bounded approval
  preview. Q10 carries no workspace content. The local Host bridge accepts
  `POST /api/v1/host/projects/recheck` for a specific saved bundle with
  explicit consent. A 202 means queued. A test failure, unresolved effect,
  separate approvers or an independent contract never enables this action.
  See [recovery](../../docs/projects.md#rechecking-a-saved-change).
- Immediately after onboarding, an empty tool list on the simple first step
  triggers up to four delayed discovery GETs and offers a refresh button.
  The browser preserves the request and never replays test or creation POSTs.
  Independent preview, scenario and approval checks still apply.
- On completion the overview reads the optional worker receipt even if
  the task revision stays the same. The user can verify the files with
  the [local check](../../docs/outputs.md). Manual export stays separate.
- **Analysis-doc delivery and material snapshots** — The usual default is
  a code change. Choosing **分析文档** reveals
  `#wizardSimpleAnalysisPath` (default and allowed `.md` shape come from the
  read-only `GET /api/v1/delivery-profiles` catalog; safe fallback is
  `docs/analysis.md`). The path is validated before the draft request; an
  invalid value blocks with `wizardSimpleAnalysisPathInvalid`. After the agent
  draft, `applyDelivery` rewrites the goal to a single ALLOW clause for that
  exact file (`path:docs/analysis.md`; no trailing slash = exact file), clears
  deny and acceptance refs, resets selection, and lets the catalog auto-select
  matching checks (the demo's `AC03` file exists + `AC04` path scope `docs/` +
  `AC05` material citations + `AC06` Markdown section coverage). The
  requirement is replaced by the user's original requirement + the profile's
  `instructionTemplate`/`citationPolicy` (required section keywords
  `结论/Conclusion`…`参考/References`; cite every provided material ID and
  invent none) + bounded material excerpts, capped at the profile's
  `instructionMaxChars` (8000). If the catalog request fails or is invalid the
  wizard falls back to the fixed i18n directive and path rule. The ALLOW
  clause and provenance `sourceRefs` record
  `delivery-profile:analysis-doc@v1`; the legacy `#analysis-doc-profile`
  suffix is only read for old tasks, never written by the wizard. See
  [delivery profiles](../../docs/delivery-profiles.md).
  Simple mode also sends `deliveryType` (`code` or `analysis`) in the task
  create body; on a Git project root the node planner can therefore keep
  analysis on an isolated copy and put code delivery on a development-session
  worktree (see [workspace providers and development sessions](../../docs/workspace-sessions.md)).
  Code delivery shows an optional **Development session** list
  (`#wizardSimpleDevelopmentSessionSelect`, loaded from
  `GET /api/v1/projects/{projectId}/development-sessions` for the selected node).
  Choose an available confirmed version when reviewing the plan or start
  separately. Use the name and update time to identify previous work, open
  its task in a separate tab or expand version details to compare commits.
  The selector binds the machine, preceding task, base and head
  through `developmentSession` and `expectedSessionVersion`. Restored drafts
  and conflicts require a fresh review. Busy, unconfirmed, stale or closed
  sessions cannot be selected. When starting separately on a session-capable
  node the coordinator may assign a new session. Analysis delivery hides this
  selector. See [version checks](../../docs/development-sessions.md).
  **参考资料** (`#wizardSimpleMaterials`) accepts up to 8 lines: public
  `http(s)` URLs and repo-relative local paths. The web server resolves them
  via `POST /api/v1/materials/resolve` before calling the drafting CLI; local
  files, remote URLs after redirects, text/HTML/JSON/XML only, 512 KiB per
  source, excerpt ≤1200 chars and a `sha256:` digest are returned. Loopback,
  private, link-local and reserved addresses, URL credentials, path traversal
  and binaries are rejected; any per-material error blocks the draft and is
  shown in `#wizardSimpleMaterialsStatus`. The endpoint is a local/dev helper:
  enabled by default in `dev`, disabled in `trusted-header` unless
  `AC_WEB_MATERIALS=1`; it never writes a task or repository file. Setting
  `AC_WEB_MATERIAL_STORE=DIR` additionally stores immutable content-addressed
  snapshots (see [materials and citations](../../docs/materials.md)). Resolved
  materials appear in the review and are passed to the draft prompt
  (≤900 chars per excerpt, ≤4000 total). After the agent draft,
  `applyDelivery` also merges `{ref: material:<id>, locator: "<sha256> <source>"}`
  into the Goal `sourceRefs` (the goal schema persists them with the task and
  P0 context renders `Source refs`). The new `material_citations` assertion
  compares literal `material:<16 hex>` IDs in the target file with Goal
  `sourceRefs`; missing or unknown IDs fail. The demo selects `AC05` for
  `docs/analysis.md`. `AC06` uses `markdown_sections` to require ATX headings
  matching each `|`-separated keyword alternative; keywords in body text do
  not count. By default this persists IDs/digests/sources and a bounded
  excerpt; with `AC_WEB_MATERIAL_STORE` the raw bytes/text are also retained
  for digest verification; see [materials and citations](../../docs/materials.md)
  and [ANALYSIS_DOC delivery](../../docs/analysis-doc.md). Once the task is
  accepted, the node runner mirrors changed files to `--output-dir` (demo
  default `.artifacts/output/<task-id>/`, `latest`/`latest.json`); see
  [accepted outputs](../../docs/outputs.md).
- **Optional confirmation.** `#wizardSimpleAuto` is off by default. For a
  personal legacy task, enabling it permits the open page to send one
  intermediate `CORRECT` decision. It stops on a failed write, independent
  evidence or a team policy. Code starters require manual final review.
  Other personal legacy tasks can explicitly opt in to final acceptance
  while automatic confirmation is on. Editing the plan clears that choice.
- **Regression tests.** Run `node quality/ui/run_personal_checks.mjs` and
  `node quality/ui/run_refactor_checks.mjs` from the repository root.

- **Live course correction:** while a task is `PREPARING`, `CORRECTING` or
  `RUNNING`, the Overview primary action (`data-overview-action="guide"`,
  "补充信息 / 打断") opens Goal & Controls and focuses `#consoleSteerInput`;
  the steer section is ordered before the destructive controls. The existing
  soft `STEER_RUN` path remains the only way to add mid-turn guidance, with its
  same harness limits: Codex can receive active-turn steering; Claude reports
  `UNSUPPORTED`, and a queued steer is never delivery. The same panel now
  renders `#consoleSteerInterrupt` (`data-wb-action="control-open"`,
  `data-control-kind="REQUEST_STOP"`) for an honest stop request through the
  shared confirmation dialog. That request can end the run; it does not accept
  the result, restart it, or roll the workspace back.
- **Stuck-task recovery:** a parked `VERIFYING` task (ineligible evidence, lease
  released) shows SOP `EVIDENCE_NOT_ELIGIBLE` instead of `LEASE_EXPIRED`, with a
  `#consoleSopRecovery` block and **取消任务并释放** (`#consoleSopCancel`, reuses
  the normal control confirmation). `BLOCKED` is now stop/cancel-eligible;
  P4 stop/cancel messages for a `STOPPING` task whose lease expired are claimed
  lease-less and produce the ordinary D4 receipt (the node does not clear an
  unrelated current lease). Cancelled tasks show 任务已取消 instead of SOP 已阻塞
  and overview status `wbDefaultStatusCancelled`.
- **Check matching.** Only the selected online worker supplies check cards.
  Its heartbeat may include `targets` on each catalog entry, one kind and
  path list per assertion. Protection checks such as `file_not_modified`
  need no write permission. Document plans require all checks on the actual
  file, even after editing the selection. See [document checks](../../docs/analysis-doc.md).
- **Stage 26 follow-up:** advanced step 2 no longer renders literal `null`
  when `agentAssumptionsBlock()` is empty; directory allow paths (`path:src/`,
  `path:data/`, `path:assets/`) pass preflight on the current JS (a stale page
  from before the directory fix can still show the old ambiguous-path errors —
  reload).
- **Directory allow paths:** an agent allow path ending in `/` is a directory
  (guard semantics); a path without it is one exact file. `goal_draft` and
  `classifyObjectRef` preserve the trailing slash and the prompt requires it
  for directories.
- **Limits.** The advanced editor retains explicit execution, policy and
  diagnostic fields. A legacy code worker without a catalog cannot display
  individual checks. Confirm project configuration before relying on its result.
  Analysis delivery checks file existence/scope, material-ID citations and
  heading-keyword coverage (`AC03`–`AC06` in the demo), not section content
  quality, ordering or claim-to-excerpt support; the material resolver persists IDs/digests/sources
  and bounded excerpts in the instruction/Goal `sourceRefs`, not full immutable
  snapshot bytes, and
  local test-file acceptance uses the separate operator-configured
  [local test runner](../../docs/test-runners.md), not a Web upload.

### Stage 13A: client minimum-version gate v0 headers (opt-in coordinator gate)

The coordinator has an opt-in client minimum-version gate v0 (`AC_MIN_CLIENT_VERSIONS`,
OFF by unset/blank default; see `services/coordinator/README.md` and 35 §5.4).
When a deployment enables it, non-exempt user-facing requests must send
`X-Client-Kind: web` and `X-Client-Version: 0.2`; missing/unknown/old/bad values
return 426 `CLIENT_VERSION_UNSUPPORTED` (health, node routes, accepted
node-marked requests, GitHub webhook and OPTIONS are exempt).

- `clients/web/app.js` defines `WEB_CLIENT_KIND = "web"` and
  `WEB_CLIENT_VERSION = "0.2"` (matching `clients/web/server/handler.py`'s
  `AgentConsistencyWebClient/0.2`) and attaches both headers to every `api()`
  request (legacy + console both use `api()`) and the `/identity` fetch.
- `clients/web/server/routes.py` `FORWARDED_REQUEST_HEADERS` now includes
  `X-Client-Kind` and `X-Client-Version` so the browser's headers reach the
  coordinator through the web proxy; they are compatibility metadata, not
  identity (trusted identity headers remain proxy-injected, and spoofed node
  headers are still stripped). The gate is coordinator-side only; the web
  proxy `/healthz` probe is unchanged.
- With the gate OFF (default) there is no behavior change: the extra request
  headers are harmless additive metadata. With it ON, an old cached web shell
  (missing the headers) fails closed with 426 and recovers after a reload that
  fetches the current shell; `?legacy=1` uses the same `api()` and headers.
- **Tests:** `WebClientTests.test_stage13a_client_version_headers_sent_and_allowlisted`
  and `ProxyIdentityTests.test_stage13a_client_version_headers_are_forwarded`;
  coordinator gate tests are in `services/coordinator/tests/test_client_version_gate.py`.
- **Limit:** client-supplied headers are advisory compatibility signals, not
  authentication; v0 does not verify the actual web bundle version (the served
  shell and proxy are the deployment's web version). No auth/approval semantics
  change.

### Stage 1A limits

- Stage 1A delivers the shell, design system, i18n/theme, grouped task list, Needs you, read-only Overview/Nodes/Settings/Advanced, workspace with embedded legacy cards, `?legacy=1` fallback and the legacy bridge. The guided 4-step wizard, GoalCompiler creation flow, JSON-free creation and structured Goal editor are delivered separately in **Stage 1B** (below); Stage 1A's legacy-create entry was replaced by the wizard in 1B. Stage 1C (browser/visual baseline, axe/keyboard matrix) is tracked by the ops UI harness.
- Legacy cards embedded in the workspace remain English and retain their existing dense layout/accessibility characteristics until Stage 3; they intentionally keep their original light palette/typography even when the console chrome is in dark theme (so legacy contrast behavior matches `?legacy=1`). New console surfaces are zh/en and light/dark with 44px touch targets; legacy workspace/create controls below 44px are a documented Stage-3 debt exemption (the legacy form is replaced in 1B/Stage 3). Workspace axe probes on the legacy cards are clean in both themes after restoring their native light palette and making the legacy output `<pre>` regions focusable (`tabindex="0"`).
- No path routing is introduced. Deep links keep using `?task=&approval=&project=`; opening a workspace/Review syncs those query parameters via `history.replaceState` (no navigation), and Back removes them. Stage 1A/1B avoided derived SOP progress; **Stage 2** now renders read-only Q9 SOP projections/Q10 evidence in the workspace (no execution engine, plan/evidence authority or stage-transition API; list stays phase-derived and never fetches SOP).
- `Needs you` is derived from the server's actor-scoped overview queue plus task-list enrichment; the browser cannot see approvals it is not authorized to act on and never invents rows. Approver-queue mode returns the coordinator's approver queue (own + approver projects), so an approver viewing an empty project may still see their approver-queue tasks; use a non-approver actor or clear the approver queue for empty-project states. `projectPendingApprovals` remains raw server PENDING.
- Title/detail cache reads are bounded (concurrency ≤4, cache 100 entries keyed `taskId+rev`, failures not retried until rev changes, hidden tabs skipped); titles are derived, never fabricated — missing titles fall back to IDs. Legacy codes/JSON remain in the legacy cards, not in the list/Needs-you/Overview/Nodes/Settings surfaces.
- `prefs.js` stores only locale/theme/UI toggles/default project/structured drafts under `ac.ui.v1.*`, actor+project scoped, with validation/caps/try-catch and a clear action; no server data/secrets are stored, and selection does not grant authority. Dev actor switching remains dev-only. Theme/query overrides apply to the console surfaces; the `?legacy=1` page intentionally keeps the original legacy styling.
- Browser evidence (screenshots/axe/keyboard) is produced by the dev-only `quality/ui` harness (Playwright-core + system Chrome + axe-core), not shipped in the runtime image; Stage 1A static/DOM/Node/Python checks and manual/automated Chrome smoke cover behavior, while the full screenshot matrix and independent acceptance remain Stage 1C.

## Sinan naming compatibility

User-facing brand/display, PWA metadata and console copy are **Sinan**; the old
name remains only in technical identifiers, compatibility keys and historical
evidence:

- `index.html`: title **"Sinan — Minimal Client"**, meta description
  "Sinan — approval-gated managed agent task console.", apple web-app title
  "Sinan", legacy topbar `<h1>Sinan</h1>`.
- Console: i18n `brand` "Sinan", `consoleTitle` **"Sinan Console"** /
  **"Sinan 控制台"** (document title), sidebar brand mark `.ac-brand-mark`
  **"SN"** (was "AC"), `.ac-brand-name` "Sinan", `.ac-brand-sub`
  "Console"/"控制台". Palette/dock/help/shortcuts/preflight/review-note copy
  contains no brand string.
- PWA: `manifest.webmanifest` `name`/`short_name` **"Sinan"** (description,
  theme colors, icons, start URL/scope and shortcuts unchanged); `icons/icon.svg`
  and `icons/icon-maskable.svg` `aria-label="Sinan"` + `<title>Sinan</title>`
  (glyphs are abstract checkmarks; PNGs unchanged).
- Legacy helper `app.js` sample goal text now "Hello from Sinan."; server CLI
  description/docstrings say Sinan (with historical note).
- **Unchanged technical identifiers (do not rename):** `AC_*` environment
  variables, `/api/v1` routes, `X-AgentConsistency-*` headers,
  `User-Agent AgentConsistency-*` / `AgentConsistencyWebClient/0.2`, service
  worker cache `ac-web-shell-v3` (version not bumped for the rename), prefs
  keys `ac.ui.v1.*`, `ac:<pack>` refs, DB/table/migration names, file/module
  names, CORS/allowlist/server identity header. Old-name references in
  historical Stage 1–5A evidence/docs remain as history. This README states the
  former name once, in the intro, and otherwise only in technical/historical
  contexts.
- **Stage 5A P2 corrections bundled here:** P2-1 decision-reason copy (Stage
  5A wording superseded by Stage 7B-UI: review-note batch can be sent as the
  decision reason and reasons are shown in approval history/audit; comments
  remain session-only) and P2-2 Needs-you main view unavailable state
  (`#consoleNeedsSectionError` + `#consoleNeedsSectionRetry`, `data-needs-state
  =unavailable`, count "—") instead of the normal empty state when the overview
  failed with no data; normal empty only on a successful overview load.
  Covered by `test_sinan_rename_and_stage5a_p2_static` and
  `overviewQueueState` pure checks (control 14).

## PWA / mobile install

The client can be installed as a standalone web app from a supported browser:

- `/manifest.webmanifest` declares name, start URL `/`, standalone display,
  theme/background colors and 192/512 PNG icons (any + maskable), plus SVG
  sources, plus two app `shortcuts`: Needs you (`/?view=needs`) and New task
  (`/?view=create`). The app name is **`Sinan`** (the
  manifest `description` stays "Approval-gated managed agent task client.").
- `/icons/*` contains the PNG/SVG icons; `apple-touch-icon.png` supports iOS
  home-screen installs. HTML includes manifest, icon, theme-color and
  apple-mobile-web-app metadata.
- `/sw.js` is an offline-shell service worker (`ac-web-shell-v4`). It precaches
  only the static shell (`/`, `/index.html`, `/app.js`, `/styles.css`,
  the registered scripts under `/engine/`, `/legacy/` and `/console/`,
  the `console/css/` stylesheet modules imported by `/console/console.css`,
  manifest and icons) and
  uses network-first with a cache fallback so an online launch picks up a new
  deployment while an offline launch can still render the shell and report
  network errors in Activity. It **never** intercepts or caches `/api/*` or
  `/identity`, never caches non-GET requests, cross-origin requests or partial
  range requests, and removes old `ac-web-shell-*` caches on activation.
- Deep-link navigations such as `/?task=<id>&approval=<id>` are treated as
  shell navigations (`/` / `/index.html`): network-first online, cached
  `/index.html` offline; the full query URL is never cached.
- Installation and service-worker registration require a secure context
  (`https://`) except on `localhost`/`127.0.0.1`. TLS termination at the edge
  proxy is a deployment prerequisite for installable production use.
- Offline mode is shell-only: tasks, approvals and identity always require the
  network; no task or approval data is cached locally.

## Tests

```bash
node --check clients/web/app.js
node --check clients/web/sw.js
node clients/web/tests/client_behavior.cjs
node clients/web/tests/stage2_behavior.mjs
node clients/web/tests/workbench_behavior.mjs
node clients/web/tests/stage3b_behavior.mjs
node clients/web/tests/control_behavior.mjs
node clients/web/tests/review_behavior.mjs
node clients/web/tests/ui_behavior.mjs
node clients/web/tests/stage6b_behavior.mjs
node clients/web/tests/stage6c_behavior.mjs
node clients/web/tests/stage7a_behavior.mjs
node clients/web/tests/stage15_behavior.mjs
node clients/web/tests/stage16_behavior.mjs
node clients/web/tests/stage19_behavior.mjs
node clients/web/tests/stage21_behavior.mjs
node clients/web/tests/stage23_behavior.mjs
node clients/web/tests/sw_behavior.cjs
uv run python -m unittest clients.web.tests.test_web
node quality/ui/run_checks.mjs
node quality/ui/run_stage8_checks.mjs
uv run python -m unittest deploy.tests.test_assets
```

`client_behavior.cjs` drives `app.js` through a small DOM/fetch stub to cover
`clientTaskId` rotation, auto-refresh log suppression, pending
CORRECTION/FINAL discovery and decisions, trusted/dev identity display, actor
field locking, project membership display/filtering, `X-Actor` and project
header suppression in trusted mode, service-worker registration, goal-revision
prefill/draft protection/reset, REPLAN and REQUEST_REVISION revision flows,
trusted/dev P3 submission, idempotency-key stability on retry, and
`REV_CONFLICT` / `GOAL_VERSION_CONFLICT` / validation error display. It also
covers P4 phase gating and confirmation text, Request stop retry/replay with
STOPPING -> CANCELLED only after the task refresh, UNSUPPORTED/degraded
STOPPING display, REPLAN keeping WAITING_DECISION while preserving the P3
draft, control error refresh/BLOCKED display, and epoch discovery from task
events when `currentRunEpoch` is absent. Retry coverage includes default-vs-
chosen `Retry stop`/`Retry cancel` gating and labels, retry confirmation, a
transient failure replaying the same retry key, a new key after another
degraded receipt, retry 202 keeping STOPPING and showing "Retry queued" until
the refreshed APPLIED receipt confirms CANCELLED, and
`CONTROL_IN_PROGRESS`/`CONTROL_NOT_RETRYABLE` race refresh/retry disabling.
Q6 coverage checks newest-first summary rendering (goal version, run/command,
P0/manifest digests, token estimate, renderer, evidence/omitted/summary counts,
timestamp), absence of raw refs/secret-looking content from the DOM, empty
state, bounded 5-page auto-fetch plus Load more/cursor-stuck handling, 403/404
allowlist-hint errors with stale-record retention and task-switch reset, and
preservation of P3 drafts, approvals, P4 controls and trusted-header behaviour
across audit refresh and 2s auto-refresh. Approval preview coverage checks A1
CORRECTION and A2 FINAL summary/file/diff rendering, protected/outsideAllow and
truncated/redactions warnings, bounded 24-file/60-line/12k-per-file/48k-total
diff caps, XSS payloads rendered literally with no injected elements or HTML
sinks, missing/malformed/non-executable previews, decision POST bodies staying
preview-free, and decision-button gating. Steer coverage checks active-phase/
epoch/hard-control gating, empty/oversize/NUL validation and Clear, transient
key reuse and new-key attempts, PENDING non-delivery + APPLIED/REJECTED/
UNSUPPORTED/DELIVERED/F10 reason display, instruction XSS escaping and 1000-char
bounding, stop/cancel remaining enabled while steer is PENDING (and cancel
superseding it), trusted headers, and STEER_IN_PROGRESS/REV_CONFLICT/FORBIDDEN/
INVALID_TASK_STATE notices/refresh. Takeover coverage checks safe-phase/run/
epoch/control gating and hidden active-turn states, checkbox + non-empty/
oversize/NUL reason validation, confirmation/rev invalidation, transient key
reuse and new-key serials, 202 `QUEUED` without optimistic completion, approval
SUPERSEDED refresh, queued outcome/notice, and the transition to a new run with
the handoff card; error coverage includes REV_CONFLICT, FORBIDDEN,
UNAUTHENTICATED, KEY_REUSED and INVALID_TASK_STATE refresh plus trusted headers
free of browser identity/node spoofing. Cross-node coverage checks project-node
loading (`online`/`lastSeen`, offline disabled, current node excluded, empty and
nodes-error graceful states, Refresh nodes), adaptive cross-node confirmation,
target-specific idempotency keys and retry, 202 `EXPORT_PENDING` (not complete),
Q1 `latestTakeover` `EXPORT_PENDING` → `READY` (bundle metadata) → `CLAIMED`
(new run + handoff) → historical `CLAIMED` with a new safe-phase target picker,
`TARGET_NODE_UNAVAILABLE` task/node refresh and selection reset, and
`FAILED`/`BLOCKED` progress with malformed/unknown-state handling, bounded
text, archive/raw-field omission and XSS escaping. Run handoff coverage checks all
prior/new/run/workspace/bundle/assertion/approval/manifest/instruction/effect
fields, advisory note, list/text caps and truncation notices, malformed and
missing handoff handling, XSS escaping with no injected elements, hidden raw
payloads and read-only rendering.
Goal compiler coverage checks requirement prefill/char count, local
empty/NUL/oversize validation, `baseGoal`/`acceptanceRefs`/`sourceRefs` request
shaping (and omission for invalid Goal JSON), clause rendering (explicit/
implied, confidence, spans/quotes, conditions, rationale, bindable vs
needs-binding, informational candidates), unresolved questions/warnings and
policy banners, suggestedGoal validity/loading, selection + conservative draft
mapping (sourceRef/dedupe/skip/fallback subject/confirmedBy/verification) into
`#reviseGoal` without any P3 POST, draft protection across auto-refresh, P3
submit after the draft, invalid-base and invalid-suggestion handling, 400/401/
403/404/413/network/malformed error mapping, bounds/XSS/raw-field omission and
trusted headers free of browser identity/node spoofing.
Scenario Pack coverage checks catalog loading/ordering, option/detail
rendering (risk/tags/description/requirement/acceptance note), `goalTemplate`
prefill with `instructionRef` overridden to `defaultInstruction` while other
fields are preserved (including legacy `scenario:` refs, aligned templates and
long requirement text), origin/`templateDigest` remaining the pack's canonical
values, custom draft snapshot/restore, template refresh
preserving selection/draft/version, catalog 404/403/network error and Custom
fallback, create body with `scenarioPackId`/`scenarioPackVersion` and
target-specific key/replay, 400/404/409 mismatch/unknown/network errors with
form preservation and catalog refresh/version update/selection reset, Q1
detail/list origin badges (catalog mapping/fallback/null/hidden), XSS/escaping
and no auto-create.
Maker-checker coverage checks the custom checkbox/body/key (off/on/retry/off,
target-specific key change and form preservation), scenario policy display and
automatic policy with no override (required/off/legacy default), task
detail/list policy badges and summary counts, creator self-approval gating
(exact note, disabled buttons, programmatic click blocked without a request,
refresh/audit availability), second dev actor re-gating and non-maker
regressions, trusted project/global approver gating, A3
SELF_APPROVAL_FORBIDDEN/APPROVER_NOT_AUTHORIZED/FORBIDDEN/REV_CONFLICT/
NOT_FOUND/400 mapping with refresh and preserved payload/idempotency,
`APPROVAL_POLICY_CONFLICT`, role display variants
(global/project/mismatch/none/XSS), legacy tasks without policy, the
role-approver startup queue (no creator/project filter), explicit Load
tasks/Load approver queue modes, approver pending discovery and decisions with
trusted headers, env-allowlist queue access without roles, and list
creator/`by` rendering, auto-refresh keeping the queue query, and direct
approval-id gating from the loaded queue row.
Quorum coverage checks the `dual-approval` catalog entry/order and
`maker-checker: required · approvals required: 2` policy display, disabled/
reflected scenario quorum with no `approvalPolicy` override and pack key,
custom **Required approvals** selector 1–5 (hidden when maker-checker is off,
1–5 validation, default 1, preserved/pack-separated state, failure/retry form
preservation), custom body/key matrix (N=1 existing `{makerChecker: true}` +
`:maker-checker:required`, N>1 `{makerChecker: true, requiredApprovals: N}` +
`:approvals:N`, N=3 re-key, back-to-1 restore, maker off plain), task detail/
list `maker-checker ×N` badges with N=1/legacy fallbacks, quorum progress and
decision-list rendering, creator blocking with the exact existing note under
quorum, actor-already-decided gating/disabled veto buttons/programmatic block,
partial A3 `PENDING` success notice + task/approval/list refresh + no error +
unchanged task phase/rev + pinned deep-link refresh + updated
`expectedApprovalRev`/new key for the second actor, final `DECIDED` clearing
the notice and applying the existing transition, veto choices enabled and
immediate finalization, `APPROVAL_ALREADY_DECIDED` mapping/refresh/gating
(including a server-race 409), overview `Partially approved`/`Decision records`
metrics and queue quorum badges/details/datasets with read-only Review loading
partial decisions/buttons, and no auto-decisions/POSTs.
Issue-origin coverage checks safe task-detail/list/approval/overview issue
badges and links (valid `octo/demo#7` origin: exact
`https://github.com/octo/demo/issues/7` href, `target="_blank"`,
`rel="noopener noreferrer"`, aria/
title tooltip, `GitHub issue <repo>#<n> · <title>` / `GitHub #<n>` / `Source:
GitHub issue <repo>#<n>` / `Issues linked` labels, datasets), legacy/null tasks
and approvals unchanged (no badge/source), malicious URL cases (`javascript:`,
other host, `http:`, query/fragment, mismatched number, bad repo segments,
string/zero numbers, non-github provider) rendering plain spans with no
href/target/rel or raw URL, HTML-looking/control/overlong titles escaped and
bounded (300-char tooltip/title, no injected elements), issue queue rows
(safe link + malicious plain fallback), creator `github:...` as bounded text
only, and no non-GET/write actions from issue rendering.
Deep-link/copy coverage checks `?task&approval&project` prefill/auto-load with
the linked approval pinned against other pending approvals (and preserved across
auto-refresh), task-only pending discovery, approval-only task-id fill + list-row
maker-checker gating, trusted approver deep link with trusted queue, no
auto-decisions/creates and GET-only startup, invalid/encoded/XSS/path-traversal/
overlong/duplicate/empty parameters ignored with safe notice and no reflection,
unknown-ID 404 handling, valid task + invalid project fallback, copy approval/
task URLs exact (origin+pathname, URLSearchParams encoding, path prefix,
no token/secret leakage), missing-ID errors, clipboard success, rejection/
unavailable manual fallback fields/status, legacy `execCommand` copy, and
read-only copy behavior.
Management-overview coverage checks startup load (GET project overview with
`X-Actor`, no node spoof headers), full metric rendering (tasks/phases/scenario
usage, approvals/ages/decisions/choices/wait overall+byKind, nodes, controls,
notifications, evidence/audit, generatedAt), actionable queue rows
(oldest-first data, badges, IDs, remaining/age, summary/truncated/limit),
Review/Open loading task+approval through the pinned read-only flow with no
A3/POST, approver vs creator hints and maker-checker gating after opening a
queue row (approver enabled, creator blocked exact note, no request),
empty-project zeros/empty notes, 403/404/401/400/network/malformed error
guidance + retry + same-project stale retention, bounds/XSS caps (20 queue,
64 nodes, 32 phases/scenarios, long-text truncation, literal HTML with no
injected elements, unsafe queue task ids refused), auto-refresh silent
updates/no log spam/hidden-tab skip/manual Refresh always, project-change
reload and auto-refresh following the new project, and read-only/GET-only
assertions.
Management-overview proxy coverage checks dev GET through the proxy (queue
actionability for creator/non-creator/unrelated actors, aggregates, empty
authorized project zeros, no goal/boundFacts reason/preview leakage, GET-only
writes 405, extra/encoded rejected, node-marker 403, unauth 401, stateless
read counts), trusted allowlist GET-only/write/extra/encoded/trailing-slash
blocks, trusted claims/global approver/project-scoped approver/foreign-role/
unrelated-member access + queue filtering, foreign-project 403, invalid
project 400, 405/non-GET direct checks, node-marker/unauth checks,
A3-driven decision/wait/maker-checker metric updates, and
`AC_APPROVER_SUBJECTS` allowlist `canApproveMakerChecker`/queue visibility.
Quorum proxy coverage checks the 4-pack catalog order and `requiredApprovals`
values, custom/explicit quorum creation and Q1/list fields, policy validation
(non-int/bool/out-of-range/unknown keys/requiredApprovals>1 without
maker-checker), dual-approval pack create/no-override and matching override,
`APPROVAL_POLICY_CONFLICT`, key reuse on quorum change, dev partial+final
CORRECT through the proxy (partial 200 `PENDING`/no commandId/task rev+phase
unchanged/new approvalRev+decision row/decisions list/actor-null, same-key
replay, stale rev precedence, duplicate actor `APPROVAL_ALREADY_DECIDED`,
new-actor final `DECIDED`/command/task transition/final decider), veto
immediate finalization, overview `partiallyApproved`/`recorded`/queue
quorum fields and exclusion, trusted dual-pack/custom quorum with global and
role approvers (partial/final/duplicate/creator/unauthorized, overview
metrics/queue), and no goal/boundFacts/reason leakage.
Issue-origin proxy coverage checks dev and trusted Q1/Q2/Q8 pass-through of the
`issueOrigin` shape (`provider/repo/issueNumber/issueUrl/title/author`, no
delivery ID/body/labels/secret; legacy null), Q1/Q2/Q8 access unchanged for
approvers/project overview readers, approver queue/partial/final A3 on an issue
task (dual-approval quorum), `tasks.issueLinked` and queue `issueOrigin`,
trusted web 403 blocks for `/api/v1/integrations/github/**` GET/POST/extra
(no webhook route in web), and static checks that `clients/web/server/`/`app.js` contain
no integration route, HMAC/signature verification, secret config or webhook
handler.
OIDC group-to-roles coverage checks `AC_WEB_GROUP_ROLE_PREFIX` defaults/env/CLI
resolution, exact/case-sensitive safe prefixes (1–32 chars, invalid whitespace/
comma/brackets/control/>32 rejected in dev and trusted), env/CLI conflict,
empty-string disable, dev validation-ignored behavior; trusted proxy partition
for mixed groups (`P9,role:P9:approver,role:approver` → projects `P9`, roles
`P9:approver,approver`), dedupe/order, role-only groups → whitespace project
claims (present-but-empty fail closed) + roles, JSON-array groups (compact JSON
project output; role-only JSON whitespace), absent/blank headers, custom prefix
and custom roles header, case-sensitive non-matching groups remaining projects,
prefix-disabled legacy behavior, direct roles-header precedence (non-empty,
present-empty fail-closed, malformed raw forwarding) with group tokens still
filtered/validated, roles-header-disabled (`-`) filtering without forwarding,
`/identity` `projects`/`roles`/`rolesSource`/`groupRolePrefix` fields,
invalid/empty/overlong/too-many group suffixes → 400 `INVALID_ROLES` on
`/identity` and API calls without upstream contact or token echo, existing
`INVALID_PROJECT_CLAIMS`/401 precedence, and trusted end-to-end group-role
approver/quorum flow with no `AC_APPROVER_SUBJECTS` (creator/role-only/
non-approver denials, role-derived overview access, partial/final A3,
`/identity` filtering, prefix-disabled authority loss).
Stage 1A/1B console coverage checks every `console/**/*.js` + `console.css`
(and the `console/css/*.css` modules it imports)
(including `wizard.js` and `core/goal.js`) is explicitly routed (200, correct
type, no-cache, exact bytes) and precached by `ac-web-shell-v3`, unknown
console paths 404, no HTML sinks/eval/direct network/non-relative imports/Node
or browser storage outside `prefs.js`,
versioned `ac.ui.v1` prefs keys, and the HTML/legacy-shell contract
(`#consoleRoot`, `#legacyShell`, module script, all legacy section IDs/text,
only two non-inline scripts). `console_behavior.mjs` (Node, no DOM) verifies
zh/en dictionary completeness and locale resolution, theme preference/system
resolution and document application, safe text/time/deep-link helpers, GitHub
issue URL allowlisting, title fallback priority, task grouping, Needs-you
actionability filtering (expired/non-executable/unsafe/duplicate rows),
versioned actor+project-scoped prefs (forbidden keys/nested server data,
draft cap, corrupt JSON, quota/hostile storage, clear/scope isolation) and the
bounded detail cache (concurrency ≤ 2/4, `taskId+rev` keys, failure caching,
visibility skip, known-detail/issue-title skip, eviction, rev refetch).
`workbench_behavior.mjs` (Node, no DOM; 14 checks) covers Stage 3A pure logic:
approval business labels, quorum/expiry/effective-state gating,
maker-checker self/actor-already-decided/executable/server-choice gating,
legacy-parity decision and hold bodies/idempotency keys, localized error
mapping (403/409/412/404/400/401/network), advisory preview bounds/warnings/
malformed handling, Q2 activity and Q6 context-summary normalization with
raw-field omission, handoff bounds/malformed/run-mismatch/missing-field "—"/
booleans, hold RUNNING-only eligibility, derived insight priority/no-SOP
fallback, and `wb*` zh/en parity incl. localized Q6/handoff/maker-checker copy. `stage2_behavior.mjs`
(Node, no DOM; 16 checks) covers Stage 2 pure logic:
Q9/Q10 normalizers and allowlists, truthful stage/gate/assertion mappings
(UNVERIFIED/NOT_OBSERVABLE/NOT_STARTED/UNKNOWN never PASS), legacy/unsupported
degrade and blocked/conflict states, evidence bounds/truncation/unknown-status
handling, raw artifact/manifest/preview omission, TaskSummary preview title
priority + detail-cache N+1 skip, zh/en i18n parity, panel content signatures
(volatile eval fields excluded, visible changes detected), Unknown eligibility
for `acceptanceEligibleKnown:false`, CJK contract-title detection, and
FINAL/A1-expiry/CONFLICT + Q10 additive-flag compatibility. `wizard_behavior.mjs`
(Node, no DOM; now 17 checks) and the Python static
guards cover Stage 1B + Stage 1 review fixes: multiline requirement/CRLF/C0
rules, restored-draft unverified state + `RECOMPILE_REQUIRED`, manual-guidance
merge, closed-`<details>` JSON hiding, node readiness on Step 4
(`nodeSelectionReady`, no offline-node create), execution defaults and
clientTaskId generation/rotation, scenario prefill/lossless template mapping
and policy, create body + idempotency key matrix (plain, maker-checker N=1,
quorum 2–5, scenario pack with no `approvalPolicy` override, clamped quorum,
missing pack), compiler normalization/suggestedGoal/no-suggestedGoal mapping,
unknown-field preservation, questions/warnings/requirements groups, path and
conflict/duplicate/acceptance/unmapped/out-of-scope preflight blockers, strict
clause/ref validation, fallback inference/no permission expansion, draft
serialization/prefs round-trip (no server data, scoped, cleared), lossless
JSON export/import with blocking unknown fields, and summary/policy data.
The Python suite also runs the console syntax checks, a Stage 1B static
contract test (wizard entry, pinned selectors, compile/tasks endpoints, no
`currentTask` dependency, top-level sourceRefs safety, collapsed JSON,
key-matrix constants, README) and static regression guards for workspace
approval state (`approvalState`, no hyphenated dataset key), full-width
console main, responsive 1024 topbar, focused Needs-you (no duplicated task
groups), no 900px workspace gap, five mobile nav items with 44px targets and
a single unique sidebar navigation landmark; real-Chrome smoke/axe/keyboard
evidence is produced by the dev-only `quality/ui` harness (Stage 1C).
`sw_behavior.cjs` exercises the service worker with stubbed caches/fetch to
verify shell-only precaching (including console assets), old-cache cleanup,
offline fallback and that API/identity/non-GET/cross-origin requests are never
intercepted or cached, plus query deep-link navigation serving the cached shell
without caching the query URL.
`client_behavior.cjs` (now **84** checks) adds bridge context coverage (missing
task/approval failures, `APPROVAL_TASK_MISMATCH`, stale approval input/card
clearing on task switch, `clearSelection`, actor/project overview reload) and a
TaskSummary list test (preview/issue titles, summary pending counts, **zero**
task-detail fetches). `test_web.py` (now **95** tests) covers static/PWA asset
serving (including the web proxy listen backlog: pending-connect queueing and
mixed static+API parallel bursts with no connection resets/5xx), Stage 2 proxy
allowlist shapes and trusted GET-only forwarding/blocking (writes,
extra/encoded/traversal segments, unknown/duplicate query, identity header
forwarding and node-header stripping, existing routes untouched), Stage 2
static/selector/read-only guards and Stage 2 review-fix guards (panel
signature skip, volatile in-place updates, focus/selection restore keys,
localized advisory actions, Unknown eligibility, contract-title note, README
deferrals), Stage 3A static guards (native sections/selectors, APIs only,
server choices only, no optimistic state/HTML sinks, legacy controls wrapper +
CSS fallback visibility, i18n, README contract), Stage 3A review-fix guards
(Hold RUNNING-only gating + non-RUNNING unavailable note + secondary button,
approval-detail error/Retry retention + post-refresh notice placement, merged
maker-checker/self copy, zh Q6/handoff labels/booleans, handoff missing fields
"—", empty legacy-controls wrapper, updated header note, S2-D23 focus
wording), `workbench_behavior.mjs` (14 checks), `stage2_behavior.mjs`
(16 checks), review-fix static guards (multiline, stale context,
focus/countdown signatures, restored-draft gate, wizard focus targets, URL
allowlist, UTC labels, draft extension allowlist, legacy surface label),
identity endpoint and config
validation, dev vs trusted proxy header behavior (including spoofed
`X-Actor`/`X-Node-Id`/project header stripping, missing/duplicate identity and
project-claim rejection, normalization, wildcard/JSON handling and the trusted
API allowlist including `POST .../goals` while `GET` stays blocked), dev P3
creation/idempotency/conflicts and post-REPLAN / post-REQUEST_REVISION
revisions, P4 Request stop/Cancel run/Replan flows (idempotent replay,
NO_ACTIVE_RUN/REV_CONFLICT/RUN_CONFLICT/EPOCH_STALE/UNSUPPORTED/INVALID_TASK_STATE,
STOPPING -> CANCELLED, interrupted-turn receipts, REPLAN superseding approvals
then P3, trusted project-claim/owner enforcement and blocked `GET /commands/*`,
STOPPING retry after UNSUPPORTED/REJECTED with fresh taskRev/new command,
replay after CANCELLED, `CONTROL_IN_PROGRESS`/`CONTROL_NOT_RETRYABLE` and retry
rev/run/epoch/replan errors, trusted-mode retry with project claims and spoofed
`X-Actor`), Q6 read-only context-manifest audit (trusted allowlist GET with
query while POST/PUT/extra-segment/E3 run-upload routes stay blocked; dev Q6
listing, pagination, runId filter, validation/404; trusted Q6 pagination,
spoofed-header ignore, wrong-project/other-subject 403 and missing-identity
401; E3→Q6 audit data), end-to-end trusted
identity/approval/project-claim/P3/P4 flows with the coordinator, an
A1 CORRECTION `boundFacts.preview` round-trip through the web proxy (including
HTML-looking diff text preserved verbatim for the client to escape), dev and
trusted P4 `STEER_RUN` flows (PREPARING/RUNNING queue with unchanged
phase/rev/run/lease, trimmed `instruction`/`createdAt` in Q1 + command
projection, APPLIED/REJECTED/UNSUPPORTED record-only receipts, validation and
rev/run/epoch errors, STOP/CANCEL during a pending steer and late steer receipt,
trusted project-claim/owner enforcement + spoofed-header ignore + blocked
`GET /commands`), dev/trusted P6 takeover flows (safe-phase 202 with QUEUED/
rev+1/unchanged goal/old-run CLOSED/lease removed/approval SUPERSEDED/new
START_RUN with takeoverFromRunId, phase-before-rev precedence, validation/rev/
run/epoch/ownership errors, node-marker rejection and spoof-stripping, replay/
KEY_REUSED/QUEUED repeat, new claim -> Q1 latestHandoff with prior SUPERSEDED
approval + source takeoverFromRunId, trusted allowlist POST-only while
GET/extra segments remain blocked), dev/trusted cross-node P6 flows (project
nodes online/offline, currentRunNodeId exclusion, target validation/foreign/
offline -> TARGET_NODE_UNAVAILABLE, strict optional targetNodeId, explicit
same-node target==current acceptance, target-specific keys/KEY_REUSED,
replay in QUEUED, export claim without lease, bundle upload -> READY +
startCommandId/bundle metadata, target claim -> CLAIMED/PREPARING/current node
N4/handoff/run-2 lease, APPLIED -> RUNNING with archive bytes cleared, export
rejection -> FAILED+BLOCKED, Q1 latestTakeover/currentRunNodeId, trusted
cross-node F25/project-claim/spoof stripping), and CLI rejection of ambiguous
configuration, plus dev/trusted GoalCompiler flows (stateless candidate/
question/suggestedGoal responses, strict validation/NUL/oversize/refs/baseGoal,
optional ignored Idempotency-Key, node-marker rejection and spoof stripping,
no task/command/approval/outbox/idempotency side effects, GET/PUT blocked,
trusted missing-identity 401 and allowlist 403, POST-only route, and P3 submit
of the returned suggested draft). `deploy/tests/test_assets.py` keeps the Caddy
allowlists (including `/takeover`, `/goals/compile` and GET-only
`/scenario-packs` list/detail, plus GET-only project overview with safe project
slug / blocked write/extra/encoded/trailing variants)
matched against the web client and the host-node gateway free of the
browser-only routes, plus dev/trusted Scenario Pack flows (GET list/detail
ordering/full-pack shape/templateDigest/bounds; built-in
`goalTemplate.instructionRef == defaultInstruction` alignment; GET-only
405/allowlist;
node-marker spoof stripping and direct 403; missing identity 401; create task
with omitted/matching version, user-edited goal preserved, Q1 `scenarioPack`
snapshot, list `scenarioPackId`/`Version`, P3 origin persistence, unknown 404,
version mismatch 409, version-without-id/blank/overlong 400, digest
`KEY_REUSED`, stateless catalog reads). The
Deep-link shell coverage checks `/?task=...&approval=...`, `/index.html?...` and
encoded/XSS/token query values serve the identical static shell with no
server-side reflection or coordinator state changes, and that the deep-link
copy/fallback hooks are present in the served shell. The
Maker-checker/approver coverage checks roles config defaults/CLI/env/disable
(`-`/empty), reserved/conflict/different-header/dev rejection, permissive
`/identity` `roles`/`rolesHeader` display parsing, raw roles forwarding
(comma/JSON/malformed), present-empty roles failure vs absent allowlist
fallback, dev-mode roles suppression, roles-only 401,
duplicate/control roles `400 INVALID_ROLES`, custom/disabled roles header
forwarding, dev/trusted custom create `approvalPolicy` body/strict validation/
scenario policy/no override/`APPROVAL_POLICY_CONFLICT`/digest `KEY_REUSED`,
Q1/list policy fields, dev self-approval 403 + second-actor decision with
actor/decidedBy, non-maker creator-only 403/200, and trusted
self-approval/unauthorized/foreign-project-role denials, global and
`<project>:approver` decisions, approver queue/list creator & project filter
semantics, approver read/events/Q6 access vs non-maker/other-project denial,
approver P3/P4/hold denial, and `AC_APPROVER_SUBJECTS` fallback with no roles
header. The
JavaScript
cases are skipped when Node.js is not installed.

## Known limits

- Trusted-header mode depends on the reverse proxy stripping client copies of
  the identity, project-claims and roles headers and being the only network path to the
  web server. The web proxy cannot distinguish a proxy-injected header from a
  directly supplied one, and it trusts the edge's OIDC-group-to-project mapping;
  project membership displayed in the UI is informational, while the coordinator
  enforces authorization.
- Maker-checker approval governance is enforced by the coordinator A3 endpoint,
  not by the browser: the web UI only gates the obvious creator self-approval
  case and maps 403/409 errors; for non-creators the buttons stay enabled and
  the coordinator may still reject with `APPROVER_NOT_AUTHORIZED`. The browser
  cannot see `AC_APPROVER_SUBJECTS`, so env-allowlist approvers rely on
  `Load approver queue` (roles-based approvers auto-load the queue), and the
  `/identity` approver indicator reflects roles only. The policy is fixed at
  creation (no policy-editing UI); approvers can read/decide maker-checker tasks
  but cannot P3/P4/hold/takeover them. Direct approval-id loading without a
  loaded task or queue row has no local task context for gating (A3 still
  enforces). Dev mode is not a security boundary: any non-creator actor can
  decide maker-checker tasks locally; the creator remains blocked. The edge
  must inject roles-only values into `X-Authenticated-Roles`
  (`approver`, `<project>:approver`) and must not forward mixed OIDC groups;
  Caddy/compose wiring lives in deploy/ and is owned by the ops stream.
- Project claims are optional and per request: `/identity` displays the claims
  on the current session, and the project input can still be edited to filter or
  query; it cannot add authority. Switching the input to an unlisted project
  just yields the coordinator's 403/filtered result. The UI has no project
  switcher that changes the injected claims header.
- The web proxy omits empty/comma-only project headers (no claims) so device-bound
  mobile users keep the coordinator's device-binding fallback. A coordinator
  receiving a literal empty/empty-JSON claims header directly treats it as
  fail-closed; only the proxy's omission behavior differs.
- Manual P3 goal revision requires a task in `HOLDING` or `WAITING_DECISION`
  and the current `expectedTaskRev` / `parentGoalVersion`; conflicts are
  surfaced and the task is refreshed, but the client does not automatically
  merge or retry a conflict. The revision is a full Goal JSON replacement, not
  a diff; there is no draft/undo history. After P3 the task is `QUEUED` with a
  new `START_RUN` and no `currentRunId` until the node picks it up. The client
  does not validate goal policy semantics or compute a goal digest locally.
- The edge allowlist must also allow `POST /api/v1/tasks/{taskId}/goals` for
  authenticated project users; the web proxy enforces this
  method-aware rule, and `GET` on the same path remains forbidden.
- The coordinator's trusted-header mode defaults device-scope and
  pairing-identity enforcement ON. With a valid `X-Authenticated-Projects` claim
  for the project, browser users do not need a device binding; without the
  claim (or in dev mode) an active device binding is still required. The web
  client has no pairing/device UI yet, so production configuration should inject
  project claims from the identity proxy or provide a device binding per
  `services/coordinator/README.md`.
- The task list endpoint does not expose approval fields. To show pending
  approval counts the client fetches task detail only for rows in
  `WAITING_DECISION` and `AWAITING_ACCEPTANCE` (where CORRECTION/FINAL
  approvals are actionable); other phases render `0 pending`. A task that still
  carries a stale PENDING approval after moving to another phase is not counted
  in the list, although opening the task still shows that approval.
- P4 cancellation is only as capable as the node/harness: non-native harnesses
  report `UNSUPPORTED` and the task remains `STOPPING` until a manual Retry
  stop/cancel succeeds (which may also report `UNSUPPORTED`). Retry is manual
  only, does not extend the node lease, and is unavailable while a control is
  in flight, when the latest control is not degraded, or after `CANCELLED`; P4
  also does not roll back already-written files or guarantee a kernel-level
  kill. See "Task control (P4)" for the full outcome and retry semantics.
- Auto refresh follows the Task id field and the currently loaded approval; it
  does not poll every task in the list.
- Task IDs and approval IDs can still be entered manually; the list and
  automatic discovery are conveniences.
- **GitHub issue origin** is display-only: the web client has no webhook route,
  HMAC/secret handling, issue body/labels/comments, or GitHub write actions
  (intake, duplicate handling, labels/defaults and one-task-per-issue live in
  the coordinator; the public webhook is routed by Caddy directly to the
  coordinator). `issueOrigin` links are emitted only when `provider=="github"`,
  the repo matches the safe `owner/repo` pattern (segments not `.`/`..`),
  `issueNumber` is a positive integer, and `issueUrl` equals the constructed
  `https://github.com/<repo>/issues/<n>`; everything else is plain bounded
  text with no href. Titles are bounded (300 chars, HTML rendered literally);
  author is not displayed; legacy/non-issue tasks show nothing. Overview
  `tasks.issueLinked` and queue `issueOrigin` are supplied by the coordinator;
  the client never fetches GitHub, resolves issue metadata, or follows external
  links itself. Issue tasks remain ordinary approval tasks (quorum/maker-checker
  UX, A3 and overview queue unchanged; `github:<repo>#<n>` is never a human
  creator). Old DBs without the mapping table simply show no issue origin/0
  linked. See "GitHub issue origin display (read-only)" for the full rules and
  limits.
- **Stage 1A/1B console** is a shell/list/workspace + create-wizard slice, not
  the full UI redesign: Stage 1B adds the natural-language wizard
  (`?view=create`, GoalCompiler compile, structured Goal editor, scenario
  templates, node compatibility, preflight, key matrix, collapsed Advanced
  JSON, draft/fallback), while legacy cards embedded in the workspace remain
  English/dense until Stage 3; no path routing (deep links keep
  `?task=&approval=&project=` and workspace/Review syncs those query params via
  `history.replaceState`). **Stage 2** adds read-only Q9 SOP/Plan/Stage/Gate and
  Q10 evidence rendering in the workspace (TaskSummary list N+1 removal); there
  is still no execution engine, stage-transition write API, SOP authoring UI or
  derived SOP in the list. `Needs you` is derived from the
  server actor-scoped overview queue + task-list enrichment — the browser cannot
  see unauthorized approvals and never invents rows; approver-queue mode returns
  the coordinator's approver queue, so approvers viewing an empty project can
  still see their approver-queue tasks (use a non-approver or disable the queue
  for empty-project states). Titles are derived from issue titles, loaded
  details or a bounded cache (concurrency ≤4, 100 entries, `taskId+rev`,
  failures cached, hidden tabs skipped) and fall back to IDs; list/Needs-you
  never render Goal JSON. Only `console/core/prefs.js` may use browser storage
  (versioned `ac.ui.v1.*`, actor+project scoped, allowlisted locale/theme/UI
  toggles/default project/draft; 32KB draft cap; no server data/secrets;
  clearable); legacy cards embedded in the workspace remain English, keep
  their original light palette/typography even in dark console theme, and keep
  legacy control sizes (some <44px — documented Stage-3 debt exemption; new
  console controls are ≥44px). `?legacy=1` intentionally keeps the original
  legacy styling; browser screenshot/axe/keyboard evidence lives in the
  dev-only `quality/ui` harness (not the runtime image).
- **OIDC group-to-roles mapping** is a trusted-proxy convention only: groups
  must be passed in the trusted project-claims header and named exactly with the
  configured case-sensitive prefix (default `role:`), e.g. `role:approver`,
  `role:P9:approver`; groups without the prefix remain project claims. The web
  proxy validates prefix config (1–32 chars `[A-Za-z0-9_.:-]`; empty disables)
  and role suffixes, filters role groups out of projects, forwards whitespace
  project claims for role-only groups (fail closed), and forwards group roles
  only when no direct roles header is present; it never authenticates users,
  invents roles, or verifies OIDC tokens itself (Caddy/oauth2-proxy strips
  client copies and injects verified values). Direct roles header remains
  authoritative and is not merged; malformed direct roles keep permissive
  `/identity` display and raw forwarding (coordinator rejects); malformed group
  suffixes are rejected by the proxy with `400 INVALID_ROLES`. A disabled roles
  header (`-`) leaves group tokens filtered but forwards/display none. `/identity`
  reports `rolesSource`/`groupRolePrefix` for diagnostics; the top bar shows the
  effective roles and approver hint, while the coordinator remains the
  authorization authority. Role-only users have empty project claims and rely on
  their approver role for approver access (non-approver role-only users fail
  closed); `AC_APPROVER_SUBJECTS` fallback applies only when neither direct nor
  group roles are forwarded. No new routes, allowlist changes or roles/approval
  semantics are added; `AC_WEB_GROUP_ROLE_PREFIX` is configured on the web
  container (ops-owned) and must match Keycloak/oauth2-proxy group naming. The
  prefix is validated but ignored in dev mode.
- **Quorum approvals** are a fixed count of distinct authorized non-creator
  approvers per approval (1..5; no ordered chain, role-specific sequence,
  delegation, per-approver expiry, weighted votes or >5). Any non-positive
  choice is an immediate single-approver veto even for N>1; after recording any
  decision an actor cannot change/veto it, and the UI/coordinator require
  distinct actors. Partial progress comes from the approval view and the
  actor-scoped overview queue; browser gating (creator, already-decided,
  disabled veto buttons) is a convenience and the coordinator remains
  authoritative. Custom N=1 keeps the pre-R5 body/key (`{makerChecker: true}`,
  `:maker-checker:required`), while N>1 uses `requiredApprovals`/`:approvals:N`;
  scenario packs are authoritative, sending no override. Legacy approvals
  without quorum/decision fields default to N=1 with synthesized decisions.
  Decisions are capped for display (10 rows + overflow note), no reason is
  shown, and no new routes/storage/cookies are added. See "Quorum approvals
  (requiredApprovals) and decision progress" for the full semantics and limits.
- The **Management overview** is a read-only snapshot at `generatedAt`: no time
  series, historical windows beyond last24h/last7d, cross-project rollups,
  per-user analytics, CSV export or drill-down beyond the actionable queue.
  Aggregate project counts are visible to any project-authorized caller
  (including approvers); the browser sees only its own actionable rows (up to
  20, oldest first; `projectPendingApprovals` is shown separately). The UI
  reads the current project from the existing global Project input (no separate
  picker); `change` or Refresh reloads it. Dev mode's any-non-creator
  maker-checker rule applies to `canApproveMakerChecker`/queue; dev is not a
  security boundary. Startup adds one overview GET; auto refresh piggybacks
  the existing 2s timer while the page is visible (skipped when hidden, silent
  success, `logOnce` failures) and manual Refresh always works. Same-project
  refresh failures retain the last good metrics explicitly marked stale; a
  different-project failure clears content; malformed/unsupported schema
  responses render nothing and show an error. Bounds are presentation caps
  (20 queue rows, 64 nodes, 32 phases/scenario rows, 16 takeover/wait keys,
  bounded text) on top of the coordinator's bounded payload. Caddy limits the
  project slug for nodes/overview (`[A-Za-z0-9][A-Za-z0-9._:-]{0,127}`) while
  the web proxy relies on the coordinator's project-id validation. The card
  has no write actions, notification controls or approval decisions; Open/
  Review only load task+approval through the existing read-only flow and A3
  remains the only decision path. No storage, cookies or URL rewrites are used;
  the snapshot/last-good data live only in page memory.
- Approval deep links are client-side navigation only and use IDs as
  capabilities: anyone who can reach the app with the link still passes through
  `/identity` and coordinator authorization; the URL never carries tokens or
  scope params beyond `task`/`approval`/optional `project`, and generated links
  omit `project` and any current query/hash. Unknown query params are ignored
  (not copied); malformed/duplicate/unsafe values are dropped with a
  parameter-name-only notice. The optional `project` parameter prefills the
  Project input (used for list/nodes) and never grants authority. Generated
  links use literal `origin + pathname`; a root deployment produces the pinned
  `/?task=...&approval=...`, while a deployment under `/index.html` or a prefix
  links to that path. The address bar is not rewritten as the user navigates,
  and node directories are not auto-loaded by deep links. An `approval`-only
  link can gate maker-checker locally only from a loaded task-list row (or after
  opening the task); A3 remains authoritative. A mismatched `task`/`approval`
  pair is not reconciled client-side. Clipboard API requires a secure context;
  legacy `execCommand` or the visible manual readonly fallback is used
  otherwise, and the fallback field must be copied by the user. There is no
  notification inbox/status UI or inbound approval callback in the web client.
- A node runtime must be running separately to execute task commands and
  produce approvals.
- **Stage 1B wizard limits:** the wizard calls the existing stateless
  `POST /api/v1/goals/compile`, P1 node list endpoints and `POST /api/v1/tasks`
  only; it adds no backend/API/contract changes and does not introduce an SOP
  catalog/definition browser (the Stage 2 web console consumes Q9/Q10 for
  existing/created tasks, and GET `/v1/sops*` is allowlisted read-only) or
  derived SOP progress in the wizard. `sopRef` remains a configured string;
  **harness is selected explicitly in Step 3** (never defaulted to codex or
  copied from legacy configuration/defaults); mode/capability/SOP defaults come
  from the current legacy configuration. Scenario templates prefill a draft and keep
  their approval policy authoritative/read-only; goal edits are allowed but
  allow paths outside the template scope and allow+deny conflicts are blocked
  by preflight. Recompiling a scenario draft filters compiler candidates to the
  template's allow scope (preserving template/previous in-scope clauses) and
  reports dropped out-of-scope candidates as a `SCENARIO_SCOPE_FILTER` compiler
  warning; in-scope user edits survive recompile. Unknown extension fields are kept locally/exported but block
  creation until removed rather than being sent or dropped. Compiler failure
  falls back to manual structured editing with the same preflight; it never
  auto-expands permissions. Unresolved compiler questions are shown as cards
  and answered by editing the requirement + recompiling; they are not stored
  or auto-answered and do not by themselves invent blocking rules beyond
  preflight. No auto-create/auto-approve/auto-decision exists; the
  confirmation checkbox is required on every create. Drafts are local-only
  (`prefs.js`, actor+project scoped, no questions/warnings/server responses,
  confirmation never persisted) and are cleared on success/discard. Legacy
  create remains reachable via Advanced/`?legacy=1`; the 1B wizard is not the
  Stage 3 replacement for legacy workspace cards, and legacy cards keep their
  documented light palette/English/Stage-3 touch-target exemption. In a dark
  console workspace the legacy cards are now explicitly labelled with
  `#consoleLegacySurfaceLabel` ("Legacy operation cards — original light
  surface (Stage 3 migration)") so the mixed surface reads as intentional
  migration debt. Restored drafts require a recompile before create; safe Goal
  extension fields survive draft storage/export but still block the strict Goal
  contract until removed; UTC labels are explicit on console surfaces, while
  raw server enum values in legacy cards remain English. Real-Chrome
  wizard golden-path/fallback/error/axe/keyboard checks are exercised through
  the dev-only `quality/ui` harness alongside the Node/Python
  checks here.
- **Stage 2 read-only SOP/evidence limits:** Q9 Profile A is a projection of
  authoritative facts, not an execution engine or authoritative gate evaluator;
  gated/looped steps that cannot be observed remain `UNVERIFIED`/`NOT_OBSERVABLE`
  (S20, S10 B0/W0/write-boundary, S45 exits, S80 audit-record, S60 loop edges),
  and the UI displays those states as returned (dashed warning/idle, never
  PASS). Q9 `BLOCKED`/`CONFLICT` and `degraded` legacy/unsupported states are
  explicit; unknown/malformed payloads render error/retry rather than a
  fabricated stage. Q10 displays only the newest bundle from the returned
  current-run/current-goal response (default `runId`, `limit` 10), not older
  runs; `truncated` and defensive caps (≤20 bundles, ≤500 assertions, ≤500-char
  text) are surfaced, and raw artifact bytes/manifests/previews are never
  requested/rendered. `allowedActions` are advisory text only — they are not
  buttons, authorization or stage transitions; A3/P3/P4/P5/P6 remain the only
  write authorities. Q9/Q10 are fetched on workspace open and once per 5s
  refresh (never during the 500ms poll; task switch resets with seq guard); a
  failed refresh retains the last projection/bundle marked stale with retry.
  Legacy/unsupported tasks show explicit degraded/empty copy; an
  `UNSUPPORTED_SOP_REF` task may still have Q10 evidence if the server returns
  it. Q9/Q10 are not fetched for list rows (list stays phase-derived), and the
  wizard has no SOP catalog/definition browser. Stage 2 stage/current titles are
  contract data from the pinned SOP definition (no localized title field yet;
  built-in titles are Chinese, shown verbatim with the en-only
  `#consoleSopTitleNote` note — localized titles remain a contract follow-up
  and remain untranslated). Q10 additive truncation
  flags from coordinator (`contentTruncated`, per-bundle
  `projectionTruncated`/`assertionsTruncated`/`unresolvedEffectsTruncated`/
  `missingAssertionsTruncated`, assertion `truncatedFields`) are ignored safely;
  the existing `truncated` flag and display bounds remain the surfaced
  truncation signal. Review from a TaskSummary pending row opens `?task=` only
  and relies on legacy auto-discovery of the first pending approval (no
  `pendingApprovalIds` in TaskSummary); pinned rows/deep links keep
  `&approval=`. `?view=tasks` is the TaskSummary list surface; `?view=needs` is
  the Needs-you approvals queue. The Web proxy enforces the allowlist in
  trusted mode (development mode keeps
  unrestricted local passthrough), and Caddy must mirror the same GET-only
  `/api/v1/sops*`, `/tasks/{id}/sop`, `/tasks/{id}/evidence-bundles` shapes.
- **Stage 3A/3B workbench limits:** the native workbench covers the migrated
  legacy read/approval/log/Q6/handoff cards (3A) and P3 goal revision, P4
  controls, steer and P6 takeover (3B); the legacy control cards are retired
  from the native default and reachable via `#consoleLegacyCardsToggle` or
  `?legacy=1` (the full legacy fallback). See the Stage 3B limits bullet and
  section above for P3/P4/steer/P6 semantics, draft/reload behavior, preflight
  advisory scope, retry/cross-node constraints and operator controls.
  Hold is offered only on RUNNING tasks (coordinator legal transition
  RUNNING → HOLDING); non-RUNNING phases show `#consoleHoldUnavailable` with
  no action, while a just-accepted `#consoleHoldNotice` or last
  `#consoleHoldError` stays visible across a phase change. Decisions remain
  server-authoritative: buttons are gated by PENDING/executable/self/
  already-decided and server choices only; there is no optimistic DECIDED/
  DONE/CANCELLED state; hold/decisions use only the existing endpoints with
  legacy body/idempotency parity; errors map 403/409/412/404/400/401/network
  and refresh when appropriate. Approval detail isolation covers transient
  5xx/network failures after task load; failed row-select and Retry failures
  keep the target row selected + error/Retry visible, and decision
  notices/errors survive a missing detail after post-mutation refresh; missing
  (404) / mismatched / task-load failures still use the Stage 2 workspace
  error screen. Q2 Activity is the
  bounded first page (limit 100, newest first) of outbox envelopes only — no
  payload/tool-call details, pagination or filters; Q6 Context audit is the
  bounded first page of summaries (full render preview/context control not
  implemented; legacy Load more remains via fallback/`?legacy=1`). Handoff is
  advisory prior-run context only; malformed/no handoff states are explicit;
  previews are advisory and bounded (never artifact bytes/manifests). Native
  derived "where/waiting/next" is advisory from server facts only (no AI/ETA/
  percentages); `updatedAt` falls back to the task-list row or "Unknown".
  Events/Q6 refresh on open, manual refresh and task-rev change (not every 5s
  poll); mutations reload both events/Q6 once. Legacy cards revealed by the
  fallback are the original light/English/dense cards (legacy debt) and
  their hidden DOM remains the bridge sync target.
- **Stage 3B limits:** Goal revision uses only existing `POST /v1/tasks/{id}/goals`
  and `POST /v1/goals/compile`; the structured editor covers instructionRef,
  allow/deny clause object/action/subject/phase/verification/conditions,
  acceptance/source refs and preserves unknown fields (advanced JSON drawer;
  no arbitrary schema authoring beyond Goal/Clause contract fields). P3 preflight/
  diff are advisory; the server revalidates and recomputes the digest. Goal
  drafts live in memory per open console session (kept across 5s refresh and
  in-app task switches; cleared on full reload because no server data is stored;
  stale baseline requires reset). Controls cover stop/cancel/replan and
  STOPPING degraded retry only (no retry for REQUEST_REPLAN, no command history
  beyond latestControlCommand, no optimistic CANCELLED). Steer is soft guidance
  only (no permission expansion; APPLIED receipt ≠ approval/execution proof;
  PREPARING is covered by pure/route-mock checks only). Takeover is creator-only,
  same/cross-node via `GET /v1/projects/{id}/nodes`; cross-node requires another
  online node in the project (fixture N10/N11; deployment must provide one);
  progress is derived from `latestTakeover` only and completion is never
  assumed before CLAIMED; same-node takeover leaves `latestTakeover` null and
  reports the queued run/new START_RUN from the task projection. Legacy control
  cards/fallback remain original English/light/dense; `?legacy=1` stays the
  full fallback.
- PWA install is a web app installation, not native iOS/Android apps. The
  service worker intentionally caches only the shell, so offline task data and
  offline approval decisions are not supported.
- The page does not expose A4 consume, E1/E2, pairing or device revocation
  controls yet. (P4 task controls are exposed in the Task control card; A3
  approval-bound commands remain driven by approvals.)
- Q6 context audit is read-only and summary-only: the browser never renders raw
  manifest evidence/refs, and it fetches bounded batches (5 pages × 100) with
  manual Load more rather than polling Q6 on every auto-refresh. In trusted
  deployments the Caddy edge allowlist must allow `GET
  /api/v1/tasks/{taskId}/context-manifests`; the web proxy alone is not enough
  if the edge blocks the route (the UI shows a 403 allowlist hint in that case).
- Workspace previews are advisory and node-generated: the browser displays the
  `boundFacts.preview` it is given, applies extra display caps (24 files, 60
  lines/12k chars per file, 48k total diff chars), and escapes all text, but it
  does not re-redact diff content or independently verify `previewDigest`,
  `workspaceRev`, F21 or A4 conditions. Credential redaction/truncation and
  baseline validation are the node/coordinator's responsibility; A4 remains
  authoritative and a preview never grants permission or advances approval
  state.
- Active-turn steer is best-effort soft guidance: it never expands permissions
  or overrides hard guard/P0/deny rules, approval/A4 checks, or the goal;
  support depends on the node/harness (non-native adapters return
  `UNSUPPORTED`), F10 stale steers are rejected, only one steer per run may be
  in flight, and a later stop/cancel/replan supersedes the steer in Q1
  `latestControlCommand` (older steer rows remain only via the command API/D2).
  There is no automatic steer retry, rollback, tool-interruption guarantee or
  steer history UI; the displayed instruction is capped at 1000 characters.
- Run takeover is creator-only (F25), same project, and requires an idle/safe
  phase; active turns must be stopped/cancelled first. Same-node uses the
  node's fork/handoff; cross-node requires another online target node in the
  same project and the node-side tar.gz bundle relay (server default 8 MB
  cap), with `TARGET_NODE_UNAVAILABLE` for offline/foreign/unknown targets.
  Cross-node failures are fail-closed (`latestTakeover` `FAILED` + task
  `BLOCKED`); there is no takeover cancel/retry/resume UI and no automatic
  retry. The UI additionally disables takeover while any control/steer is in
  flight, which is stricter than the coordinator (it expires in-flight
  commands on takeover). The target picker's `online` flag is fetched from P1
  and the server remains authoritative; node refresh happens with task
  refresh, Refresh nodes and after target errors. Only the latest
  `latestTakeover` is displayed (older requests remain in API/audit); the
  browser never sees bundle bytes and there is no separate takeover
  status/history endpoint. Takeover does not roll back files, and a stale
  browser refresh sees only the task `QUEUED` state plus Q1 `latestTakeover`/
  (after target claim) the handoff card.
- Run handoff is a prior-run advisory summary only: it never grants permission,
  expands allow policy or overrides P0/hard guard/approval/A4. The card shows
  only the current run's `latestHandoff` (older handoffs require the run
  handoff API), applies web display caps (16 approvals, 32 manifest digests, 16
  missing assertion ids, 32 unresolved effects, bounded refs) on top of the
  coordinator's 32 KB summary, and ignores unknown/raw fields; malformed data
  degrades to a notice rather than blocking task controls. The web/edge
  allowlist must expose the P6 `POST /api/v1/tasks/{taskId}/takeover` route
  (already mirrored in `deploy/caddy/Caddyfile` and `deploy/tests/test_assets.py`)
  and keep its `GET`/extra-segment paths blocked.
- The GoalCompiler is a deterministic conservative candidate generator, not an
  LLM: ambiguous/unknown wording abstains (unresolved questions/warnings),
  conflicts and unmapped objects do not yield permissions, and `suggestedGoal`
  may be absent. Candidates and suggested drafts are advisory and are never
  auto-applied or auto-submitted; the apply-selected mapping uses fixed
  conservative defaults (write/IMPLEMENT/isolated-workspace conditions, first
  base acceptance ref as verification, null-objectRef clauses skipped) rather
  than inferring richer policy, and the browser does not recompute goal policy
  semantics or digests — P3 remains authoritative. Compile is stateless: no
  task/approval/DB side effects and no prompt persistence; the web panel keeps
  results only in memory (no localStorage/cookies). The web proxy and Caddy
  edge must expose only `POST /api/v1/goals/compile`; a missing edge or legacy
  coordinator route surfaces as `403`/`404` with an explanatory hint.
- Scenario packs are static advisory templates and task-origin metadata only:
  selecting a pack prefills the Goal JSON editor on explicit selection with
  `instructionRef` set to `defaultInstruction` (requirement text) and other
  `goalTemplate` fields preserved, and sets
  `scenarioPackId`/`scenarioPackVersion` on create, but the server does not
  force the goal to equal the template and guard/P0/approval/A4 permissions are
  unchanged. The editor override does not change the pack's `templateDigest`
  or the advisory origin snapshot (both stay bound to the pack's canonical
  `goalTemplate`); P3/task remain authoritative. Returning to `Custom / none`
  restores the snapshotted custom Goal
  draft; changing directly between two packs overwrites the editor with the
  newly selected template after the custom snapshot is kept. Task-list items
  expose only `scenarioPackId`/`scenarioPackVersion` (no name/risk), so list
  badges use the loaded catalog or an `<id>@<version>` fallback and update only
  after catalog load/refresh. Catalog reads are stateless and user-only; the
  browser has no pack creation/editing or per-user filtering and keeps the
  catalog only in page memory. The web/Caddy allowlist must expose only GET
  `scenario-packs` list/detail; writes, extra segments and node-only routes
  stay blocked.
