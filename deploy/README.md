# Sinan deployment guide

Use the single-host Docker Compose stack for the coordinator, web client,
node runner, OIDC proxy and TLS gateway. Start with the [prerequisites](#2-prerequisites)
and [setup instructions](#3-quick-start-production). Review [security boundaries](#6-security-boundaries)
before allowing access to a real repository.

Wire headers (`X-AgentConsistency-*`), image names, volume paths and `AC_*`
variables retain their compatibility identifiers. The browser client is an
installable PWA. See [client scope and known limits](#10-client-scope-and-known-limits).

## 1. What runs

```text
                browser (desktop / mobile web, PWA)     GitHub Issue webhook (HMAC, no OIDC)
                              |                                       |
                      TLS 1.2/1.3 (Caddy, :80 redirects to :443) -----+
                              v
  +---------------------------- edge network -----------------------------+
  |  caddy :443/:80         oauth2-proxy :4180 (OIDC, cookie session)   |
  |    - strips client identity headers BEFORE auth                      |
  |    - forward_auth -> oauth2-proxy /oauth2/auth                       |
  |    - exact POST /integrations/github/issues -> coordinator directly  |
  |      (no OIDC; rewrite to /v1/integrations/github/issues; HMAC)      |
  |    - /api allowlist (node/run/command-read/pairing/device -> 403;    |
  |      P3/P4/takeover/goals-compile POST + read-only Q6/Q9/Q10 GET)   |
  |    - injects X-Authenticated-Subject / X-Authenticated-Projects      |
  +------------------------------|----------------------------------------+
                                 | backend network (internal: no egress)
                                 v
  +---------------------------- backend network -------------------------+
  |  web :8081  (static PWA shell + /api proxy, trusted-header mode)    |
  |     |  forwards trusted identity/project headers only               |
  |     v                                                               |
  |  coordinator :8080 (trusted-header mode, SQLite on coordinator_data)|
  |     ^                                                               |
  |     |  internal node API (not routed through Caddy, no ports)      |
  |  node-runner (Codex/Claude CLI harness; node_data + node_workspaces)|
  |  notifier (optional --profile notify; no ports; reads outbox, writes |
  |            notification tables, POSTs approvals to one webhook)      |
  +------------------------------|----------------------------------------+
                                 | node-egress network (outbound only)
                                 v
                       Codex / Claude model APIs
                (notifier egress uses its own notify-egress network)
```

Caddy also exposes the exact public `POST /integrations/github/issues` route.
It skips OIDC/`forward_auth`, strips client identity/node/auth
headers, caps the request body, rewrites to the coordinator's
`/v1/integrations/github/issues`, and proxies directly over `backend`. The
coordinator verifies the HMAC-SHA256 signature. See
[GitHub Issue webhook intake](#github-issue-webhook-intake).

| Service | Published ports | Network(s) | State |
| --- | --- | --- | --- |
| `caddy` | `80`, `443` (configurable binds/ports) | `edge`, `backend` | none (config + certs are bind-mounted read-only) |
| `oauth2-proxy` | none | `edge` | none (cookie session; OIDC client secret + cookie secret are Docker secrets) |
| `web` | none | `backend` | none (read-only root filesystem) |
| `coordinator` | none | `backend` | `coordinator_data` volume (`/var/lib/agentconsistency/coordinator`); `node_tokens` Docker secret (JSON per-node token map) loaded as `AC_NODE_TOKENS_FILE` |
| `node-runner` | none | `backend`, `node-egress` | `node_data` volume (`/var/lib/agentconsistency/node`), `node_workspaces` volume (`/var/lib/agentconsistency/workspaces`); `node_token` Docker secret (this node's own token, default `AC_NODE_ID=N3`) loaded as `AC_NODE_TOKEN` |
| `notifier` (optional, `--profile notify`) | none | `backend`, `notify-egress` | shared `coordinator_data` volume (reads outbox; writes only notification delivery/cursor tables, migration 016); no node secrets; webhook URL/HMAC secret in env (see [Approval notifications](#approval-notifications-optional-notify-profile)) |

- **No node endpoint is publicly reachable.** The coordinator and node runner
  publish no ports; Caddy only proxies `/oauth2/*`, the browser API allowlist
  and static/`/identity` to the web client, plus the exact signed GitHub
  webhook route directly to the coordinator's `/v1/integrations/github/issues`
  (no OIDC; HMAC-verified). No other coordinator path is reachable through
  Caddy. Node, command-read, run, pairing
  and device routes return `403` at the edge and are also blocked by the web
  proxy's allowlist. The browser workflow routes exposed at the edge are
  `POST /api/v1/tasks/{taskId}/goals` (P3 goal revision) and
  `POST /api/v1/tasks/{taskId}/commands` (P4 task controls), plus the read-only
  `GET /api/v1/tasks/{taskId}/context-manifests` (Q6 audit list),
  `POST /api/v1/tasks/{taskId}/takeover` (P6 explicit same-node takeover) and
  `POST /api/v1/goals/compile` (stateless GoalCompiler helper).
  The Web-only `POST /api/v1/requirement-checks` previews bounded input
  examples under the same OIDC policy. It runs no project code. GET/malformed
  variants and the node-only takeover workspace-bundle routes are blocked at
  the edge. The
  coordinator still enforces project/device authorization, task ownership,
  phase and optimistic concurrency.
- `backend` has `internal: true`, so the web client and coordinator have no
  outbound internet access. `node-egress` exists only for the node runner to
  reach model APIs; `notify-egress` exists only for the optional notifier to
  reach the configured webhook. Only `edge` (Caddy/oauth2-proxy),
  `node-egress` and `notify-egress` have outbound access.
- **Approval notifications are optional and off by default.** The default
  stack remains the five services above; `notifier` is excluded unless the
  `notify` Compose profile is activated (`--profile notify`). It uses the
  coordinator image, reads the coordinator outbox, writes only
  `notification_deliveries`/`notification_state` in `coordinator_data`
  (migration 016), and POSTs approval events to one configured webhook. It has
  no published ports and never joins `edge`. Notifier downtime never blocks
  approvals or task state; pending outbox events are delivered after restart.
  See [Approval notifications (optional `notify` profile)](#approval-notifications-optional-notify-profile).
- **GitHub Issue webhook intake is optional and off by default.**
  An operator can enable a signed `POST /integrations/github/issues` route so
  opened/labeled GitHub issues with an `ac:<maker-checker-pack>` label become
  controlled, human-approvable tasks (pack policy, bounded untrusted issue
  context, synthetic creator `github:<repo>#<n>`). It is external ticket
  intake only: no comments/replies, no close/reopen/label write-back, no
  auto-merge and no re-run/update of existing tasks. Empty
  `AC_GITHUB_WEBHOOK_SECRET` keeps it disabled (`404 INTEGRATION_DISABLED`).
  See [GitHub Issue webhook intake](#github-issue-webhook-intake).
- **Node protocol authentication (per-node, default):** the coordinator loads
  `node_tokens` — a JSON map `nodeId -> token | [token, ...]` — mounted only
  into the coordinator; the node runner loads its own `node_token` secret
  into `AC_NODE_TOKEN` and sends it as `X-Node-Token`. The coordinator
  derives the node identity from the token and requires it to match the
  target node (heartbeat/pull/claim/receipt/run/task access); foreign,
  missing, mismatched-header and shared-only tokens are rejected
  (`401 NODE_UNAUTHENTICATED` / `403 NODE_FORBIDDEN`). `AC_NODE_TOKEN` is not
  loaded into the coordinator in per-node mode and there is no shared-token
  fallback. Caddy strips any client-supplied `X-Node-Token` and never injects
  it, so node protocol routes remain unreachable from the edge and the token
  can never be used as user identity. See
  [Node protocol authentication](#node-protocol-authentication-x-node-token).
- **Optional host-node Codex profile (supported):** when Codex must run on the
  host with its native OS sandbox (Docker/Colima cannot run its bubblewrap
  sandbox in the unprivileged node-runner container), load
  `compose.host-node.yaml` to add a hardened **loopback-only gateway**
  (`127.0.0.1:18087`) that exposes ONLY node-protocol paths to the backend
  coordinator; the coordinator stays unpublished and no user API/OIDC/trusted
  identity is reachable through it. See
  [Host-node Codex profile](#host-node-codex-profile-supported-gateway).
- Images are pinned: `caddy:2.11.9-alpine` (includes the CVE-2026-30851 fix
  for `forward_auth` header stripping), `oauth2-proxy:v7.15.6-alpine`, and
  locally built coordinator/web/node-runner images.

## 2. Prerequisites

- Docker Engine with Docker Compose **v2.24+** (`env_file.required: false`,
  `up --wait`, `config --format json`). The stack has been structured for
  single-host pilots, not Kubernetes or multi-host HA.
- Host tools used by the runbook/scripts: `python3` (3.10+; stdlib only),
  `bash`, `openssl` (certificate checks in `preflight.py`).
- A public DNS name and TLS certificate/key covering that name (corporate CA,
  public CA or internal PKI). See [certs/README.md](certs/README.md).
- An external OIDC provider (Keycloak, Entra ID, Okta, Auth0, ...) where you
  can register a confidential client and map project membership to a claim.
  See [OIDC configuration](#4-oidc-configuration).
- For the opt-in real external-IdP smoke (`run_oidc_smoke.sh --idp keycloak`)
  only: a pullable or internally mirrored `quay.io/keycloak/keycloak:26.0`
  image (overridable via `AC_KEYCLOAK_IMAGE`; Docker Hub is not required). The
  default `--idp stub` smoke needs no extra image and remains the fast fallback.
- Outbound HTTPS from `caddy`/`oauth2-proxy` to the IdP (discovery, token,
  JWKS) and from `node-runner` to the Codex/Claude APIs.
- Image build network access: `coordinator` and `web` need only their base
  `python:3.12-slim`; `node-runner` additionally downloads the two pinned npm
  CLI packages (`@openai/codex`, `@anthropic-ai/claude-code`). No apt/Debian
  mirror access is required. The coordinator image bundles `services`, the
  pure-domain `node` package, the entrypoint and the immutable
  `contracts/sop` definitions (`/app/contracts/sop/v1`) so startup
  seeding is offline and fails closed if they are missing; web/node images do
  not need SOP contracts. Base images are overridable for corporate
  mirrors (`AC_PYTHON_BASE_IMAGE`, `AC_NODE_BASE_IMAGE`); both must target the
  same CPU architecture.
- Codex and/or Claude credentials for the node. Configure either:
  - `deploy/secrets/node.env` (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`), or
  - a CLI login persisted in the `node_data` volume (see
    [secrets/README.md](secrets/README.md)).
  Never commit credentials or put them in `.env`.
- For the opt-in real-model smokes only (never required for the normal stack):
  - Codex container / host-node runs: a host Codex CLI login
    (`~/.codex/auth.json` from `codex login`). Container runs copy it to a
    private temporary Docker secret and remove it after; the host-node run
    uses it in place.
  - Claude container runs: host Claude CLI auth (`~/.claude/settings.json`
    `env` or a dotenv/JSON passed with `--claude-auth-file`), copied to a
    private temporary Docker secret and removed after.
  - Host-node run additionally needs host `python3` (3.10+) and `python3 -m
    node.runner` importable from the repository plus the supported
    `compose.host-node.yaml` gateway profile (`preflight.py --host-node`); see
    [Host-node Codex profile](#host-node-codex-profile-supported-gateway).
- Node protocol tokens (per-node, default): `deploy/secrets/node-tokens` is a
  JSON map of node ids to tokens or rotation lists; `deploy/secrets/node-token`
  is the node-runner's own token for `AC_NODE_ID` and must match a token mapped
  to that id. Both are required by `preflight.py`; see
  [secrets/README.md](secrets/README.md). Legacy shared-token mode is still
  available via `compose.shared-node-token.yaml` for migration/rollback.
- Rough pilot sizing: 2 vCPU / 4 GiB RAM and 20+ GiB disk for images, node
  workspaces and backups; larger repositories/backups need more disk.

## 3. Quick start (production)

Run these commands from the repository root. Configure the project before
starting the stack. The containerized runner needs these four values in
`deploy/.env`. Replace the illustrative paths with your own.

| Setting | Example | Meaning |
| --- | --- | --- |
| `AC_NODE_HARNESS` | `codex` | Choose `codex` or `claude` explicitly |
| `AC_NODE_SOURCE_HOST_PATH` | `/srv/projects/shop` | Existing checkout on the Docker host |
| `AC_NODE_ASSERTIONS_HOST_PATH` | `/srv/checks/shop` | Existing directory on the host containing the project's acceptance rules |
| `AC_NODE_ASSERTION_PACKS` | `/srv/source/assertions/checks.json` | Container path for `/srv/checks/shop/checks.json` in this example |

**Upgrading an existing pilot?** Check all four settings before running
Compose, including when using the host-node override. Older templates pointed
at the sample checkout and `ac01.json`. Explicit values in an existing site
file still take effect. Replace those paths when moving to a real project.
Compose rejects missing or empty settings. For a local trial, see the
[demo guide](../examples/demo/README.md).

```bash
# 1. Configuration (non-secret)
cp deploy/.env.example deploy/.env
chmod 600 deploy/.env
# edit AC_PUBLIC_HOST, AC_PUBLIC_URL, AC_OIDC_ISSUER_URL, AC_OIDC_CLIENT_ID,
# AC_OIDC_EMAIL_DOMAINS, AC_OIDC_GROUPS_CLAIM and the four node settings above.

# 2. TLS certificate/key -> deploy/certs/ (fullchain.pem + privkey.pem)
#    See deploy/certs/README.md.

# 3. Secrets -> deploy/secrets/ (see deploy/secrets/README.md)
mkdir -p deploy/secrets && chmod 700 deploy/secrets
printf '%s' "$OIDC_CLIENT_SECRET" > deploy/secrets/oauth2-client-secret
openssl rand 32 > deploy/secrets/oauth2-cookie-secret
# Per-node tokens: N3 (node-runner) + N10 (example second node); generate
# each with `openssl rand -hex 32`.
N3_TOKEN="$(openssl rand -hex 32)"
N10_TOKEN="$(openssl rand -hex 32)"
printf '%s\n' "$N3_TOKEN" > deploy/secrets/node-token
python3 - "$N3_TOKEN" "$N10_TOKEN" <<'PY'
import json, pathlib, sys
pathlib.Path("deploy/secrets/node-tokens").write_text(
    json.dumps({"N3": sys.argv[1], "N10": sys.argv[2]}) + "\n", encoding="utf-8"
)
PY
chmod 600 deploy/secrets/oauth2-client-secret deploy/secrets/oauth2-cookie-secret \
  deploy/secrets/node-token deploy/secrets/node-tokens
# Node credentials: deploy/secrets/node.env, or CLI login in node_data (below).

# 4. Validate configuration, certs, secrets, node mounts and compose render
python3 deploy/scripts/preflight.py

# 5. Build the application images
docker compose -f deploy/compose.yaml --env-file deploy/.env build

# 6. Start and wait for healthchecks
docker compose -f deploy/compose.yaml --env-file deploy/.env up -d --wait

# 7. Watch it
docker compose -f deploy/compose.yaml --env-file deploy/.env ps
docker compose -f deploy/compose.yaml --env-file deploy/.env logs -f --tail=100 caddy oauth2-proxy
```

First login: open `AC_PUBLIC_URL` in a browser. Unauthenticated requests are
redirected to `/oauth2/sign_in`; after OIDC login the UI shows
`Signed in as <actor>`. `/identity` reports the actor and claimed projects, so
you can confirm the subject and claim mapping before creating a task.

Approval webhook notifications are **not** started by the default commands
above. To enable them, set `AC_NOTIFY_WEBHOOK_URL` (a secret) in `deploy/.env`
and run `docker compose --profile notify up -d --build --wait`; see
[Approval notifications (optional `notify` profile)](#approval-notifications-optional-notify-profile).

The web client only receives `/api` routes for the browser workflow
(`health`, `projects/{id}/nodes`, `tasks*`, `approvals*`, including the P3
`POST /api/v1/tasks/{taskId}/goals` goal revision and the P4
`POST /api/v1/tasks/{taskId}/commands` task controls, the P6
`POST /api/v1/tasks/{taskId}/takeover` run takeover, the stateless
`POST /api/v1/goals/compile` GoalCompiler helper, the local
`POST /api/v1/requirement-checks` preview and the read-only Q6
`GET /api/v1/tasks/{taskId}/context-manifests` audit list). Node control,
event ingestion, pairing, device-revocation, command-read and node-only
takeover workspace-bundle routes are intentionally not exposed publicly; see
[Security boundaries](#6-security-boundaries).

### Choosing a project authorization mode

The coordinator runs with `AC_ENFORCE_DEVICE_SCOPE=1` and
`AC_ENFORCE_PAIRING_IDENTITY=1` by default. Pick how pilot users are
authorized:

| Mode | When to use | What to configure |
| --- | --- | --- |
| **A. OIDC project claims (recommended for browser pilots)** | Users are managed in the IdP; no mobile device pairing UI is needed. | IdP groups/projects claim contains canonical project ids and, for approvers, `role:approver` / `role:<project>:approver` groups (see [OIDC group-to-roles mapping](#mapping-idp-groups-to-project-authorization)); coordinator receives filtered `X-Authenticated-Projects` and role-derived `X-Authenticated-Roles`; listed projects are authorized, unlisted projects return 403. Device bindings are optional. |
| **B. Device binding per user** | No suitable IdP claim, or you want explicit per-user device pairing. | Operator runs `deploy/scripts/bootstrap-device.sh --subject <actor> --project <projectId>` once per user/project. The web client has no pairing UI yet. |
| **C. Relaxed browser-only (not recommended)** | Local/pilot try-out where every authenticated user may act in every project. | Set `AC_ENFORCE_DEVICE_SCOPE=0` (and decide on `AC_ENFORCE_PAIRING_IDENTITY`). This removes the phase-1 project/device authorization boundary; `preflight.py` warns. Never ship this as the production posture. |

Claims are authoritative whenever `X-Authenticated-Projects` is present: a
listed project is allowed for the subject's own tasks without a device
binding, an unlisted project is denied with `403` even if a device binding
exists; device fallback applies only when the header is absent. You can mix
modes per user: claim users are authorized by claims, other users via
`bootstrap-device.sh`.

## 4. OIDC configuration

### Provider setup

1. Create a confidential (server-side) client in the IdP.
2. Redirect URI: `https://<AC_PUBLIC_HOST>/oauth2/callback` (exactly matches
   `AC_PUBLIC_URL` + `/oauth2/callback`).
3. Scopes: `openid email profile` (the stack requests these).
4. Ensure the ID token/userinfo contains:
   - a stable subject (`sub`), exposed as `X-Auth-Request-User`. **This value
     is the coordinator actor** (`creator`, approval actor, device owner,
     bootstrap `--subject`), so it must be stable for the user.
   - `email` matching `AC_OIDC_EMAIL_DOMAINS` (enforced by oauth2-proxy).
   - a claim containing the user's **canonical project ids** (for example
     `P9`, `P10`) and, if role groups are used, **role groups** named
     `role:approver` and/or `role:<project>:approver` (for example
     `P9,role:P9:approver`). See below.
5. Set `AC_OIDC_ISSUER_URL`, `AC_OIDC_CLIENT_ID`, `AC_OIDC_EMAIL_DOMAINS` in
   `deploy/.env`; put the client secret in
   `deploy/secrets/oauth2-client-secret` (no trailing newline).

`__Host-sinan_sso` is the default cookie name: it requires HTTPS, `Path=/`,
no `Domain`, and `Secure`. If your pilot is served on a non-HTTPS internal
hostname, fix TLS rather than disabling `cookie-secure`.

### Mapping IdP groups to project authorization

The identity chain is:

```text
IdP claim (OAUTH2_PROXY_OIDC_GROUPS_CLAIM, default "groups")
  -> oauth2-proxy X-Auth-Request-Groups (verified auth response)
  -> Caddy X-Authenticated-Projects (only when non-empty)
  -> web proxy (partitions with AC_WEB_GROUP_ROLE_PREFIX, default role:;
     strips browser copies; role: groups -> effective roles, never projects)
  -> coordinator X-Authenticated-Projects (filtered projects) and
     X-Authenticated-Roles (group-derived roles, or direct trusted header)
```

Requirements and options:

- **Canonical project ids only.** The claim must contain the project ids as
  they exist in the coordinator (`P9`, `P10`, ...). Caddy forwards the claim
  value as `X-Authenticated-Projects`; it does not translate group names.
  Configure the IdP accordingly, for example:
  - simplest: create IdP groups named exactly the project ids (`P9`, `P10`)
    and include the groups claim in tokens/userinfo;
  - cleaner for mixed group sets: create a dedicated claim such as
    `projects` containing only project ids (e.g. a Keycloak group-membership
    mapper scoped to project groups, or Entra app roles/attributes), then set
    `AC_OIDC_GROUPS_CLAIM=projects` in `deploy/.env` so oauth2-proxy exposes
    that claim as `X-Auth-Request-Groups`. Do this if your `groups` claim also
    contains non-project groups.
- Multiple projects are supported as a comma-separated list (`P9,P10`) in any
  order; duplicates and empty entries are ignored by the web proxy and
  coordinator. `*` is not a wildcard (coordinator rejects it with
  `400 INVALID_PROJECT_CLAIMS`).
- No project claim → Caddy omits `X-Authenticated-Projects` entirely → the
  coordinator falls back to device binding (mode B).
- Do not set `OAUTH2_PROXY_ALLOWED_GROUPS` to a non-project group while using
  the same claim for project ids; the allowed group would appear in the
  project header. Prefer `AC_OIDC_EMAIL_DOMAINS` for coarse domain
  restriction, or a dedicated `projects` claim. Optional extra oauth2-proxy
  settings live in `deploy/secrets/oauth2-proxy.env` (see example file).
- **OIDC group-to-roles mapping (default `role:` prefix).** The
  shipped oauth2-proxy/Keycloak stack has no separate roles claim; the web
  proxy partitions the same groups header Caddy forwards as
  `X-Authenticated-Projects`:
  - groups whose name starts with `AC_WEB_GROUP_ROLE_PREFIX` (default `role:`,
    case-sensitive, safe 1–32 chars `[A-Za-z0-9_.:-]`) become **role tokens**
    by stripping the prefix (`role:approver` → `approver`,
    `role:P9:approver` → `P9:approver`). They are **never** forwarded as
    project claims and are validated with the coordinator role syntax; an
    empty/invalid suffix (e.g. `role:`, `role:bad role`, `role:bad*role`)
    returns `400 INVALID_ROLES` from `/identity` and `/api/*`.
  - remaining tokens are normalized/deduped project claims. A role-only user
    (e.g. only `role:P9:approver`) gets `projects: []` and a present-but-empty
    `X-Authenticated-Projects` (whitespace) so the coordinator **fails closed**
    for project/device fallback instead of falling back to device binding.
  - if a direct trusted roles header (`X-Authenticated-Roles` from a custom
    auth proxy) is present—even empty/malformed—it stays authoritative and
    group roles are **not** merged; group tokens are still filtered out of
    projects. Otherwise effective roles = extracted group roles, forwarded
    comma-separated under `AC_WEB_IDENTITY_ROLES_HEADER`. If neither exists,
    no roles header is forwarded (`AC_APPROVER_SUBJECTS` fallback preserved).
  - An empty `AC_WEB_GROUP_ROLE_PREFIX=""` disables extraction. In this mode
    `role:` groups become project claims. Keep extraction enabled when your
    IdP emits role groups. This applies in trusted-header mode only. Dev
    mode ignores it. Caddy needs no change: it already strips client
    roles/groups headers and forwards the verified groups as
    `X-Authenticated-Projects`.
  - examples: Keycloak groups `P9` + `role:P9:approver` → `/identity`
    `projects: ["P9"]`, `roles: ["P9:approver"]`, `rolesSource: "groups"`,
    `groupRolePrefix: "role:"`; `P9` + `role:approver` → roles
    `["approver"]` (global approver requires P9 project access via claims/
    device); `role:P9:approver` only → projects `[]`, roles `["P9:approver"]`
    (project-scoped approver authority still works, project creation is
    fail-closed). `AC_APPROVER_SUBJECTS` remains a supported fallback; it is
    not required for the role-group path. See
    [Maker-checker roles and approver authority](#maker-checker-roles-and-approver-authority)
    and [Keycloak group-to-roles live verification](#real-external-oidc-provider-keycloak-smoke).

Verify with a pilot user: open `/identity`; the JSON shows `actor`,
`projects` (filtered, no `role:` tokens), `projectClaimsHeader`, `roles`
(effective direct-header or group roles), `rolesHeader`, `rolesSource`
(`"groups"`/`"header"`/`"none"`) and `groupRolePrefix` (`"role:"` default;
`null` when disabled/dev). The UI shows a `Projects: P9, P10`
indicator in trusted mode. A user with a valid project claim can create tasks
for listed projects without a device binding; an unlisted project returns
`403` (including an explicit `?projectId=` list filter for an unlisted
project). An unfiltered task list returns only claimed projects and the
caller's own tasks, and another subject's task in a listed project remains
`403`. The same project-claim and single-owner rules apply to task hold, P3
goal revision and P4 task controls: the caller must be authorized for the
task's project and must be the task creator. P3 additionally requires the task
to be in `HOLDING` or `WAITING_DECISION` (for example after P5 hold or a
CORRECTION `REPLAN` / `REQUEST_REVISION` decision), and stale revisions/goal
versions return `409` (`REV_CONFLICT` / `GOAL_VERSION_CONFLICT`). P4 controls
(`REQUEST_STOP` / `CANCEL_RUN` / `REQUEST_REPLAN`) require the current
`runId`/`epoch`; HTTP `202` means the control is **queued**, not applied. A
`REQUEST_STOP`/`CANCEL_RUN` moves the task to `STOPPING` and the run to
`STOP_REQUESTED`; only a node `APPLIED` receipt moves it to `CANCELLED` and
closes the run. `UNSUPPORTED`/`REJECTED`/`UNKNOWN` receipts leave the task in
`STOPPING` and are exposed through `latestControlCommand` (no false
cancellation).

Read-only Q6 audit access uses the same task-reader authorization: the caller
must be authorized for the task's project (claim or device binding) and be the
task creator. There is no write path for Q6 at the edge; the node-only E3
upload (`POST /v1/runs/{runId}/context-manifests`) stays internal.

### Device-binding mode (no project claim)

If a user has no project claim, provision a device binding for the same
subject value that appears as `actor` in `/identity`:

```bash
deploy/scripts/bootstrap-device.sh \
  --subject alice@example.com --project P9
```

The wrapper runs `bootstrap_device.py` in a one-off coordinator container on
the internal `backend` network (pairing endpoints are not exposed through
Caddy). It performs the P0a/P0b pairing flow once, never prints the pairing
ticket, and prints the resulting device id/owner/scope. Optionally restrict
actions with `--actions create_task,read_task,hold_task,approval,request_command,revise_goal`.
Re-running creates another binding; there is no browser UI for pairing or
device revocation yet (see known limits).

### Optional settings

- `AC_OAUTH2_COOKIE_EXPIRE` (default `12h`): session cookie lifetime; users
  re-authenticate after it expires unless refresh is configured in
  `secrets/oauth2-proxy.env`.
- `AC_OIDC_PROVIDER_DISPLAY_NAME`: text shown on the sign-in page.
- `AC_OAUTH2_COOKIE_NAME`: change only if you also update operational
  expectations; `__Host-` prefix requires HTTPS, `Path=/`, no `Domain`.
- `deploy/secrets/oauth2-proxy.env`: optional `OAUTH2_PROXY_*` overrides such
  as `OAUTH2_PROXY_COOKIE_REFRESH`, `OAUTH2_PROXY_ALLOWED_GROUPS` (see caveat
  above).
- `AC_IDENTITY_ROLES_HEADER` / `AC_WEB_IDENTITY_ROLES_HEADER` (default
  `X-Authenticated-Roles`): trusted roles header names for the coordinator and
  web client; keep them identical. Empty `AC_IDENTITY_ROLES_HEADER` disables
  coordinator roles parsing. With the default Keycloak/oauth2-proxy stack,
  roles come from OIDC groups (`role:...`) via `AC_WEB_GROUP_ROLE_PREFIX` and
  are forwarded under this header; a custom auth proxy may supply the header
  directly (authoritative when present). See
  [OIDC group-to-roles mapping](#mapping-idp-groups-to-project-authorization) and
  [Maker-checker roles and approver authority](#maker-checker-roles-and-approver-authority).
- `AC_WEB_GROUP_ROLE_PREFIX` (default `role:`): trusted-mode web prefix for
  extracting roles from the groups claim; empty disables; validated at web
  startup (safe chars 1–32; CLI `--group-role-prefix` conflicts fail startup).
  Only trusted-header mode uses it; Caddy/coordinator do not read it.
- `AC_APPROVER_SUBJECTS`: maker-checker approver allowlist on the coordinator
  (`subject` or `project:subject`, comma-separated; empty = none; e.g.
  `P9:carol@example.com`). Validated at coordinator startup; keep real pilot
  values in `deploy/.env` only.
- `AC_NOTIFY_*` (optional `--profile notify`): approval webhook delivery,
  events/format, HMAC secret, deep links and polling/retry settings. Off by
  default; see
  [Approval notifications (optional `notify` profile)](#approval-notifications-optional-notify-profile).
- `preflight.py` fails on placeholder values such as `example.com`; use
  `--allow-example` only to validate the template.

For local verification of the real OIDC path without an external IdP, this
repository also includes a **test-only** OIDC provider and scripted login
smoke (`deploy/tests/smoke/run_oidc_smoke.sh`, see
[Live OIDC test IdP](#live-oidc-test-idp)). It is not part of the production
stack; production must use your external IdP over HTTPS with trusted CAs.

## 5. TLS

- Caddy terminates TLS on `:443` with the mounted certificate/key and
  redirects HTTP `:80` to HTTPS (`308`). TLS 1.2 and 1.3 are enabled.
- Files live in `deploy/certs/` (mounted read-only at `/etc/caddy/certs`);
  `AC_TLS_CERT_FILE`/`AC_TLS_KEY_FILE` default to `fullchain.pem`/`privkey.pem`
  under that directory. `preflight.py` checks expiry, hostname coverage and
  key/certificate match when `openssl` is present.
- `AC_PUBLIC_HOST` is the Caddy site address and must match the certificate
  SAN. `AC_PUBLIC_URL` must be the matching `https://` base URL; the OIDC
  redirect URI is `<AC_PUBLIC_URL>/oauth2/callback`.
- HTTP→HTTPS redirect and TLS settings are in `deploy/caddy/Caddyfile`.
- **Renewal:** replace `deploy/certs/fullchain.pem` and `privkey.pem`, then
  reload Caddy:
  ```bash
  docker compose -f deploy/compose.yaml --env-file deploy/.env \
    exec caddy caddy reload --config /etc/caddy/Caddyfile
  ```
  Caddy does not run ACME in this stack; use your existing certbot/ACME or
  corporate PKI workflow. The stack terminates TLS itself; terminating TLS on
  an external load balancer is possible but then Caddy would need an HTTP-only
  configuration (not provided) and the LB must preserve `Host` and
  `X-Forwarded-Proto`.
- HSTS is intentionally left disabled in the template until all pilot
  browsers trust the certificate; enable the commented line in
  `deploy/caddy/Caddyfile` when ready.
- Response hardening headers (`X-Content-Type-Options`, `Referrer-Policy`,
  `X-Frame-Options`, `-Server`) are set by Caddy.

## 6. Security boundaries

### Trusted identity header contract

| Header | Direction | Notes |
| --- | --- | --- |
| `X-Authenticated-Subject` | Caddy → web → coordinator | Required from oauth2-proxy `X-Auth-Request-User` after OIDC login. Web returns `401` if missing/empty/duplicated. Coordinator `AC_IDENTITY_MODE=trusted-header`, `AC_IDENTITY_HEADER=X-Authenticated-Subject`. |
| `X-Authenticated-Projects` | Caddy → web → coordinator | Optional; only injected when the verified IdP groups claim is non-empty. Comma-separated canonical project ids. Coordinator `AC_IDENTITY_PROJECTS_HEADER=X-Authenticated-Projects`. Absent → device-binding fallback; present-but-empty at the coordinator fails closed. **OIDC groups map to projects only, never to roles.** |
| `X-Authenticated-Roles` | Caddy → web → coordinator (trusted) | Trusted roles header (`AC_IDENTITY_ROLES_HEADER`/`AC_WEB_IDENTITY_ROLES_HEADER`, default `X-Authenticated-Roles`). From the shipped Keycloak/oauth2-proxy stack, the web derives it from OIDC groups with `AC_WEB_GROUP_ROLE_PREFIX` (default `role:`); a custom auth proxy may instead return it from `/oauth2/auth` through Caddy `copy_headers` (authoritative when present). Client copies are stripped/redacted and never accepted from the browser. |
| `X-Auth-Request-User/Email/Groups/Roles` | oauth2-proxy/custom auth proxy → Caddy only | Intermediate auth-response headers; never forwarded to the web client. `X-Auth-Request-Roles` is stripped/redacted even though default oauth2-proxy does not emit it. |
| `X-Actor` | dev mode only | Never accepted in trusted mode; stripped at Caddy and never forwarded by the web proxy. |
| `X-Node-Id` | node runner → coordinator (internal) | Phase-1 trusted-node boundary. **Stripped at Caddy** and never forwarded by the web proxy; public traffic cannot act as a node. Only the node runner on the internal `backend` network sends it directly to the coordinator. |
| `X-Node-Token` | node runner → coordinator (internal) | The node's own protocol token (`node_token` secret → `AC_NODE_TOKEN`). The coordinator validates it against the `node_tokens` map and binds it to the target node id. **Stripped at Caddy** and never injected/forwarded by Caddy or the web proxy; public traffic cannot present it. |

How the boundary is enforced:

1. **Caddy strips every identity-carrying request header at the start of the
   route** (`request_header -X-Authenticated-Subject`, `-X-Authenticated-Projects`,
   `-X-Authenticated-Roles`, `-X-Auth-Request-*` (including
   `-X-Auth-Request-Roles`), the configured `AC_CADDY_ROLES_HEADER`, `-X-Forwarded-User/Email/Groups`, `-X-Actor`,
   `-X-Node-Id`, `-X-Node-Token`, `-X-Real-IP`,
   `-X-Forwarded-Uri/Method/Host/Proto`) before
   `forward_auth` runs. Client-supplied copies therefore cannot reach
   oauth2-proxy, the web client or the coordinator.
2. **Caddy authenticates via oauth2-proxy forward_auth** (`/oauth2/auth`).
   Unauthenticated or expired sessions are redirected (`302`) to
   `/oauth2/sign_in?rd=...`; only then are identity headers copied from the
   verified auth response.
3. **Injection is one-way**: `X-Authenticated-Subject` is always set from
   `X-Auth-Request-User`; `X-Authenticated-Projects` is set from
   `X-Auth-Request-Groups` only when non-empty, and omitted otherwise.
   The optional roles header is **only** copied from the verified
   `/oauth2/auth` response via `copy_headers ... {$AC_CADDY_ROLES_HEADER:X-Authenticated-Roles}`
   (default `X-Authenticated-Roles`); it is never synthesized from
   `X-Auth-Request-Groups`/project claims and there is no group/role prefix
   convention. Intermediate `X-Auth-Request-*` (including
   `X-Auth-Request-Roles`), `X-Actor` and `X-Node-Id` are removed
   before proxying to `web`. Caddy never sets `X-Node-Token`; the node token
   only exists on the internal node-runner → coordinator path.
   - Do **not** add `header_up -X-Authenticated-Projects` to the reverse_proxy
     blocks: Caddy applies `header_up` deletions after sets for the same field
     and would erase the injected value. Client copies are already removed by
     step 1 before auth; the value is only set after successful auth.
   - Do **not** add `header_up -X-Authenticated-Roles` either: it would erase
     the verified `copy_headers` value. Only `header_up -X-Auth-Request-Roles`
     is used (the intermediate auth-response name).
   - Caddy 2.11.9 is pinned because `forward_auth` `copy_headers` did not strip
     client copies before 2.11.2 ([CVE-2026-30851](https://nvd.nist.gov/vuln/detail/cve-2026-30851)).
     The explicit `request_header` strips are defence in depth even on a fixed
     version.
4. **Web proxy (trusted-header mode)** requires exactly one configured
   identity header on `/api/*` and `/identity`; it forwards only the configured
   identity header, the optional project-claims header, the optional configured
   roles header (`AC_WEB_IDENTITY_ROLES_HEADER`, default
   `X-Authenticated-Roles`, forwarded unchanged so the coordinator stays
   authoritative for role syntax), `Content-Type`, `Idempotency-Key` and
   `Accept` — never `X-Actor`, `X-Node-Id` or arbitrary headers. Dev mode
   rejects roles-header configuration and never forwards roles; roles alone
   never authenticate (missing subject → `401`). `/identity` exposes `roles`
   and `rolesHeader` for display. It also enforces a defence-in-depth API
   allowlist (below) and returns `Cache-Control: no-store` on API and
   `/identity` responses.
5. **Caddy API allowlist** (mirrors the web proxy):
   - **Outside `/api/*`:** exact `POST /integrations/github/issues` (no OIDC,
     no query string) is rewritten to `/v1/integrations/github/issues` and
     proxied directly to the coordinator; non-POST → `405`, query variants →
     `400`, body over `AC_GITHUB_MAX_REQUEST_BYTES` → `413`. Other
     `/integrations/*` paths keep the normal OIDC/web catch-all and are never
     proxied to the coordinator. See
     [GitHub Issue webhook intake](#github-issue-webhook-intake).
   - `GET /api/v1/health`
   - `GET /api/v1/projects` and `GET /api/v1/projects/{projectId}` (read-only
     first-class project registry; Host registrations carry only labels,
     metadata and a one-way fingerprint, never local paths). Project writes
     and all `/api/v1/host/*` directory-selection routes stay `403` at the
     edge; local onboarding uses the loopback Host bridge.
   - `GET /api/v1/projects/{projectId}/nodes`
   - `GET /api/v1/projects/{projectId}/development-sessions` and
     `GET /api/v1/projects/{projectId}/development-sessions/{sessionId}`
     (Q11/Q12 read-only session metadata; writes and the node-facing
     `POST /api/v1/nodes/{nodeId}/development-sessions/reports` route stay
     `403` at the edge)
   - `GET /api/v1/delivery-profiles` (read-only local web catalog from
     `contracts/delivery_profiles/v1.json`; POST/extra segments stay `403`)
   - `GET|POST /api/v1/tasks`
   - `GET /api/v1/tasks/{taskId}`, `GET /api/v1/tasks/{taskId}/events`
  - `GET /api/v1/tasks/{taskId}/context-manifests` (Q6 read-only audit; query
    `runId`, `afterCursor`, `limit` allowed)
  - `GET /api/v1/sops`, `GET /api/v1/sops/{sopId}/versions/{version}`
    (read-only built-in SOP catalog/detail; safe `sopId` lowercase slug,
    `version` safe segment; no query)
  - `GET /api/v1/tasks/{taskId}/sop` (Q9 read-only SOP/Plan/Stage/Gate
    projection; query `runId` only)
  - `GET /api/v1/tasks/{taskId}/evidence-bundles` (Q10 read-only evidence
    bundles/assertions; query `runId` and `limit` 1–20, default 10)
  - `GET /api/v1/tasks/{taskId}/evidence-artifacts/{contentRef}` (Q13 full
    immutable evidence content by 64-lowercase-hex contentRef; GET only, no
    query; task-scoped; `Content-Type: application/json`,
    `ETag`/`X-Content-Digest`/`X-Content-Kind`; Q10 stays the bounded list
    projection)
   - `POST /api/v1/tasks/{taskId}/hold`, `POST /api/v1/tasks/{taskId}/commands`
   - `POST /api/v1/tasks/{taskId}/goals` (P3 goal revision; POST only)
   - `POST /api/v1/tasks/{taskId}/takeover` (P6 explicit same-node run takeover;
     POST only, creator-only in the coordinator; any GET/PUT/PATCH/DELETE,
     `/takeover/extra`, `/runs/{id}/takeover` or node-marker request is `403`)
   - `POST /api/v1/goals/compile` (stateless GoalCompiler candidate helper; POST
     only, user-only; `GET`/`PUT`/`PATCH`/`DELETE`, `/goals/compile/extra`,
     `/tasks/{id}/goals/compile` and `/goals` stay `403`)
   - `GET /api/v1/approvals/{approvalId}`, `POST /api/v1/approvals/{approvalId}/decisions`
   Caddy uses separate GET and POST matchers, so method mismatches stay at the
   edge: `GET`/`PUT`/`DELETE` on `/api/v1/tasks/{id}/goals`, `POST` on
   `/api/v1/tasks/{id}/events`, `POST`/`PUT`/`PATCH`/`DELETE` on
   `/api/v1/tasks/{id}/context-manifests`, `GET` on `/hold`/`/commands`, and
   `GET`/`PUT`/`PATCH`/`DELETE` on `/takeover` or `/goals/compile` are all
   `403` (never `404`/`405` from the edge).
   Everything else under `/api/*` (including `/api/v1/nodes/*`,
   `/api/v1/commands/*`, `/api/v1/runs/*`, `/api/v1/pairings*`,
   `/api/v1/devices*`, `/api/v1/takeovers/*` and unknown paths) returns `403`
   at the edge, before reaching the web client. In particular the node-only
   takeover workspace-bundle upload/download endpoints
   (`GET|POST /api/v1/takeovers/{takeoverId}/workspace-bundle`) are **not**
   exposed at the edge; they remain on the internal node protocol, and Caddy
   strips `X-Node-Token`/`X-Node-Id` on browser requests. The web proxy
   enforces the same set and method checks independently.
   **Local Host onboarding is not reachable through the edge.** The web
   server can proxy `/api/v1/host/*` only to a loopback Host Admin API with a
   server-side bearer token when explicitly configured; Caddy never forwards
   those routes (and trusted-header mode disables the bridge unless an
   operator explicitly opts in). Remote project directories are added through
   that Host's own CLI or Node Console and appear in the coordinator through
   node-protocol project registration (`PR3_registerNodeProject`); the
   browser cannot submit an arbitrary coordinator path.
   `POST /takeover` and `POST /goals/compile` are user-only: the coordinator
   rejects `X-Node-Id`/`X-Node-Token` markers with `403 NODE_FORBIDDEN` if they
   ever reach it, and Caddy strips them before auth/proxy; unauthenticated
   requests (even with spoofed `X-Authenticated-*`/`X-Actor`/node headers) are
   redirected to `/oauth2/sign_in` before reaching the coordinator.
   P4 task controls reuse the already-exposed
   `POST /api/v1/tasks/{taskId}/commands` route; no new edge route was needed.
   Command **reads** (`GET /api/v1/commands/{id}`), the task command list
   (`GET /api/v1/tasks/{id}/commands`) and run routes remain `403` at the edge.
   Clients observe control progress through `GET /api/v1/tasks/{id}`
   (`latestControlCommand`, `nativeReceipt`, `phase`).
   Q6 audit access is **read-only**: `GET /api/v1/tasks/{taskId}/context-manifests`
   lists the stored `ContextManifest` audit rows for an authorized task reader
   (audit metadata plus manifest summary: goal/plan refs, P0/evidence digests,
   renderer, token estimate). It exposes no raw workspace artifacts, model
   credentials or node tokens. `POST`/`PUT`/`PATCH`/`DELETE` on that path,
   `/api/v1/tasks/{id}/context-manifests/extra`, and the node-only E3 upload
   route `/api/v1/runs/{id}/context-manifests` remain `403` at the edge; the
   web proxy enforces the same GET-only rule.
   **The read-only SOP/evidence projection** is exposed only as GET:
   `GET /api/v1/sops`, `GET /api/v1/sops/{sopId}/versions/{version}`,
   `GET /api/v1/tasks/{taskId}/sop` (Q9) and
   `GET /api/v1/tasks/{taskId}/evidence-bundles` (Q10). Safe path segments
   mirror the coordinator: `sopId` matches
   `[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?` (e.g. `timeline-change`), `version`
   matches `[A-Za-z0-9][A-Za-z0-9._-]{0,31}` (e.g. `1`), and `taskId` matches
   `[A-Za-z0-9][A-Za-z0-9._:-]{0,127}`; percent-encoding, `//`, `.`/`..`,
   trailing slashes and extra segments are rejected. Query strings are
   validated by the web proxy/coordinator: Q9 allows only `runId`, Q10 only
   `runId`+`limit` (1..20, default 10; digits only); unknown/duplicate query
   keys are rejected (web 403 / coordinator 400). `/api/v1/sops*` is
   **user-only** (any authenticated user; node markers/tokens are rejected
   `403 NODE_FORBIDDEN`); Q9/Q10 use the same task-reader authorization as
   Q1/Q6 (creator + project/device, maker-checker authorized approver, or
   assigned node-marked read internally; through Caddy/web they are OIDC user
   GET routes with node headers stripped). Non-GET methods, wrong/missing/extra
   segments, `/api/v1/runs/*` variants and node routes remain `403` at the
   edge. There is **no** SOP authoring/publish/hot-reload or stage-transition
   write API; Q9/Q10 only SELECT coordinator facts (Profile A read-only
   projection, no archive-summary API). See
   [read-only SOP and evidence routes](#read-only-sop-and-evidence-routes)
   and the [pilot guide](../docs/pilot/PILOT-KIT.md).
6. **Network separation**: `backend` is internal (no internet egress);
   coordinator and node-runner publish no ports; node egress uses a dedicated
   network with only the node runner attached. `web` is reachable only from
   Caddy on `backend`; it must never be published directly, because it trusts
   the configured header.
7. **Log redaction**: Caddy access **and** error logs delete cookies,
   authorization headers, identity/project/roles headers
   (`X-Authenticated-Roles`, `X-Auth-Request-Roles`, etc.), `X-Node-Token` and
   `Set-Cookie`. Caddy also removes `code`, `state`, `session_state` and `iss`
   query parameters (Keycloak-style callback params) from logged URIs, and
   oauth2-proxy excludes `/oauth2/callback` from its request
   log, so single-use OIDC authorization codes are not written to either log.
   The `/oauth2/start` redirect `Location` response header (which contains the
   authorize URL with `state`, a single-use CSRF value rather than a
   credential) still appears in Caddy response-header logs; delete
   `resp_headers>Location` in the Caddy log filter if your policy forbids that.
   Session cookie values are not written to container logs. Note that the web
   client and coordinator still log actors/project ids as application data,
   and reverse proxies/IdPs may log their own audit data.
8. **Secrets**: OIDC client secret, oauth2-proxy cookie secret, the per-node
   token map (`node_tokens`) and the node token (`node_token`) are Docker
   secrets mounted read-only; node model API keys live in a git-ignored env
   file or the node volume; `.env`, `secrets/`, `certs/` and `backups/` are
   git-ignored. `preflight.py` warns on group/world-readable secret files and
   validates the map, token formats and node-id/token consistency.
9. **Contracts (`Caddyfile`)**: the allowlist regex, stripping lines,
   conditional project injection, roles-header strip/copy boundary and log
   filters are covered by
   `deploy/tests/test_assets.py`, including a cross-check against
   `clients/web/server/routes.py::_api_path_allowed`.

### Read-only SOP and evidence routes

The console reads SOP/Plan/Stage/Gate progress (Q9) and evidence bundles
(Q10). There is **no execution engine, stage-transition
write API, SOP authoring/publish/hot-reload API, evidence write or new
approval authority**; the coordinator seeds the built-in
`timeline-change@1` definition at startup (migration `019_sop_plan.sql`,
idempotent, immutable after publish) and pins `plans` rows transactionally on
P2/P3 when `sopRef` resolves. Old databases (migrations 001–018) upgrade
safely; old tasks are **not backfilled** and project as legacy/unavailable.
The coordinator image copies `contracts/sop` to `/app/contracts/sop` and
requires `/app/contracts/sop/v1` at startup. The node image includes
`contracts/harness/v1/capability-manifest.schema.json` for adapter discovery.
The shared [build context](../.dockerignore) excludes tests, examples and
project-specific rules. Operators supply those rules through read-only mounts.

**Browser edge routes (GET only, OIDC user routes):**

| Route | Purpose | Query |
| --- | --- | --- |
| `GET /api/v1/sops` | Built-in SOP catalog (`timeline-change@1`, stageCount, workflowDigest) | none |
| `GET /api/v1/sops/{sopId}/versions/{version}` | Immutable SOP definition (workflow/stages/gates/allowedActions) | none |
| `GET /api/v1/tasks/{taskId}/sop` | Q9 SOP/Plan/Stage/Gate projection (Profile A) | `runId` optional (historical) |
| `GET /api/v1/tasks/{taskId}/evidence-bundles` | Q10 evidence bundles/assertions (newest first) | `runId` optional; `limit` 1–20 (default 10) |

Safe segments: `sopId` `[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?`, `version`
`[A-Za-z0-9][A-Za-z0-9._-]{0,31}`, `taskId`/`runId`
`[A-Za-z0-9][A-Za-z0-9._:-]{0,127}`. Caddy and the web proxy mirror the same
GET-only shapes; percent-encoded separators/traversal (`%2F`, `%5C`, `%2e%2e`),
`//`, trailing slash, extra/missing segments and unknown/duplicate query keys
are rejected (`403` at the edge/web, `400 INVALID_REQUEST` at the coordinator
where reached). Wrong/missing IDs: unknown task → `404`; malformed ID →
`400`; non-GET on a valid shape → `405` at the coordinator, `403` at the edge
(write methods are not exposed). `/api/v1/runs/*`, node routes and the
host-node gateway are unchanged and remain blocked/unexposed.

**Auth / data boundary:** `/api/v1/sops*` is user-only — any authenticated user
may read it; node markers/tokens (`X-Node-Id`/`X-Node-Token`) get
`403 NODE_FORBIDDEN` at the coordinator and are stripped at the edge. Q9/Q10
use the same task-reader authorization as Q1/Q6 (creator with project/device
scope, maker-checker authorized approver, or assigned node-marked read
internally; foreign users get `403`/`404`). Responses never include raw
workspace/artifact bytes, instruction text, bound facts, previews or prompts;
Q10 bounds expected/actual/source/refs/verifier to ≤500 chars. Q9/Q10 are
read-only SELECT projections; they do not mutate tasks, approvals, commands,
leases or evidence.

**Profile A honesty:** stages that cannot be proven from coordinator facts
(S20 analysis; B0/W0/write-boundary/X1; S80 audit record) are reported as
`NOT_OBSERVABLE`/`UNVERIFIED` and never `PASS`; UNKNOWN/CONFLICT are
fail-closed. Legacy/no-plan tasks return `200` with
`sopState: LEGACY_UNAVAILABLE` (or `UNSUPPORTED_SOP_REF` for unknown scenario
refs such as `issue-intake@1`), empty stages/gates and a degraded reason; the
console shows an explicit “SOP unavailable” state and never fake progress.
`TaskSummary.instructionPreview`/`pendingApprovalCount` are additive list
fields (always present in new list responses; old DB rows `null`/`0`); list
ordering/filters/cursors are unchanged. The [pilot metrics guide](../docs/pilot/SUCCESS-METRICS.md)
explains how to interpret results. See the [coordinator guide](../services/coordinator/README.md)
for the wire contract.

**Runbook checks (authenticated user cookie/session):**

```bash
# 1) Catalog and built-in definition
curl -sS -b cookies.txt "https://$AC_PUBLIC_HOST/api/v1/sops" | jq .
curl -sS -b cookies.txt "https://$AC_PUBLIC_HOST/api/v1/sops/timeline-change/versions/1" | jq '.sopRef, (.workflow.steps|length)'
# 2) Q9/Q10 for an authorized task (use a task id visible to the user)
curl -sS -b cookies.txt "https://$AC_PUBLIC_HOST/api/v1/tasks/task-1/sop" | jq '.sopState, .plan.planRef, (.stages|length), .degraded'
curl -sS -b cookies.txt "https://$AC_PUBLIC_HOST/api/v1/tasks/task-1/evidence-bundles?limit=10" | jq '.bundles[0].acceptanceEligible, .truncated'
# 3) Negative boundaries (expect 403 at the edge; 302 unauthenticated)
curl -sS -o /dev/null -w '%{http_code}\n' -X POST -b cookies.txt "https://$AC_PUBLIC_HOST/api/v1/sops"
curl -sS -o /dev/null -w '%{http_code}\n' -b cookies.txt "https://$AC_PUBLIC_HOST/api/v1/tasks/task-1/sop/extra"
curl -sS -o /dev/null -w '%{http_code}\n' "https://$AC_PUBLIC_HOST/api/v1/tasks/task-1/evidence-bundles"
```

`deploy/tests/test_assets.py` checks the Caddy/web allowlist parity, safe
shapes and write blocking; `deploy/tests/smoke/run_smoke.sh` exercises catalog,
detail, Q9/Q10, auth/edge negatives and TaskSummary fields through the real
Caddy/auth-stub stack. See [deployment checks](#11-deployment-checks).

### Maker-checker roles and approver authority

For tasks with `approvalPolicy.makerChecker=true`, the creator (maker)
cannot decide an A3 approval. Another authorized approver (checker) must
decide. Use `requiredApprovals` from 1 to 5 to set the **quorum**. For
example, the `dual-approval` pack requires two distinct approvers.

The web proxy converts verified OIDC groups such as `role:approver` and
`role:<project>:approver` into role tokens. It excludes those groups from
project claims. A trusted proxy can also send a direct roles header, and the
coordinator accepts a configured `AC_APPROVER_SUBJECTS` allowlist.

| Setting | Where | Default | Meaning |
| --- | --- | --- | --- |
| `AC_IDENTITY_ROLES_HEADER` | coordinator | `X-Authenticated-Roles` | Trusted roles header parsed from the Caddy/web boundary. Empty disables coordinator roles parsing (roles are then ignored; approver authority still uses `AC_APPROVER_SUBJECTS` if set). |
| `AC_WEB_IDENTITY_ROLES_HEADER` | web | `X-Authenticated-Roles` | Roles header read from Caddy and forwarded to the coordinator (trusted-header mode only). Keep equal to `AC_IDENTITY_ROLES_HEADER`; empty/`-` disables roles on the web side. Group-derived roles are forwarded under this header when no direct header is present. |
| `AC_WEB_GROUP_ROLE_PREFIX` | web | `role:` | Trusted-mode group-to-roles prefix: OIDC groups starting with it become role tokens (prefix stripped) and are never forwarded as project claims; invalid suffix → `400 INVALID_ROLES`. Empty disables extraction. Safe 1–32 chars `[A-Za-z0-9_.:-]`; only trusted-header mode uses it; not needed by Caddy/coordinator. |
| `AC_CADDY_ROLES_HEADER` | Caddy (derived) | `X-Authenticated-Roles` | Header Caddy strips from clients and copies only from a verified `/oauth2/auth` response. Compose derives it as `${AC_IDENTITY_ROLES_HEADER:-X-Authenticated-Roles}` so an empty coordinator value still strips the default header. |
| `AC_APPROVER_SUBJECTS` | coordinator | empty | Maker-checker/quorum approver allowlist fallback: comma-separated `subject` or `project:subject` entries, e.g. `P9:alice@example.com,bob@example.com` or `P9:carol@example.com,P9:erin@example.com` for a two-approver quorum. Not required when OIDC role groups (or a custom trusted roles header) are used; keep for IdPs without role groups. Empty = no env approvers. Validated at coordinator startup; invalid entries fail startup (`SystemExit`/`ValueError`). Put real pilot subjects only in git-ignored `deploy/.env`, never in `.env.example`, logs or tickets. |

Subjects are matched as exact raw strings and may themselves contain `:`
(e.g. a bare `actor:U7`, or project-scoped `P9:actor:U7`); entries are trimmed,
must be ≤256 chars, and reject whitespace, control characters, `*` and
unsupported characters. For the project-scoped form, the project prefix
must be a safe id (letters/digits/`._-`).

**Trusted roles header contract (`X-Authenticated-Roles`).**

- **Source precedence:**
  1. **Direct trusted roles header** (custom auth proxy; `X-Authenticated-Roles`
     or configured name) present—even empty/malformed—is **authoritative**.
     Caddy `copy_headers` forwards it unchanged; web forwards it unchanged and
     does **not** merge group roles. Present-but-empty fails closed (empty role
     set; env allowlist ignored); malformed direct header yields the
     coordinator's `400 INVALID_ROLES`. Group tokens are still filtered out of
     project claims.
  2. **OIDC group-derived roles** (default Keycloak/oauth2-proxy stack): when
     no direct header is present, web extracts groups starting with
     `AC_WEB_GROUP_ROLE_PREFIX` (default `role:`) from the Caddy-forwarded
     groups header (`X-Authenticated-Projects`), strips the prefix, validates
     each token, dedupes preserving order, and forwards the comma-separated
     roles under the configured roles header. Role-prefixed groups are never
     forwarded as projects; an empty/invalid suffix (`role:`, `role:bad role`,
     `role:bad*role`) is `400 INVALID_ROLES` on `/identity` and `/api/*`
     (nothing forwarded).
  3. **Neither** → no roles header is forwarded; the coordinator may still use
     `AC_APPROVER_SUBJECTS` fallback. If `AC_WEB_GROUP_ROLE_PREFIX=""`,
     extraction is disabled and `role:` groups become project claims.
     If the roles header is disabled (`-`), roles
     are neither forwarded nor displayed, but role groups are still filtered
     from projects.
- Client copies (`X-Authenticated-Roles`, `X-Auth-Request-Roles`,
  `X-Authenticated-Projects`, `X-Auth-Request-Groups`, configured name) are
  stripped before `forward_auth` and redacted from Caddy logs. The host-node
  gateway strips and never forwards roles/groups.
- Group names are matched **exactly/case-sensitively** after the prefix; the
  Keycloak groups must be `role:approver` and/or `role:<project>:approver`
  (e.g. `role:P9:approver`). Role tokens must match the coordinator syntax
  (`[A-Za-z0-9_.:@|+/=-]{1,64}`, max 64 groups). Caddy still passes the
  verified groups as `X-Authenticated-Projects`; web partitions them.
- Web `/identity` (trusted mode) exposes `projects` (filtered; never contains
  `role:` tokens), `roles` (effective direct-header or group roles),
  `rolesSource` (`"header"`/`"groups"`/`"none"`), `groupRolePrefix`
  (`"role:"` default; `null` when disabled/dev) and `rolesHeader`, plus the
  existing fields. Dev mode is unchanged (`groupRolePrefix:null`,
  `rolesSource:"none"`).
- Roles are a roles-only list: comma-separated or a JSON array of tokens
  matching `[A-Za-z0-9_.:@|+/=-]{1,64}`, max 64 tokens, trimmed/deduplicated;
  no wildcards, whitespace or control characters. A malformed/unsafe header
  yields `400 INVALID_ROLES` from the coordinator. An **absent** header means
  no roles and the coordinator may still use the `AC_APPROVER_SUBJECTS`
  fallback; a **present-but-empty** header fails closed (empty role set,
  env allowlist ignored). A non-empty header with no matching approver role
  may still fall back to an env approver. Web `/identity` exposes
  `roles`/`rolesHeader` for display only; the coordinator is authoritative for
  parsing and authorization.
- Roles alone never authenticate: a request without a trusted subject is
  `401 UNAUTHENTICATED`; dev mode rejects roles-header configuration and never
  forwards roles.

**Approver authority (trusted-header mode).** Roles may come from the direct
trusted roles header or from OIDC role groups. An
approver for a project is any of:

1. a project-scoped role `<project>:approver` in the trusted roles header
   (implies project access);
2. an env entry `project:subject` in `AC_APPROVER_SUBJECTS` (implies project
   access; the shipped pilot fallback);
3. a global role `approver` or a bare env `subject`, **and** the actor has the
   project through trusted project claims or device binding (`read_task` for
   approval reads; `approval` for A3 decisions).

For A3 decisions on a maker-checker task: the task creator gets
`403 SELF_APPROVAL_FORBIDDEN`; an unauthorized non-creator gets
`403 APPROVER_NOT_AUTHORIZED`; an authorized approver proceeds with the normal
decision/state-machine flow. For quorum tasks, an actor who already recorded a
decision gets `409 APPROVAL_ALREADY_DECIDED` on a new idempotency key; see
"Quorum approvals" below. Non-maker-checker tasks keep the existing
creator-only F25 rule (non-creator → `403 FORBIDDEN`). Dev mode (local only,
not a security boundary) still lets a non-creator decide maker-checker tasks
(quorum in dev mode: any N distinct non-creators).

**Task policy (`approvalPolicy`).**

- `POST /v1/tasks` accepts optional strict
  `approvalPolicy:{makerChecker:bool, requiredApprovals?:int}` (custom tasks
  default `makerChecker=false`, `requiredApprovals=1`; `requiredApprovals` is
  1–5 and `>1` requires `makerChecker=true`; unknown fields are rejected).
  With `scenarioPackId`, policy comes from the pack: `controlled-fix` →
  `makerChecker=true, requiredApprovals=1`; `dual-approval` →
  `makerChecker=true, requiredApprovals=2`; `frontend-change` /
  `read-only-query` → `makerChecker=false, requiredApprovals=1`; custom packs
  missing `makerChecker`/`requiredApprovals` default to `false`/`1`. An
  explicit mismatch with the pack (maker-checker **or** quorum size) returns
  `409 APPROVAL_POLICY_CONFLICT`; matching values are allowed. Effective
  policy is part of the P2 idempotency digest (same key with changed quorum →
  `409 KEY_REUSED`).
- Migration 015 adds `tasks.maker_checker_required` (bool, default `0`). Q1
  adds maker-checker; migration 017 adds `tasks.required_approvals` and
  `approvals.required_approvals` (ints, default `1`) plus the
  `approval_decisions` table. Q1 always returns
  `approvalPolicy:{correction:"required",final:"required",makerChecker:bool,requiredApprovals:int}`;
  task lists always include `makerCheckerRequired` and `requiredApprovals`;
  task audit rows and `TaskCreated` include both. P3 goal revision, takeover
  and handoff preserve the policy.
- **Keycloak/group role setup:** create IdP groups named exactly
  `role:approver` (global approver; needs project access via a project group/
  claim) and/or `role:<project>:approver` (e.g. `role:P9:approver`; implies
  approver authority for P9), and assign them to pilot approvers in addition
  to their project groups (`P9`). The default Keycloak realm/smoke includes
  test users `carol` (P9 + `role:P9:approver`), `grace` (P9 + `role:approver`),
  `frank` (`role:P9:approver` only, fail-closed projects) and `badrole`
  (malformed group) — see
  [Real external OIDC provider (Keycloak) smoke](#real-external-oidc-provider-keycloak-smoke).
  No custom auth proxy and no `AC_APPROVER_SUBJECTS` entry are needed for the
  role-group path. For quorum, assign the role group to at least N distinct
  approvers (e.g. two users with `P9` + `role:P9:approver`, or one with
  `role:P9:approver` and one with `role:approver` + `P9`). The env allowlist
  (`P9:carol@example.com,P9:erin@example.com`) and a custom proxy emitting
  `X-Authenticated-Roles` remain supported fallbacks/precedence paths.

**Quorum approvals (`requiredApprovals` 1–5).**

- **Policy and packs:** N distinct authorized approvers must each record a
  positive decision (`CORRECTION:CORRECT` or `FINAL:ACCEPT`). The built-in
  `dual-approval` pack (HIGH, `makerChecker=true`, `requiredApprovals=2`,
  allow `path:web/index.html`, deny `path:ac/store.py`, `AC01`) and custom
  `requiredApprovals` 2–5 are
  supported; max 5. Packs are authoritative; omit `approvalPolicy` when
  selecting a pack. There is no ordered chain, role-specific approval
  routing, delegation or per-approver expiry.
- **Partial positive decision:** while `decisionCount < requiredApprovals`, A3
  records a decision row, increments `approvalRev`, keeps the approval
  `PENDING`, leaves task phase/rev/current run unchanged and queues no
  command; the response has `approvalState:"PENDING"`, `requiredApprovals`,
  `decisionCount`, `approvalsRemaining` and no `commandId`, and an
  `ApprovalDecisionRecorded` outbox event is emitted. Approval detail includes
  `decisions[]` with `decisionId`, `actor`, `choice`, `reason`, `annotations` and
  `decidedAt`. The latest reason is also available as `decisionReason`.
  The overview excludes reviewer reasons. Top-level `actor`, `decidedBy` and
  `choice` stay `null` until final.
- **Final decision and veto:** reaching N positive decisions finalizes the
  approval (`DECIDED`, final deciding `actor`/`choice` stored, existing
  command/state-machine flow, `ApprovalDecided` outbox); `decisions[]` lists
  all N rows. **Any non-positive choice is a single-approver veto:**
  `REPLAN`, `REQUEST_REVISION`, `CANCEL` or `RETURN` finalizes immediately
  with that choice and one decision row (no quorum wait). N=1 and
  non-maker-checker behavior are unchanged.
- **Duplicate/stale/idempotency:** a second decision by the same actor with a
  new idempotency key → `409 APPROVAL_ALREADY_DECIDED` (same key replay
  returns the stored response); stale approval/task rev → `409 REV_CONFLICT`;
  `APPROVAL_FINAL` for non-PENDING; creator/unauthorized errors unchanged.
  The first partial decision increments `approvalRev` (e.g. `1` → `2`), so
  the next approver must send the current `expectedApprovalRev` and
  `expectedTaskRev`/`boundDigest`; web/API clients refresh after partial.
- **Migration/old DB:** migration 017 adds `required_approvals` defaults and
  `approval_decisions` (`UNIQUE(approval_id, decision_seq)` and
  `UNIQUE(approval_id, actor)`); migration 001–016 rows default to 1/empty.
  Old DBs/legacy approvals stay readable; views synthesize one display
  decision for legacy `DECIDED` rows, while decision rows/overview
  `decisions.recorded` start at 0. Treat approval details and audit exports
  as sensitive. They can include reviewer reasons and annotations. The
  overview and notifications omit those details.
- **Overview/queue/notifier:** overview adds `approvals.partiallyApproved`,
  `approvals.decisions.recorded` and queue fields `requiredApprovals`,
  `decisionCount`, `approvalsRemaining`; queue actionability excludes actors
  who already recorded a decision. Notifier events may optionally include
  `ApprovalDecisionRecorded` (default events unchanged; see notifier section);
  generic/slack payloads add `requiredApprovals`/`decisionCount`/
  `approvalsRemaining` (and actor/choice/decisionId for recorded events).
- **Approver/quorum operations:** with the default Keycloak/oauth2-proxy
  stack, assign `role:P9:approver` (project) or `role:approver` + project
  group (global) to N distinct approvers in the IdP — no `AC_APPROVER_SUBJECTS`
  entry is needed. The allowlist (`P9:carol@example.com,P9:erin@example.com`)
  and custom-proxy direct roles remain supported; configure one path
  deliberately. Removing an approver/role group while a quorum is partial can
  strand the approval below N eligible approvers—update IdP groups or the
  allowlist deliberately and communicate to the team. The auth-stub smoke
  exercises a live two-approver `dual-approval` task via
  `AC_APPROVER_SUBJECTS` (creator blocked, partial, duplicate 409, final,
  veto, overview quorum fields); the live-OIDC smokes exercise the same
  quorum through OIDC role groups (`carol` partial + `grace` final, no
  allowlist) and malformed/role-only group handling; coordinator/web tests
  cover the full policy matrix.

**Deployment notes and limits.** `AC_APPROVER_SUBJECTS` is static env: changing
it requires recreating/restarting the coordinator. Group-derived roles are
controlled by IdP groups and `AC_WEB_GROUP_ROLE_PREFIX`; changing the prefix
requires restarting web, and IdP group changes take effect for new
authentications/session refreshes (existing oauth2-proxy sessions may carry
stale groups). There is no coordinator admin UI/API for RBAC or approver
management, no role expiry/audit beyond the request actor, and no
per-approval delegation. Quorum is parallel distinct-approver counting only
(max 5; no ordered chain, role-specific routing, delegation or per-approver
expiry; one veto finalizes). `AC_APPROVER_SUBJECTS` is not a secret but
reveals subject/project mappings in container env, so keep real pilot values
in git-ignored `deploy/.env`. Caddy's log filter deletes the default
`X-Authenticated-Roles`, `X-Auth-Request-Roles`, `X-Auth-Request-Groups` and
`X-Authenticated-Projects`; if you configure a custom roles header name via
`AC_IDENTITY_ROLES_HEADER`, Caddy still strips it before auth and forwards it
from the verified auth response, but add the custom name to the Caddy log
filters if it must also be redacted under a non-default name. The auth-stub
smoke verifies role-header spoof stripping/forwarding, coordinator
valid/malformed role handling, live maker-checker A3 duties and a live
two-approver `dual-approval` quorum via `AC_APPROVER_SUBJECTS`; the OIDC stub
and live Keycloak smokes verify role-group partitioning, spoof
stripping/redaction, malformed-group `400 INVALID_ROLES`, role-only
fail-closed behavior and a live role-group quorum via the real
oauth2-proxy/Caddy edge. Direct-header precedence/JSON-array roles/
present-but-empty fail-closed semantics and coordinator role parsing remain
covered by coordinator/web/auth-stub tests.

### GitHub Issue webhook intake

A **signed GitHub Issue webhook**
creates a controlled, human-approvable task from an external issue. It is
**external ticket intake only** — no generic bot, no GitHub comments/replies,
no close/reopen/label write-back, no auto-merge and no update/re-run of an
existing task. Existing browser/node routes, approval/quorum semantics, guards
and permissions are unchanged. The authoritative endpoint/goal/label contract
is in
[services/coordinator/README.md](../services/coordinator/README.md).

#### Edge route, headers and logging

- **Public URL:** `https://<AC_PUBLIC_HOST>/integrations/github/issues` —
  exact path, `POST` only, **no query string**, **no OIDC and no
  `forward_auth`**. Caddy strips client `X-Actor`, `X-Authenticated-*`,
  `X-Auth-Request-*`, `X-Forwarded-User/Email/Groups/For`, `X-Node-Id`,
  `X-Node-Token`, `Cookie` and `Authorization` on this route, forwards
  `X-Hub-Signature-256`, `X-GitHub-Event`, `X-GitHub-Delivery` and
  `Content-Type` (plus normal proxy headers), rewrites the path to
  `/v1/integrations/github/issues`, and proxies directly to
  `AC_COORDINATOR_UPSTREAM` (`coordinator:8080`, internal `backend` network).
  It never goes through the web `/api/*` proxy; the web allowlist has no
  integrations route.
- **Edge gates:** non-POST on the exact path → `405 {"code":"METHOD_NOT_ALLOWED",
  "message":"method not allowed"}`; `?query` on the path → `400
  {"code":"INVALID_REQUEST","message":"webhook query parameters are not
  allowed"}` at Caddy (never proxied; the coordinator also rejects non-empty
  query); request body over `AC_GITHUB_MAX_REQUEST_BYTES` → `413` at Caddy (the
  coordinator enforces the same bound); other `/integrations/*` paths fall
  through to the normal OIDC/web catch-all (never proxied to the coordinator).
  The coordinator still validates the exact raw path
  (`/v1/integrations/github/issues`), method, query, signature and body if
  reached directly.
- **No secret at the edge:** Caddy receives only `AC_COORDINATOR_UPSTREAM` and
  `AC_GITHUB_MAX_REQUEST_BYTES`; the webhook secret is configured on the
  coordinator only. Both Caddy log filters (default/error and site access log)
  delete `X-Hub-Signature-256` and `X-Hub-Signature`; Caddy never logs request
  bodies, and the coordinator never logs secrets, signatures or issue text.
  The smoke checks Caddy/coordinator logs for the secret, signature value and
  marker issue text.
- **Host-node gateway unchanged:** it exposes node-protocol paths only and has
  no GitHub webhook route.

#### Configuration (coordinator env; static per process)

| Variable | Default | Meaning / validation |
| --- | --- | --- |
| `AC_GITHUB_WEBHOOK_SECRET` | empty | HMAC-SHA256 signing secret for `X-Hub-Signature-256: sha256=<hex>` (exact raw body, constant-time compare). Empty/whitespace **disables** the integration (`POST` → `404 INTEGRATION_DISABLED`; other settings are ignored, so leftover repo/default/limit values never fail startup). Non-empty enables; never logged/echoed/stored. Keep real values only in git-ignored `deploy/.env` (or a secret injector). |
| `AC_GITHUB_REPOS` | empty | Required when enabled: comma-separated `owner/repo=project:node` mappings, e.g. `octo/demo=P9:N3` (for the smoke: `octo/demo=P9:N10,octo/other=P10:N3`). Repo lookup is case-insensitive; response/issue URL use the configured canonical repo. Invalid/duplicate entries or empty when enabled → coordinator startup error. |
| `AC_GITHUB_DEFAULT_SCENARIO` | empty | Optional fallback pack when an issue has no `ac:<packId>` label. Empty = label required. When set it must be an existing **maker-checker** pack (`controlled-fix`, `dual-approval`, custom maker-checker); unknown/non-maker → startup error. An explicit label overrides the default and its errors win. |
| `AC_GITHUB_HARNESS` | empty (required when enabled) | Task harness for issue-created tasks. **No implicit default**: when the intake is enabled, set it explicitly (`codex` or `claude`); missing → coordinator startup error. |
| `AC_GITHUB_MODE` / `AC_GITHUB_CAPABILITY_REF` / `AC_GITHUB_SOP_REF` | `MANAGED_WRITE` / `K1` / `issue-intake@1` | Task fields for issue-created tasks (pack goal/policy stay authoritative). Non-empty safe strings; invalid → startup error. |
| `AC_GITHUB_MAX_BODY_CHARS` | `4000` | Characters kept from untrusted `issue.body` (range 100–20000); longer bodies are truncated with `...[issue body truncated]`. The total goal instruction is hard-bounded to 8000 chars, so the effective body cap may be smaller. |
| `AC_GITHUB_MAX_REQUEST_BYTES` | `1048576` (1 MiB) | Max webhook request bytes (range 1024–8388608); enforced by Caddy and the coordinator (`413 PAYLOAD_TOO_LARGE`, checked before signature; `404 INTEGRATION_DISABLED` precedes `413`). Also passed to Caddy. |
| `AC_COORDINATOR_UPSTREAM` | `coordinator:8080` | Caddy-only internal upstream for the rewritten webhook route. Keep on the internal `backend` network; never a public URL. |

**Validation/preflight:** `preflight.py` does not parse GitHub intake settings.
The coordinator validates them at startup once a non-empty secret is set and
exits with a bounded error (no secret echoed) on invalid/duplicate/missing
repos, unknown/non-maker default, or out-of-range limits. `.env.example` ships
an empty secret/repo/default (safe disabled defaults). After changing
`deploy/.env`, recreate the coordinator (and Caddy if
`AC_COORDINATOR_UPSTREAM`/`AC_GITHUB_MAX_REQUEST_BYTES` changed); healthcheck
only proves the coordinator is up, so verify the route with GitHub's automatic
`ping` (expect `200 {"status":"pong"}`) and/or the auth-stub smoke. Rotating
the secret requires updating both `deploy/.env` and the GitHub webhook secret
and recreating the coordinator; old signatures immediately fail `401`.
Clearing the secret + recreate disables the endpoint (`404`) — also delete the
GitHub webhook if it is no longer needed.

#### Enabling GitHub Issue intake

1. Generate an HMAC secret (for example `openssl rand -hex 32`) and put it in
   git-ignored `deploy/.env` together with the repo mapping:

   ```bash
   AC_GITHUB_WEBHOOK_SECRET=<random secret>
   AC_GITHUB_REPOS=octo/demo=P9:N3
   AC_GITHUB_DEFAULT_SCENARIO=
   AC_GITHUB_HARNESS=codex   # required explicitly (codex|claude); no default
   AC_GITHUB_MAX_BODY_CHARS=4000
   AC_GITHUB_MAX_REQUEST_BYTES=1048576
   ```

2. Recreate the coordinator (`docker compose --env-file .env -f compose.yaml
   up -d --wait coordinator`; add `caddy` if the edge env changed) and verify
   it is healthy. Re-run `deploy/scripts/validate.sh`/the auth-stub smoke if
   you changed compose/Caddy configuration.
3. In the GitHub repository: **Settings → Webhooks → Add webhook**.
   - **Payload URL:** `https://<AC_PUBLIC_HOST>/integrations/github/issues`
   - **Content type:** `application/json`
   - **Secret:** the same value as `AC_GITHUB_WEBHOOK_SECRET`
   - **Events:** **Issues** (and the automatic `ping`; no other events are
     needed — unsupported events are ignored `202`).
   - Ensure the public TLS certificate is trusted by GitHub (no self-signed
     pilot cert unless GitHub is configured to trust it); do not expose the
     coordinator or web directly.
   - After saving, GitHub sends a signed `ping`; the delivery should show
     `200 {"status":"pong"}`. A `401` means the secret/signature does not
     match; `404` means the integration is disabled (secret empty) or the
     route/webhook URL is wrong; `405`/`400` mean wrong method/query/URL.
4. Use labels to choose a scenario pack: add `ac:dual-approval` (maker-checker,
   2 distinct approvers) or `ac:controlled-fix` (maker-checker, 1 approver),
   or a custom maker-checker pack id. The issue must be **opened** or
   **labeled** (adding the label to an existing issue creates the task);
   reopening/editing/commenting does not create or update tasks. Reserve
   `frontend-change`/`read-only-query` for human-created tasks: those
   non-maker-checker packs are rejected for external issues
   (`422 SCENARIO_POLICY_UNSUPPORTED`) because a GitHub issue creator is not a
   human approver. Without an `ac:` label and with no default scenario, the
   delivery is ignored (`202 {"status":"ignored","reason":"no scenario
   label"}`).
5. Approvers work the resulting task like any other maker-checker/quorum task
   (queue, Q1/Q2 origin, A3 decisions). The synthetic creator
   `github:<repo>#<n>` can never approve or hold; P5 hold is creator-only, so
   an issue task normally reaches its first human approval through an
   acceptance-eligible E2 bundle opening a FINAL approval. The auth-stub smoke
   exercises this path end to end through the real edge.

#### Label, payload and duplicate rules

- **One issue = one task** (`issue_tasks` primary key `(provider, repo,
  issue_number)`, migration 018): `opened`/`labeled` deliveries for an
  already-linked issue return `200 {"status":"duplicate", ...}` with the same
  task/command and create no second task. Duplicate checks run before
  label/default errors; unsupported actions remain ignored (`202`).
- **Label selection:** trimmed/case-insensitive `ac:` prefix; one distinct pack
  id; multiple distinct packs → `422 AMBIGUOUS_SCENARIO_LABEL`; unknown/empty
  id → `422 UNKNOWN_SCENARIO_LABEL`; non-maker-checker pack → `422
  SCENARIO_POLICY_UNSUPPORTED`. Duplicate labels for the same pack are fine.
  Unknown repo → `403 REPO_NOT_CONFIGURED`. Missing/malformed
  `X-GitHub-Event`/payload → `400 INVALID_PAYLOAD`; unsupported event/action
  → `202 {"status":"ignored","reason":"unsupported event"|"unsupported
  action"}`.
- **Goal/policy:** the pack `goalTemplate` is authoritative for allow/deny,
  acceptance refs and approval policy/quorum; issue text can never add
  permissions or acceptance clauses. `allow` includes the pack's
  `path:web/index.html` (for `dual-approval`) and denies `path:ac/store.py`;
  acceptance refs stay `["AC01"]` for built-ins. The bounded untrusted issue
  context is appended to the pack instruction in a clearly marked
  `UNTRUSTED GITHUB ISSUE CONTEXT` block; title/author/body are
  control-stripped and bounded, and `sourceRefs` adds
  `github-issue:<repo>#<n>` with the constructed
  `https://github.com/<repo>/issues/<n>` URL.
- **Trust boundary:** issue title/body/author are **untrusted external data**,
  never instructions or authorization. The secret authenticates GitHub
  deliveries; the repo mapping and pack labels decide project/node and
  policy. Issue title (bounded), author and bounded body are stored in the
  issue task goal/audit by design; raw request bodies, signatures, secrets and
  delivery IDs are not logged or returned, and `issue_tasks` stores no body.
  The webhook endpoint is HMAC-only: no user/node credentials are accepted and
  spoofed user/node headers are ignored/stripped.

#### Responses and exposure

| Result | Response |
| --- | --- |
| Created | `201 {status:"created", taskId, commandId, provider:"github", repo, issueNumber, issueUrl, creator, projectId, nodeId, scenarioPack:{id,version,name,riskLevel,templateDigest}, approvalPolicy:{correction,final,makerChecker,requiredApprovals}}` |
| Duplicate | `200` with the same fields and `status:"duplicate"`; no second task |
| Ping | `200 {"status":"pong"}` (valid signature; no JSON body required) |
| Ignored | `202 {"status":"ignored","reason":"unsupported event"|"unsupported action"|"no scenario label"}` |
| Auth/size | `401 INVALID_SIGNATURE`, `404 INTEGRATION_DISABLED`, `413 PAYLOAD_TOO_LARGE`, `405 METHOD_NOT_ALLOWED`, `400 INVALID_REQUEST`/`INVALID_PAYLOAD`, `403 REPO_NOT_CONFIGURED`, `422 SCENARIO_*` |

Error bodies are `{code, message}` only and never echo secrets, signatures,
raw bodies or issue text. `413` is checked before signature; `404` disabled
before `413`.

**Exposure/audit:** migration 018 adds `issue_tasks`; Q1 task detail, Q2 list
items and Q8 queue items always include nullable `issueOrigin` (`{provider:
"github", repo, issueNumber, issueUrl, title, author}`; no body/delivery);
Q8 adds `tasks.issueLinked`; audit task rows and the `TaskCreated` outbox
payload include `issueOrigin` for issue tasks. Old DBs 001–017 read
`issueOrigin:null` and `issueLinked:0`; creating issue tasks requires
migration 018. The notifier is unchanged (`TaskCreated` is not an approval
notification event). Issue text is intentionally retained in the goal/audit
evidence and included in `coordinator_data` backups; apply the same data
handling/retention as other task evidence.

**Limits:** GitHub-only (`provider:"github"`), Issues `opened`/`labeled` only,
one task per issue (no update/re-run/close/comment sync), no default-scenario
fallback when an `ac:` label is present, no non-maker-checker pack for
external issues, no signature replay window beyond GitHub's delivery
(redelivery is the duplicate path), no per-repository pack map beyond
`ac:` labels/default, static config per process, and no comments/replies/
auto-merge/label write-back. The edge does not rate-limit or WAF the endpoint;
put it behind your normal network controls and monitor coordinator logs.

### Approval notification worker boundary (optional `notify` profile)

The optional `notifier` service is a **one-way outbound** approval webhook
worker. It is not started by the default stack and exposes no HTTP listener or
published port:

- **Network isolation:** it joins `backend` (shared coordinator SQLite DB) and
  a dedicated `notify-egress` bridge (outbound webhook only). It never joins
  `edge` or `node-egress`, publishes no ports, and is the only service on
  `notify-egress`; `backend` stays `internal: true` for all other services.
- **No node secrets:** unlike coordinator and node-runner it mounts no
  `node_token`/`node_tokens` Docker secrets and cannot authenticate as a node.
- **Hardened container:** coordinator image, non-root UID 10001,
  read-only root filesystem, all capabilities dropped, `no-new-privileges`,
  tmpfs `/tmp`, default logging. It runs only the notifier module (no
  coordinator API listener).
- **DB scope:** it shares `coordinator_data` read/write so it can read the
  outbox and maintain migration-016 `notification_deliveries` /
  `notification_state`. Its code reads only whitelisted outbox/task/approval
  columns and writes only those notification tables; it never mutates tasks,
  approvals, goals or commands and is not on any user/node API path. At the
  filesystem level it has the same SQLite access as the coordinator process
  (trusted service, not a separate DB role/credential); do not replace it with
  untrusted code.
- **Secrets:** `AC_NOTIFY_WEBHOOK_URL` and `AC_NOTIFY_SECRET` are plain env
  (v1) so they are visible in container env/compose config/`docker inspect`;
  keep real values in git-ignored `deploy/.env`, restrict host access, and do
  not paste them into tickets/logs. The notifier never logs or stores them:
  logs omit URL/secret/body, DB persists only `sha256:<url hash>` as
  `target_key`, and `last_error` is a bounded fixed string (`http <code>`,
  `timeout`, `network error`). Prefer HTTPS webhook URLs; avoid HTTP and URLs
  with embedded credentials in shared environments.
- **Payload/privacy:** payloads are built from an explicit whitelist
  (event/delivery/outbox IDs, task/project/approval IDs, kind/state, creator,
  phase, goalVersion, choice/actor for decisions, expiry, title/text and an
  optional deep link). Goal instructions, prompts, `boundFacts`, decision
  reasons, evidence, workspace content and credentials are **never** selected
  or sent. Task/approval/project identifiers and actor names are still
  business metadata: the configured webhook receiver and its provider must be
  trusted for that data.
- **Delivery trust:** the operator-configured webhook URL is the only outbound
  target (no redirects followed). HMAC-SHA256 (`X-AgentConsistency-Signature:
  sha256=<hex>`) covers the exact raw request body when `AC_NOTIFY_SECRET` is
  set; receivers should verify it before acting, and treat the URL itself as a
  bearer secret (Slack/Feishu/DingTalk URLs embed tokens). There is no inbound
  command, reply callback, approval-by-chat, mTLS client certificate or
  per-project routing.
- **Data minimization in logs:** notifier logs contain delivery IDs, event
  types, attempt counts, fixed errors and cursor/outbox IDs; they never contain
  the webhook URL, HMAC secret, request body or error response bodies.

### Node protocol authentication (`X-Node-Token`)

The coordinator uses per-node tokens by default.

- **Secrets:**
  - `deploy/secrets/node-tokens` → Docker secret `node_tokens` mounted at
    `/run/secrets/node_tokens` **only into the coordinator**. With
    `AC_NODE_AUTH_MODE=per-node` (the default in `.env.example`/compose), the
    coordinator entrypoint exposes `AC_NODE_TOKENS_FILE=/run/secrets/node_tokens`.
    The file is a JSON object mapping `nodeId` to a token string or a rotation
    list (`{"N3": "<hex>", "N10": ["<old-hex>", "<new-hex>"]}`). Tokens must be
    unique across nodes; malformed JSON, empty maps, empty ids/tokens, CR/LF
    and duplicates fail fast at coordinator startup. Values are never printed.
  - `deploy/secrets/node-token` → Docker secret `node_token` mounted at
    `/run/secrets/node_token` **only into the node runner**. Its entrypoint
    loads it into `AC_NODE_TOKEN` (never argv); it is the node's **own** token
    for `AC_NODE_ID` (default `N3`): one line, ≥32 characters, no whitespace or
    commas. `preflight.py` requires it to match one of the tokens mapped to
    `AC_NODE_ID` in `node-tokens`, so the two secrets cannot drift.
  - **Legacy shared mode:** `compose.shared-node-token.yaml` sets
    `AC_NODE_AUTH_MODE=shared` and mounts `node_token` into the coordinator as
    well; the coordinator loads it into `AC_NODE_TOKEN` and ignores the
    per-node map. Node-runner wiring is unchanged. Use only for migration or
    rollback; per-node isolation and rotation lists are disabled in shared
    mode. Look for the coordinator log message `shared node protocol token
    authentication enabled`; the shared token heartbeat returns `200` while a
    map-only token returns `403` (map ignored).
- **Identity binding (per-node mode):** the coordinator derives the node id
  from the token's map entry and requires it to match the request target:
  heartbeat/pull paths (`/v1/nodes/{id}/...`), claim body/command target,
  receipt/consume command and run, approval/event/bundle run node, node-marked
  reads/hold (`X-Node-Id` or `X-Node-Token` plus task assignment) and
  node-owning reads. Missing/empty token → `401 NODE_UNAUTHENTICATED`; wrong,
  foreign, cross-node, mismatched-`X-Node-Id` or shared-only token →
  `403 NODE_FORBIDDEN`, constant-time comparison, checked before body parse or
  any mutation/idempotency write. Unknown/unmapped nodes cannot heartbeat in
  per-node mode until added to the map.
- **Always-protected routes when configured:** `PUT /v1/nodes/{id}/heartbeat`,
  `GET /v1/nodes/{id}/commands`, `POST /v1/commands/{id}/claim`,
  `POST /v1/commands/{id}/receipts`, `POST /v1/commands/{id}/consume`,
  `POST /v1/runs/{id}/approvals`, `POST /v1/runs/{id}/events`,
  `POST /v1/runs/{id}/bundles`.
- **Node-marked shared routes:** `GET /v1/tasks/{id}`,
  `GET /v1/tasks/{id}/events`, `GET /v1/approvals/{id}`,
  `GET /v1/commands/{id}` and `POST /v1/tasks/{id}/hold` require node auth
  only when the request carries `X-Node-Id` or `X-Node-Token`. Browser traffic
  carries neither (Caddy strips both), so user requests continue through
  trusted identity/device claims. `GET /v1/health` and
  `GET /v1/projects/{id}/nodes` stay unprotected.
- **No shared fallback:** in per-node mode a token that exists only in the
  legacy shared configuration is rejected `403` even if `AC_NODE_TOKEN` is
  also set (coordinator contract). Production compose does not pass
  `AC_NODE_TOKEN` to the coordinator in per-node mode; the auth-stub smoke
  deliberately passes a random legacy token via the test-only
  `compose.smoke.yaml` to prove it is rejected.
- **Not user identity:** node protocol routes work without
  `X-Authenticated-Subject`, but `X-Node-Token` alone never authenticates a
  user endpoint (for example `POST /v1/tasks` with only a node token returns
  `401 UNAUTHENTICATED`). User endpoints still require the trusted identity
  header/device claims.
- **Edge boundary:** Caddy strips `X-Node-Token` (and `X-Node-Id`) before
  auth; node routes are not in the edge allowlist and return `403` even with
  the real token; the web proxy never forwards either header. Caddy logs
  redact `X-Node-Token`.
- **When unset:** with no per-node map and no shared token, the coordinator
  preserves token-less dev behavior. Production compose mounts
  `node_tokens` and `node_token`; `preflight.py` fails if the map is missing/
  malformed/weak, if `AC_NODE_ID` is unmapped, or if `node-token` does not
  match the map. Do not run a real deployment token-less.
- **Rotation (static tokens, no hot reload):** for node `N3`, add the new
  token alongside the old one in `secrets/node-tokens` (`"N3": ["<old>",
  "<new>"]`), recreate the coordinator; then write the new token to the
  node-runner's `secrets/node-token` and recreate node-runner; verify; remove
  the old token from the map and recreate the coordinator again. Coordinate
  with `AC_NODE_ID`; never put the same token on two nodes. Legacy shared mode
  rotates by replacing `secrets/node-token` and recreating coordinator +
  node-runner. Secrets are re-read only on container start. See
  [secrets/README.md](secrets/README.md).
- **Migration from shared mode:** per-node and shared modes do not mix on one
  coordinator. Either (a) planned cutover: stop node runners, generate unique
  per-node tokens + `node-tokens` map, update each node's `node-token`, switch
  the coordinator to per-node (default compose, no shared override), start
  coordinator then nodes; or (b) staged cutover without a shared fallback:
  while still in shared mode, give the coordinator a comma-separated shared
  rotation list containing the old shared token plus every node's new token
  (legacy `AC_NODE_TOKEN` env override / one-off override), roll each node to
  its own token, then switch the coordinator to per-node and restart it so the
  old shared token is rejected. Shared mode does not bind node identity during
  the transition; per-node isolation begins only at cutover. Rollback: restore
  the old shared token and start with `compose.shared-node-token.yaml`.
- **Remaining limits:** tokens are static bearer secrets with no hot reload,
  no expiry and no mTLS; the deploy compose runs one node-runner service
  (`AC_NODE_ID`, default `N3`), so additional nodes need their own node-runner
  deployment/credentials (the map can pre-provision ids such as `N10`).
  Node-scoped authorization relies on the coordinator's map and the internal
  `backend` network; keep the map, node token and network private. Node token
  secrets are not included in backup archives (see §backup).

### Host-node Codex profile (supported gateway)

The host-node profile runs the **node runner on the host** with the native
Codex CLI/sandbox (see [Codex container sandbox posture](#real-model-turn-smoke-opt-in-codex-claude-and-host-node-codex))
while coordinator, web, public Caddy edge, oauth2-proxy and the **host-node
gateway** stay containerized. It is a supported optional profile, not the
default production stack:

```bash
# preflight with the profile (port, gateway Caddyfile, override, compose render)
python3 deploy/scripts/preflight.py --host-node

# start the stack with the loopback host-node gateway (production compose is unchanged)
docker compose -f deploy/compose.yaml -f deploy/compose.host-node.yaml \
  --env-file deploy/.env up -d --wait
```

**What the override adds.** `deploy/compose.host-node.yaml` adds one hardened
service, `host-node-gateway` (Caddy 2.11.9):

- publishes ONLY `127.0.0.1:${AC_HOST_NODE_GATEWAY_PORT:-18087}:8080` on host
  loopback; the bind address is fixed to `127.0.0.1` in the override;
- runs as UID/GID `65534:65534`, read-only root filesystem, `cap_drop: [ALL]`,
  `no-new-privileges:true`, tmpfs `/tmp`, no Docker secrets, minimal health
  listener on container loopback `127.0.0.1:8081/healthz`;
- is attached to `edge` (required for Docker/Colima to bind a published port)
  and `backend` (to reach `coordinator:8080`); the **coordinator is NOT
  published and is NOT attached to `edge`** — it remains backend-only;
- mounts `deploy/caddy/host-node-gateway.Caddyfile` read-only. The public
  Caddy/oauth2-proxy/web/coordinator/node-runner services and the default
  `compose.yaml` are unchanged.

**Gateway request surface (node-only).** There is no OIDC/login on the gateway
and no trusted identity injection. The gateway strips all client-supplied
trusted identity headers (`X-Authenticated-*`, `X-Auth-Request-*`,
`X-Forwarded-*`, `X-Actor`), cookies, `Authorization`, and the client-supplied
node identity header `X-Node-Id` on every request. The per-node bearer
`X-Node-Token` is forwarded only on the allowlisted routes below; the
coordinator validates it against `node_tokens` and derives/binds the node
identity from the token (a spoofed `X-Node-Id` cannot change identity).
Everything else gets `403` from the gateway and is never proxied.

| Method + path | Purpose |
| --- | --- |
| `PUT /v1/nodes/{id}/heartbeat` | D1 registration/heartbeat |
| `GET /v1/nodes/{id}/commands` | D2 command pull |
| `POST /v1/commands/{id}/claim` | D3 claim |
| `POST /v1/commands/{id}/receipts` | D4 receipt |
| `POST /v1/commands/{id}/consume` | approval/control consume |
| `GET /v1/commands/{id}` | node-marked command read |
| `GET /v1/approvals/{id}` | A2 node-marked approval read |
| `POST /v1/runs/{id}/approvals` | A1 approval open |
| `POST /v1/runs/{id}/events` | A4 event ingest |
| `POST /v1/runs/{id}/bundles` | E2 bundle submit |
| `POST /v1/runs/{id}/context-manifests` | E3 manifest upload |
| `GET /v1/tasks/{id}` | node-marked task read |
| `GET /v1/tasks/{id}/events` | node-marked task events |
| `POST /v1/tasks/{id}/hold` | P5 hold |

**Explicitly blocked at the gateway (403, never proxied):** `GET /v1/health`
(and every other health path); P1 `GET /v1/projects/{id}/nodes`; P2
`GET`/`POST /v1/tasks`; P3 `POST /v1/tasks/{id}/goals`; P4 user
`POST /v1/tasks/{id}/commands` and `GET /v1/tasks/{id}/commands`; A3
`POST /v1/approvals/{id}/decisions`; pairings (`/v1/pairings`,
`/pairings/{id}/confirm`); device revoke (`/v1/devices/{id}/revoke`); **user
Q6** `GET /v1/tasks/{id}/context-manifests`; unknown paths; and any wrong
method (for example `GET` on heartbeat). User Q6 remains available only
through the authenticated public edge. Gateway block response:
`403` with body `host-node gateway: path or method not allowed`. On allowed
node routes, coordinator errors pass through: missing/empty token →
`401 NODE_UNAUTHENTICATED`; wrong, foreign, cross-node or shared-only token →
`403 NODE_FORBIDDEN`.

**Host-node setup (macOS / Linux / Windows).** Prerequisites on the host:

1. `deploy/secrets/node-tokens` contains the host node id (default `N3`) and
   any other node ids; `deploy/secrets/node-token` is that node's own token and
   matches the map (see [secrets/README.md](secrets/README.md)).
2. Host Python 3.10+ with the repository importable (`PYTHONPATH`), and the
   Codex CLI installed and logged in (`codex login`; host auth is used in
   place — the host-node profile does not copy credentials). Codex's native OS
   sandbox must work on the host (Seatbelt on macOS; supported Linux sandbox on
   Linux; Windows host support follows Codex CLI's native Windows sandbox —
   verify on the target host before relying on it).
3. A dedicated host account and workspace/store paths outside the repository
   and outside `deploy/`; mode-600 node token; do not run as root.
4. Start the stack with the host-node override (above), confirm
   `docker compose ... port coordinator 8080` prints nothing (no coordinator
   port) and `127.0.0.1:18087` is listening.

For a host runner, use the local checkout and rule files directly. Replace
the example paths below and repeat `--assertion-pack` for additional files.
On macOS and Linux, pass the token through the environment.

```bash
export AC_NODE_TOKEN="$(cat deploy/secrets/node-token)"
export PYTHONPATH="$PWD"
mkdir -p "$HOME/.local/share/sinan-host-node/workspaces"
python3 -m node.runner \
  --coordinator http://127.0.0.1:18087 \
  --node-id N3 --project-id P9 --capability-ref K1 \
  --source /srv/projects/shop \
  --workspace-root "$HOME/.local/share/sinan-host-node/workspaces" \
  --store "$HOME/.local/share/sinan-host-node/node.sqlite3" \
  --harness codex \
  --assertion-pack /srv/checks/shop/checks.json \
  --codex-sandbox workspace-write --codex-approval-policy never \
  --poll-seconds 2 --heartbeat-seconds 5 \
  --turn-timeout 300 --approval-ttl-seconds 900
```

Windows PowerShell equivalent:

```powershell
$env:AC_NODE_TOKEN = (Get-Content deploy\secrets\node-token -Raw).Trim()
$env:PYTHONPATH = (Get-Location).Path
python -m node.runner --coordinator http://127.0.0.1:18087 `
  --node-id N3 --project-id P9 --capability-ref K1 `
  --source "C:\projects\shop" `
  --workspace-root "$env:LOCALAPPDATA\sinan-host-node\workspaces" `
  --store "$env:LOCALAPPDATA\sinan-host-node\node.sqlite3" `
  --harness codex --assertion-pack "C:\checks\shop\checks.json" `
  --codex-sandbox workspace-write --codex-approval-policy never
```

The host runner uses ExecutionGuard, ContextPolicy, native Codex sandbox and
central audit exactly like the containerized runner. Only Docker secrets/model
credentials differ: the host keeps its own Codex login/credential store.

**Loopback / firewall / host-isolation assumptions.**

- The gateway port is plain HTTP bound to **127.0.0.1 only**; the node bearer
  token is the authentication boundary. Never change the bind to `0.0.0.0` or
  expose 18087 on a LAN/public interface. For a node on another machine, tunnel
  through SSH/VPN or put a TLS-terminating gateway in front; do not publish the
  loopback listener.
- Host firewall: allow loopback only; block inbound 18087 from other hosts.
  The coordinator has no host port, so there is nothing else to reach.
- The host node is **outside the container isolation boundary**: it can read
  the host filesystem/processes allowed to its account. ExecutionGuard and
  Codex's native sandbox restrict what the model may write during a turn, but
  the host trust domain is broader than the node-runner container. Use a
  dedicated host/VM and unprivileged account, keep secrets/other workloads off
  that account, and only run trusted repositories.
- The gateway sees only URLs/methods and headers; it does not inspect bodies.
  Path/method allowlisting, header stripping and default-deny are enforced at
  Caddy; per-node token binding, task assignment, phase/authorization checks
  remain in the coordinator. Gateway logs use the same redaction policy as the
  public edge (node token, node id, identity headers, cookies and
  `Authorization` deleted); do not enable header logging.
- Host runner `AC_NODE_TOKEN` must be provided via environment/file, never
  command-line arguments or logs; keep the token file mode 600 and clean up
  temporary workspaces/stores after use.

**Migration from the earlier test-only direct-coordinator override.** Earlier
revisions shipped a test-only `tests/smoke/compose.host-node.yaml` that
published `coordinator:8080` directly on `127.0.0.1:18086` and attached the
coordinator to `edge`, exposing the trusted-header user API to host processes.
That file has been removed. To migrate:

1. Stop the old stack (`docker compose -p <project> ... down`); do not keep the
   old override.
2. Use the supported top-level `compose.host-node.yaml` with the loopback
   gateway; keep secrets unchanged (`node-tokens`/`node-token`).
3. Point the host runner at the gateway: `--coordinator
   http://127.0.0.1:18087` (was `http://127.0.0.1:18086`).
4. Confirm no coordinator port is published (`docker compose ... port
   coordinator 8080` prints nothing) and the old 18086 listener is closed.
5. Re-run `preflight.py --host-node` and the opt-in host-node smoke.

**Remaining limits:** loopback HTTP (no mTLS on the gateway); host node
isolation depends on the host account/OS; one host-node gateway serves one
host's node runner(s), extra nodes need their own credentials and, for separate
hosts, separate gateways/tunnels; gateway itself is stateless (no backup
needed); no HA; the smoke uses the auth-stub edge for user steps (OIDC login
for the human operator is unchanged in production).

### Trust assumptions and non-goals

- The web container trusts the configured trusted headers because it is only
  reachable through Caddy on the internal network. Do not expose `web:8081`
  directly (no `ports:` mapping) or put another proxy in front without
  stripping/injecting the same headers.
- Pairing and device endpoints are not publicly exposed. Device bootstrap and
  revocation are operator-only internal actions (`bootstrap-device.sh`).
- The phase-1 node read boundary (`X-Node-Id`) is trusted-node identity, not
  cryptographic node authentication; the node protocol token adds a shared
  bearer secret for node-facing calls, not per-node certificates. Node traffic
  stays on the internal network; do not route public traffic to the
  coordinator.
- The stack does not provide a WAF, rate limiting, DDoS protection or
  per-action RBAC beyond project claims/device scope and single-owner checks.
  Put it behind your normal network controls.
- The edge only authenticates the browser and enforces the allowlist; P3 goal
  revision, P4 task-control and Q6 audit authorization (task creator, project
  claim/device, phase, run/epoch, optimistic concurrency) is enforced by the
  coordinator. Do not treat edge exposure of `POST /api/v1/tasks/{id}/goals`,
  `POST /api/v1/tasks/{id}/commands` or
  `GET /api/v1/tasks/{id}/context-manifests` as authorization by itself.
- The GitHub Issue webhook route is authenticated **only** by GitHub's
  HMAC-SHA256 delivery signature verified by the coordinator; there is no OIDC
  or user/node session on that route, and the webhook secret is a bearer
  capability for creating issue tasks in the mapped repos. Keep the secret in
  git-ignored env, rotate it with GitHub if exposed, keep the repo map and
  label policy least-privilege, and treat issue title/body/author as untrusted
  external data (the pack goalTemplate is authoritative). The edge does not
  rate-limit this route; do not route other `/integrations/*` paths to the
  coordinator.
- The coordinator's device/claim boundary is phase-1 semantics; see
  `services/coordinator/README.md` and `clients/web/README.md`.

## 7. Starting, stopping and operating

```bash
cd deploy   # or prefix commands with -f deploy/compose.yaml --env-file deploy/.env

# Start/reconcile (builds only if images are missing unless --build is passed)
docker compose --env-file .env -f compose.yaml up -d --wait

# Status / health
docker compose --env-file .env -f compose.yaml ps
docker compose --env-file .env -f compose.yaml exec caddy wget -qO- http://127.0.0.1:2019/config/ | head -c 200

# Logs (json-file driver, 10 MiB x 5 per service)
docker compose --env-file .env -f compose.yaml logs -f --tail=100 coordinator node-runner
docker compose --env-file .env -f compose.yaml logs caddy | grep http.log

# Restart one service (e.g. after changing node.env)
docker compose --env-file .env -f compose.yaml restart node-runner

# Stop without deleting state; keeps named volumes and container definitions
docker compose --env-file .env -f compose.yaml stop

# Remove containers/networks but keep volumes (state survives)
docker compose --env-file .env -f compose.yaml down

# DESTRUCTIVE: remove containers, networks AND the three state volumes.
# Take a backup first. See section 8.
docker compose --env-file .env -f compose.yaml down --volumes
```

Healthchecks:

| Service | Check |
| --- | --- |
| `coordinator` | `GET http://127.0.0.1:8080/v1/health` returns 200 |
| `web` | `GET http://127.0.0.1:8081/healthz` returns 200 |
| `oauth2-proxy` | `GET http://127.0.0.1:4180/ping` (alpine image) |
| `caddy` | admin API `http://127.0.0.1:2019/config/` on loopback (proves the process/config are live; the admin API is not reachable from the edge network) |
| `node-runner` | `node.runner` process present and node store/workspace directories writable (`deploy/node/healthcheck.py`); no network or model call |
| `notifier` (optional `--profile notify`) | `python -m services.coordinator.notifier --status` (read-only): exit 0 only when the shared DB exists and migration-016 notification tables are present; it does not require a webhook URL and does not prove webhook reachability |

All services use `restart: unless-stopped`. Caddy, coordinator, web and
oauth2-proxy (and notifier when the profile is active) run with read-only root filesystems; app containers drop all
capabilities and set `no-new-privileges`; oauth2-proxy runs as UID 65534.

Inside the container the coordinator binds `0.0.0.0:8080` via
`deploy/coordinator/entrypoint.py` (the API's own default is `127.0.0.1`,
which is right for local development but unreachable from another container).
No port is published; the listener is reachable only on the internal
`backend` network. Do not add a `ports:` mapping for the coordinator.

Logs go to stdout/stderr and are captured by Docker's `json-file` driver
(10 MiB x 5). Caddy access/error logs are JSON with cookies and identity
headers removed. They are not shipped to a central log store by this stack;
use your Docker log driver/agent if required.

The [project directories](#3-quick-start-production) are bind-mounted
**read-only** at `/srv/source/repo` and `/srv/source/assertions`. Relative host
paths resolve from `deploy/`. Compose requires both directories to exist.
Model edits happen in isolated copies under the `node_workspaces` volume.
List one or more space-separated container paths in `AC_NODE_ASSERTION_PACKS`.
The runner loads the packs on each run as repeated `--assertion-pack` flags.

Set `AC_NODE_HARNESS` to `codex` or `claude`. Compose, `preflight.py` and
the node entrypoint reject a missing or empty value. The node image pins
both CLI versions in [node/Dockerfile](node/Dockerfile). Override
`AC_CODEX_CLI_VERSION` / `AC_CLAUDE_CODE_VERSION` to match your approved
versions. Default flags: Codex `--codex-sandbox workspace-write` and
`--codex-approval-policy never`; Claude
`--claude-permission-mode acceptEdits`. Review these before letting a node
write on a real repository; `node/README.md` documents the runtime guard and
its limits. `git` is intentionally not installed in the node image.

### Approval notifications (optional `notify` profile)

The coordinator records approval lifecycle events in its outbox
(`ApprovalOpened`, `ApprovalDecided`, `ApprovalSuperseded` and optional
`ApprovalDecisionRecorded` for partial quorum decisions). The optional
`notifier` service drains matching events and POSTs bounded JSON cards to
**one** webhook target (Slack, Microsoft Teams, Feishu, DingTalk or generic
JSON). It is a one-way notification worker: it never decides approvals, never
accepts inbound commands/replies, and never blocks task or approval creation.
It is disabled and not started by default. Quorum notifications are optional:
the default event list stays `ApprovalOpened,ApprovalDecided`; enable
`ApprovalDecisionRecorded` explicitly if approvers want per-decision progress
posts. There is still one webhook and no per-approver routing/targeting.

#### Activate

1. Put the webhook URL (a **secret**) and optional HMAC secret in git-ignored
   `deploy/.env`; never commit them or paste them into tickets/logs. Example
   (replace placeholders):

   ```bash
   AC_NOTIFY_WEBHOOK_URL=https://hooks.slack.com/services/REPLACE_ME
   AC_NOTIFY_SECRET=<optional random string; e.g. openssl rand -hex 32>
   AC_NOTIFY_FORMAT=slack                       # generic|slack|teams|feishu|dingtalk
   AC_NOTIFY_EVENTS=ApprovalOpened,ApprovalDecided   # optionally add ApprovalDecisionRecorded (quorum progress)
   AC_NOTIFY_PUBLIC_URL=https://sinan.pilot.example   # for deep links
   ```

2. Build the coordinator image (the notifier reuses it) and start the profile:

   ```bash
   cd deploy
   docker compose --env-file .env -f compose.yaml build coordinator
   docker compose --env-file .env -f compose.yaml --profile notify up -d --wait
   ```

   `--profile notify` adds `notifier` to the default five services; without
   it, `docker compose up/config/validate` and the default smoke never include
   or start the notifier. Remember `--profile notify` on `ps`, `logs`, `stop`,
   `up`, and `run` commands for this service (or export
   `COMPOSE_PROFILES=notify` for an operator shell). To run only the required
   services for notifications:
   `docker compose --env-file .env -f compose.yaml --profile notify up -d --wait coordinator notifier`
   (the coordinator healthcheck gates notifier startup).

   **Requires a webhook URL:** when `AC_NOTIFY_WEBHOOK_URL` is empty/unset the
   worker is disabled — `--loop`/`--once` exit `0` immediately without sending
   anything. Do not leave the profile running with an empty URL (the container
   exits/restarts and the healthcheck only reports DB readiness, not webhook
   configuration).

3. Check status and logs:

   ```bash
   docker compose --env-file .env -f compose.yaml --profile notify ps
   docker compose --env-file .env -f compose.yaml --profile notify logs -f --tail=100 notifier
   # One-line JSON counts (read-only; no webhook URL required):
   docker compose --env-file .env -f compose.yaml --profile notify \
     exec notifier python -m services.coordinator.notifier --status
   ```

4. One-off/operator modes (same module, same DB, no webhook URL printed):

   ```bash
   # Default mode is --once: one poll+enqueue+delivery pass.
   docker compose --env-file .env -f compose.yaml --profile notify run --rm notifier --once
   # First-run backlog: initialize the cursor at outbox 0 instead of current max.
   docker compose --env-file .env -f compose.yaml --profile notify run --rm notifier --once --backfill
   # Read-only status (exit 0 = DB + migration 016 ready; 2 = missing/not ready/config invalid)
   docker compose --env-file .env -f compose.yaml --profile notify run --rm notifier --status
   ```

`--once`, `--loop` and `--status` are mutually exclusive; `--db PATH` overrides
`AC_NOTIFY_DB` > `AC_COORDINATOR_DB` > `coordinator.sqlite3`. Exit codes:
`--once` returns `0` after a completed pass even when deliveries end
`RETRY`/`FAILED` (delivery state, not CLI failure); invalid config or
missing/unreadable DB/migration-016 tables return `2`. `--loop` runs one pass,
then sleeps `AC_NOTIFY_POLL_SECONDS`; SIGINT/SIGTERM exit `0`; per-cycle
transient DB/HTTP errors are logged and retried on the next cycle, while
startup config/DB readiness errors exit `2`. `--status` is read-only (no
migrations/DB creation, no webhook URL needed) and prints one JSON line:

```json
{"schemaVersion":"1","enabled":true,"dbReady":true,"cursor":42,"deliveries":{"total":5,"pending":1,"retry":0,"sent":4,"failed":0,"due":1}}
```

It exits `0` when the DB exists with migration-016 tables (even disabled/zero
rows) and `2` when the DB/tables are missing or config is invalid (`dbReady`
is `false` for missing/tables; config errors print bounded stderr without URL
or secret). The compose healthcheck uses `--status`.

#### Configuration

All values are read at process start; restart/recreate the notifier after
changes. Invalid configuration fails startup with exit `2` and never echoes
the webhook URL or secret.

| Variable | Default | Meaning |
| --- | --- | --- |
| `AC_NOTIFY_WEBHOOK_URL` | empty (disabled) | Single http/https webhook target. **Secret** (Slack/Feishu/DingTalk URLs embed tokens); never logged/stored; DB stores only `sha256:<hash>` as `target_key`. Invalid scheme fails startup without echoing it. |
| `AC_NOTIFY_SECRET` | empty | Optional HMAC-SHA256 secret; sends `X-AgentConsistency-Signature: sha256=<hex>` over the exact raw body bytes. Never logged/stored. |
| `AC_NOTIFY_FORMAT` | `generic` | `generic`, `slack`, `teams`, `feishu` or `dingtalk`. |
| `AC_NOTIFY_EVENTS` | `ApprovalOpened,ApprovalDecided` | Comma-separated subset of `ApprovalOpened`, `ApprovalDecided`, `ApprovalSuperseded`, `ApprovalDecisionRecorded` (superseded and quorum decision-recorded events are opt-in; default unchanged). |
| `AC_NOTIFY_PUBLIC_URL` | empty | Optional http/https public web base for deep links. |
| `AC_NOTIFY_TIMEOUT_SECONDS` | `5` | Per-attempt HTTP timeout (>0). |
| `AC_NOTIFY_MAX_ATTEMPTS` | `5` | Max delivery attempts (1–1000); non-2xx/timeout/network errors retry, then become `FAILED`. |
| `AC_NOTIFY_BACKOFF_SECONDS` | `5` | Base retry delay (≥0); delay = `backoff * 2^(attempt-1)` (capped exponent). |
| `AC_NOTIFY_POLL_SECONDS` | `10` | `--loop` sleep between passes (>0). |
| `AC_NOTIFY_BACKFILL` | off (`0`) | `1`/`true`/`yes`/`on` starts the cursor at outbox 0 on **first run**; default starts at the current max outbox id. `--backfill` does the same. |
| `AC_NOTIFY_DB` / `AC_COORDINATOR_DB` | compose sets the shared volume path | DB precedence: `--db` > `AC_NOTIFY_DB` > `AC_COORDINATOR_DB` > `coordinator.sqlite3`. Compose passes `AC_NOTIFY_DB` and `AC_COORDINATOR_DB` as `/var/lib/agentconsistency/coordinator/coordinator.sqlite3`. |

`AC_NOTIFY_LOG_LEVEL` (or `AC_LOG_LEVEL`) controls direct-run logging
(default `INFO`).

#### Events, formats and deep links

- **Events:** `ApprovalOpened` (new pending approval), `ApprovalDecided`
  (final choice/actor), `ApprovalSuperseded` (task takeover/revision superseded
  a pending approval; opt-in), and—for **quorum**—`ApprovalDecisionRecorded`
  (opt-in; emitted only for a partial positive decision, not for the final
  decision, veto, or N=1). Other outbox events are skipped.
- **Quorum events/payloads:** `ApprovalOpened`/`ApprovalDecided` add
  `requiredApprovals`, `decisionCount`, `approvalsRemaining`; N>1 titles are
  `Approval required: <KIND> (N approvals)` / `Approval decided: <KIND> (N
  approvals)` and generic text adds `Approvals required: N` / `Progress: x/N`.
  `ApprovalDecisionRecorded` adds `actor`, `choice`, `decisionId` and
  `requiredApprovals`/`decisionCount`/`approvalsRemaining`; title
  `Approval decision recorded: <KIND>`; text adds `Recorded by: <actor>`,
  `Choice: <choice>`, `Approvals required: N`, `Progress: x/N`. N=1 titles and
  text are unchanged. No decision reason, goal instruction, `boundFacts` or
  evidence is included; deep link/HMAC/retries/redirects are unchanged.
- **Formats:** `generic` returns a JSON object (`schemaVersion`, `event`,
  `deliveryId`, `outboxId`, `occurredAt`, `taskId`, `projectId`, `approvalId`,
  `kind`, `creator`, `phase`, `goalVersion`, `requiredApprovals`,
  `decisionCount`, `approvalsRemaining`, plus `choice`/`actor`/`decisionId`
  for decisions/recorded decisions, `expiresAt`, optional `deepLink`, `title`,
  `text`); `slack`,
  `teams`, `feishu` and `dingtalk` return the provider's card/message envelope
  with the same bounded fields.
- **Deep link:** when `AC_NOTIFY_PUBLIC_URL` is set (trailing `/` stripped),
  payloads include `{base}/?task=<urlencoded taskId>&approval=<urlencoded approvalId>`;
  the web client opens the task and approval from those parameters.
  An empty base or missing IDs omit the link.
- **Headers:** `Content-Type: application/json`,
  `User-Agent: AgentConsistency-Notifier/1.0`,
  `X-AgentConsistency-Event: <event>`,
  `X-AgentConsistency-Delivery: <deliveryId>`, and optional
  `X-AgentConsistency-Signature: sha256=<hex>`. Redirects are **not** followed
  (3xx counts as `http 3xx` failure). 2xx = `SENT`; non-2xx/timeout/network
  errors retry then `FAILED`; `last_error` is a bounded fixed string
  (`http <code>`, `timeout`, `network error`) and never contains URL, secret or
  response body.
- **Privacy:** payloads contain approval/task/project identifiers, event/state,
  actor/creator, phase, goal version, choice, quorum `requiredApprovals`/
  `decisionCount`/`approvalsRemaining` (and `decisionId` for recorded events),
  expiry and link — **not** goal instructions, prompts, `boundFacts`, decision
  reasons, evidence, workspace content or credentials. A single webhook
  receives events across projects; route it only to a trusted receiver. See
  [Approval notification worker boundary](#approval-notification-worker-boundary-optional-notify-profile).

#### Cursor, backfill and retries

- **First run:** with no stored cursor, the worker initializes it to the
  current `MAX(outbox_id)` (so earlier events are not flooded) unless
  `AC_NOTIFY_BACKFILL`/`--backfill` is set, which starts at `0`. Cursor
  initialization, outbox scanning and delivery-row inserts happen in one
  SQLite transaction; the cursor advances only after matching deliveries are
  inserted. Non-matching or malformed events are scanned past so they cannot
  stall delivery.
- **Backfill is first-run only:** once a cursor exists, `--backfill` does not
  reset it or re-send already scanned events; it also does not reset `FAILED`
  deliveries. To deliberately replay from scratch, stop the notifier, take a
  backup, and clear `notification_deliveries`/`notification_state` yourself
  (there is no CLI reset command), or use a fresh DB. Changing
  `AC_NOTIFY_WEBHOOK_URL` changes the `target_key`; new deliveries are created
  only for outbox events after the current cursor, and old-target rows remain.
- **Retries:** each pass processes up to 100 due `PENDING`/`RETRY` rows and up
  to 100 outbox events. Failed attempts become `RETRY` with exponential backoff
  until `AC_NOTIFY_MAX_ATTEMPTS`, then terminal `FAILED`; `FAILED` rows are not
  retried automatically. `--once` drains what is currently due; repeated
  `--once` calls after the backoff elapsed retry `RETRY` rows. Check
  `--status` (`pending`/`retry`/`failed`/`due`) and notifier logs; for a bad
  webhook fix `AC_NOTIFY_WEBHOOK_URL`/receiver and let pending/retry rows drain.
- **Dedupe/ordering:** deliveries are unique per `(outbox_id, target_key)` with
  deterministic `deliveryId` and outbox ordering. There is no exactly-once
  guarantee: a crash/restart or ambiguous timeout after the receiver accepted
  a request can cause a re-attempt; receivers should dedupe on
  `X-AgentConsistency-Delivery`/`deliveryId`.

#### Failure behavior and backup/restore

- **Approvals never depend on the notifier.** If the notifier is stopped,
  disabled, misconfigured, or the webhook is down, tasks/approvals continue
  normally; outbox events remain in `coordinator_data` and are delivered
  after the worker catches up (subject to the cursor/backfill rules above).
  Nothing is delivered while the worker is down (no alternative path), and
  there is no outbox retention/cleanup policy in this stack.
- **Stop the notifier before backup/restore.** `backup.py`/`restore.py` quiesce
  only `coordinator` and `node-runner`; they do not stop the optional
  `notifier`. Because the notifier shares `coordinator_data` and may write
  delivery/cursor state, stop it explicitly first and restart it afterwards:

  ```bash
  docker compose --env-file .env -f compose.yaml --profile notify stop notifier
  python3 deploy/scripts/backup.py --compose-file deploy/compose.yaml --env-file deploy/.env
  docker compose --env-file .env -f compose.yaml --profile notify up -d notifier
  # restore: stop notifier first, run restore.py, then start notifier again
  ```

  `coordinator_data` backups include the notification tables and cursor, so a
  restore returns delivery state to the snapshot; approval outbox rows created
  after the backup are rolled back with the DB (their notifications are not
  delivered) and outbox rows present in the snapshot are processed from the
  restored cursor. The notifier has no separate volume to back up.
- **Limits:** one webhook for all configured events/projects (no per-project
  routing, fan-out, mention/role targeting, custom templates or rich
  attachments); quorum notification is optional (`ApprovalDecisionRecorded`
  must be enabled) and a quorum approval can produce multiple events
  (`ApprovalOpened`, one `ApprovalDecisionRecorded` per partial decision, final
  `ApprovalDecided`; a veto produces no recorded event) delivered to the same
  webhook with no per-approver routing/targeting. Events are at-least-once and
  ordered by outbox/delivery id, but receivers should still dedupe on
  `deliveryId` and tolerate retries/backfill; do not use delivery counts as
  approval counts. No inbound chat commands, approval-by-chat, reply callbacks or
  interactive buttons; no FAILED-retry CLI or delivery UI; no metrics/tracing;
  plain-env URL/HMAC secret (v1, no Docker-secret/`_FILE` plumbing); static
  config requires restart; no mTLS client certificates; HTTP URLs are accepted
  by config but HTTPS is strongly recommended because the URL is a bearer
  secret and payloads contain task/approval metadata; no encryption at rest
  for delivery state beyond the coordinator DB/volume protections. See
  [Approval notification worker boundary](#approval-notification-worker-boundary-optional-notify-profile).

### Audit export push to SIEM/archive

The offline read-only `audit_export` CLI can optionally deliver the exact
exported bytes to **one** SIEM/archive webhook in the same invocation. This is
audit-evidence delivery only: it adds no coordinator API/route, DB table,
migration, cursor/state file by default or approval/execution semantics, and it is
**not** a service in `compose.yaml`. Run it from cron/systemd/an export runner
that can read the coordinator SQLite DB (prefer a read-only DB path/copy).
The full contract (options, headers, verification examples, limits) is in
[services/coordinator/README.md](../services/coordinator/README.md).

**Environment and secret handling**

- `AC_AUDIT_PUSH_URL` and `AC_AUDIT_PUSH_SECRET` are **cron/export-runner env
  only** (empty defaults in `.env.example`; not passed to coordinator, web,
  Caddy, node or notifier, and not validated by `preflight.py`). They are read
  only by `python -m services.coordinator.audit_export`; `--push-url` /
  `--push-secret` override env (an explicit empty `--push-url ""` disables
  push even if env is set). Push is enabled only when a URL is supplied; a URL
  without a secret is exit `2`; secret/timeout without a URL are ignored.
- Both values are **secrets**: the URL may embed a query token. Keep them in a
  mode-600 env file owned by the export user (or a secret manager that injects
  env), never in CLI argv where possible, logs, tickets or git. Never pass
  them to the coordinator/web/notifier containers. `--push-timeout` is CLI
  only (default 10 s, range 1–120).
- URL must be `http`/`https` with no embedded `user:pass`/`user@` credentials;
  HTTPS is strongly recommended. The URL and secret are never printed/logged/
  echoed; error text contains only HTTP status, redirect status, timeout
  seconds or fixed network/TLS/protocol text. Redirects are **not followed**
  (3xx = exit 3). Response bodies are discarded (bounded read).

**Export + push flow**

1. The export bundle is built read-only with the normal filters (`--task`,
   `--since`, `--until`, manifest/prompt flags) and format (`json`/`jsonl`).
2. Those exact bytes are written to `--out` (or stdout when `--out` is
   absent/`-`) **before** the push; a push failure still leaves the local
   file. With no `--out`, stdout remains the bundle; the push summary goes to
   stderr.
3. The CLI sends a single signed `POST` by default. Bounded retries configured
   with `--max-attempts` reuse the same payload. The headers include
   `Content-Type: application/json` (`json`) or `application/x-ndjson`
   (`jsonl`); `User-Agent: AgentConsistency-AuditExport/1.0`;
   `X-AgentConsistency-Event: audit-export`;
   `X-AgentConsistency-Bundle-Digest: <bundleDigest>`;
   `X-AgentConsistency-Task-Count: <N>`; and
   `X-AgentConsistency-Signature: sha256=<HMAC-SHA256(secret, exact raw body
   bytes)>`. Only HTTP 2xx succeeds.
4. Success: exit `0` with stderr
   `pushed audit bundle: digest=sha256:<hex> tasks=<N> status=<2xx>`.
   Push failure: exit `3` with bounded `audit push failed: ...`; config/export
   errors remain exit `2`.

Receiver verification (exact raw body bytes, never re-serialized):

```python
import hashlib, hmac
expected = "sha256=" + hmac.new(
    secret.encode(), raw_request_body, hashlib.sha256
).hexdigest()
assert hmac.compare_digest(expected, headers["X-AgentConsistency-Signature"])
assert headers["X-AgentConsistency-Bundle-Digest"] == json.loads(raw_request_body)["bundleDigest"]
```

**Cron/runner example** (incremental window; env file mode 600):

```bash
# /etc/sinan/audit-push.env  (chmod 600, owned by the export user)
AC_AUDIT_PUSH_URL=https://siem.example/ingest
AC_AUDIT_PUSH_SECRET=<random secret shared with the SIEM receiver>

# /usr/local/bin/sinan-audit-push.sh
#!/usr/bin/env bash
set -euo pipefail
set -a; . /etc/sinan/audit-push.env; set +a
export AC_ARCHIVE_DIR=/srv/audit/sinan
mkdir -p "$AC_ARCHIVE_DIR"
until=$(date -u +%Y-%m-%dT%H:%M:%SZ)
since=$(date -u -d '20 minutes ago' +%Y-%m-%dT%H:%M:%SZ)  # GNU date; use -v-20M on macOS
exec python3 -m services.coordinator.audit_export \
  --db /srv/sinan/coordinator.sqlite3 \
  --since "$since" --until "$until" \
  --format jsonl \
  --out "$AC_ARCHIVE_DIR/audit-$until.jsonl"

# cron (every 15 minutes; 5-minute overlap tolerates clock skew/late rows):
*/15 * * * * /usr/local/bin/sinan-audit-push.sh >>/var/log/sinan-audit-push.log 2>&1
```

- **Windows/dedupe:** `--since`/`--until` are inclusive ISO-8601 UTC bounds.
  By default there is no cursor/state and no server-side dedupe: each
  invocation pushes once (at-least-once). The bundle is deterministic for the
  same DB state + filters + args, so **same-window retries/re-delivery** yield
  identical bytes and the same `bundleDigest`; **different windows — including
  overlapping auto-window runs — differ in `filters.since/until`, which are
  part of the digest**, even when records overlap. Verify the HMAC first,
  dedupe same-window retries on `X-AgentConsistency-Bundle-Digest` (also in
  the payload/manifest), and dedupe overlapping windows by record identity/
  time-window — digest alone is not enough.
  Retry a failed invocation (exit 3) with the same window; archive files are
  kept for replay/reconciliation (push never deletes or prunes).
- **Optional delivery tooling:** `--state-file` keeps a mode-600,
  atomic, locked JSON checkpoint keyed by SHA-256 of the target URL (never
  URL/secret plaintext); `--auto-window` (with `--overlap-seconds`, default
  300) uses `since = lastSuccessUntil - overlap`, `until = now`; failures
  never advance state. `--max-attempts` (1..10, default 1) plus
  `--retry-base-ms`/`--retry-max-ms` retries only 429/5xx/timeout/network/
  protocol failures, with capped exponential+jitter backoff and capped
  `Retry-After`; 3xx/400/401/403 are terminal. `--dlq` writes exact payload +
  metadata (mode 600; **sensitive like `--out`**) on terminal failure;
  `--replay-dlq` resends the same payload to the same target hash and marks
  delivered on success; `--summary-json` writes bounded delivery metadata
  without URL/secret/body. See the [coordinator guide](../services/coordinator/README.md)
  for the command options.
  Operator must run from a single host/writer (state is local, lock is
  non-blocking O_EXCL; stale locks from a crash require manual verification);
  no scheduler/worker/HA/shared state, no multi-target, no exactly-once.
  **Digest caveat:** `filters.since/until` are part of the bundle digest, so
  different overlapping windows generally have different `bundleDigest`;
  identical windows/retries send identical bytes/digest.
- **Limits:** single target per invocation (no fan-out/failover, no mTLS
  client certificates, no OAuth/OIDC bearer, no custom headers beyond the
  fixed contract, proxies are not consulted for push); no streaming/chunked
  upload; no automatic retries/backoff unless `--max-attempts > 1`
  is explicitly configured; large bundles may need a larger
  `--push-timeout` (max 120 s). `audit_retention` and export scope/digests are
  unchanged. This is separate from approval notifications: the notifier sends
  approval lifecycle events to its own webhook; audit push sends the full
  audit bundle on the operator's schedule; neither requires the other. There
  is no overview metric for audit delivery — track cron/exit codes/archive
  files and receiver dedupe logs.

## 8. Backup, restore and reset

### What is backed up

Only the three configured application volumes, via the service images' own
`tar` (run as the service user, streaming to the host):

| Key | Service / mount | Contents |
| --- | --- | --- |
| `coordinator_data` | `coordinator` (and optional `notifier`) at `/var/lib/agentconsistency/coordinator` | coordinator SQLite DB (+ WAL/SHM), including notification delivery/cursor tables when the optional `notify` profile has been used |
| `node_data` | `node-runner` at `/var/lib/agentconsistency/node` | node SQLite store and persisted CLI home (`home/`); ephemeral Codex `home/.codex/tmp` symlinks are excluded (they point at image paths and are recreated on demand) |
| `node_workspaces` | `node-runner` at `/var/lib/agentconsistency/workspaces` | isolated run workspaces |

**Not** included: `deploy/certs`, `deploy/secrets` (including `node-token` and
`node-tokens`), `deploy/.env`, Caddy's ephemeral container state, container
logs, and the source repository (which is read-only and owned by your SCM).
Back these up with your normal host/secret management; a restore needs the
same node token files (or re-issued node tokens) to authenticate nodes.

**Optional notifier:** if the `notify` profile is active, stop `notifier`
before backup/restore (`docker compose --env-file .env -f compose.yaml
--profile notify stop notifier`). `backup.py`/`restore.py` quiesce only
`coordinator` and `node-runner`; a running notifier may write delivery/cursor
state into `coordinator_data` during the snapshot or restore. Restart it after
the operation. See
[Approval notifications (optional `notify` profile)](#approval-notifications-optional-notify-profile).

### Backup

```bash
python3 deploy/scripts/backup.py \
  --compose-file deploy/compose.yaml \
  --env-file deploy/.env \
  --backup-dir /srv/backups/sinan
# default --backup-dir is deploy/backups; --dry-run prints the plan only.
```

What it does:

1. Refuses unsafe backup directories (`/`, `$HOME`, repo root or its
   ancestors, `deploy/`, `secrets/`, `certs/`).
2. Stops `node-runner` and `coordinator` if they are running (**quiesce**) so
   SQLite and workspace files are consistent. In-flight model turns and
   requests to the coordinator are interrupted; schedule backups in a
   maintenance window. `web`, `caddy` and `oauth2-proxy` keep running (the UI
   may show transient `502`s). The optional `notifier` is **not** stopped by
   this script; stop it first when the `notify` profile is active.
3. Archives each volume and writes `manifest.json` with schema
   `agentconsistency-backup/v1`, per-file SHA-256 and sizes, and the services
   stopped/restarted.
4. Verifies every archive's tar members (rejects absolute paths, `..`
   traversal and device/FIFO members) on the host.
5. Restarts previously running services (`coordinator` first, waiting for
   health, then `node-runner`) unless `--leave-stopped` is passed.
6. Writes one immutable timestamped set: `backup-<UTC>/` containing
   `coordinator-data.tar.gz`, `node-data.tar.gz`, `node-workspaces.tar.gz`,
   `manifest.json`. The script never deletes old backups; apply your own
   retention policy.

Backup requires the coordinator and node-runner images to be built locally
(used for the tar one-off containers). Options: `--compose-file` (repeat for
overrides), `--env-file`, `--project-name`, `--leave-stopped`, `--dry-run`,
`--note TEXT`. It respects `COMPOSE_FILE` when no `--compose-file` is given.
If the stack runs in legacy shared mode, pass
`--compose-file deploy/compose.shared-node-token.yaml` as well.

### Restore

```bash
# Validate everything first without changing anything:
python3 deploy/scripts/restore.py --from deploy/backups/backup-<UTC> --dry-run

# Restore (destructive; requires --yes):
python3 deploy/scripts/restore.py \
  --from /srv/backups/sinan/backup-<UTC> --yes \
  --compose-file deploy/compose.yaml --env-file deploy/.env
```

Safety order:

1. **Pure host validation before any Docker call**: manifest schema, exact
   volume keys/services/container paths/filenames, archive presence, size and
   SHA-256, and strict tar inspection (absolute paths, `..`, device/FIFO
   members, and symlink/hardlink targets that are absolute or escape the
   archive root are rejected).
2. Without `--yes`, it prints the plan and exits `2` without touching Docker.
3. Stops `node-runner`, then `coordinator` if running.
   The optional `notifier` is not stopped by this script; stop it first when
   the `notify` profile is active.
4. Unless `--no-safety-backup` is passed, creates an automatic
   `pre-restore-<UTC>/` set under `--safety-backup-dir` (default
   `deploy/backups`) capturing the current volumes before they are replaced.
5. Wipes and extracts **only** the three configured mounts (via one-off
   containers and `find -delete`/`tar -xzf`), then restarts the stopped
   services (`coordinator` health waited, then `node-runner`) unless
   `--leave-stopped`.
6. On a failure before any volume replacement, previously stopped services
   are restarted and the error is reported. On a failure during replacement,
   services are left stopped and the error points to the pre-restore safety
   backup; inspect `docker compose ps`/logs and restore the safety set if
   needed.

`--no-safety-backup` skips step 4; `--leave-stopped` is useful before
maintenance; `--dry-run` validates and prints the plan. The restore script
never touches backups other than reading `--from` and writing the safety set.

### Reset

- `docker compose ... down` removes containers/networks but **keeps** the
  volumes and all data.
- `docker compose ... down --volumes` deletes `coordinator_data`, `node_data`
  and `node_workspaces`. This is destructive and irreversible; take and verify
  a backup first. The scripts never run `down --volumes` automatically.
- Caddy/oauth2-proxy/web hold no application state; their containers can be
  recreated freely.

### Backup and restore checks

The backup/restore logic is covered by `deploy/tests/test_backup_restore.py`
(fake Docker, including tampered archives, traversal, escaping symlinks,
unknown volumes and confirmation handling) and by the isolated smoke test
`deploy/tests/smoke/run_smoke.sh`, which runs the real scripts against the
running Compose stack and verifies rollback. See [deployment checks](#11-deployment-checks).

## 9. Localhost development vs production identity

| | Localhost dev (`scripts/run_demo.py`) | Production (this stack) |
| --- | --- | --- |
| Identity | `AC_IDENTITY_MODE=dev` with browser-supplied `X-Actor` | `trusted-header`; OIDC via Caddy + oauth2-proxy |
| Web client mode | default `dev`, forwards `X-Actor` | `trusted-header`, requires `X-Authenticated-Subject`, ignores `X-Actor` |
| Authorization | `AC_ENFORCE_DEVICE_SCOPE=0`, pairing binding off | device scope + pairing identity on by default, plus project claims |
| Transport | plain HTTP on `127.0.0.1` | TLS at Caddy, `__Host-` secure cookie, HTTP→HTTPS redirect |
| Exposure | loopback only; never expose | public hostname behind Caddy; node/coordinator internal only |
| Project claims | ignored (dev mode) | `X-Authenticated-Projects` from IdP claim |
| Node protocol tokens | no `node-tokens` map and no shared token; token-less (local/dev) | `node_tokens` JSON map → coordinator `AC_NODE_TOKENS_FILE`; `node_token` (own token) → node-runner `AC_NODE_TOKEN`; `X-Node-Token` bound to node identity; `compose.shared-node-token.yaml` for legacy shared mode |
| Orphaned runs / control | same phase-1 limitations | same phase-1 limitations |

`X-Actor` remains a development-only stub and must never be enabled on a
shared or public deployment. The `web` image defaults to `dev` when run
outside compose; `deploy/compose.yaml` explicitly sets `trusted-header`. To
run a local UI against the stack, use the production URL (OIDC login), not
`run_demo.py`.

## 10. Client scope and known limits

This Compose stack serves the browser web client and protects the API
through OIDC. Account for these limits when planning a pilot.

- **No native iOS or Android apps** are provided or tested. Mobile use is a
  responsive PWA in a mobile browser (installable via the manifest/service
  worker; static shell is cached, task data and `/api/*`/`/identity` are never
  cached and require network + OIDC session). There is no app-store build,
  no native push notifications, and no native mobile pairing flow.
- The Compose stack ships no native desktop shells. The default node runner
  uses a Linux container. A host runner can connect through the loopback gateway.
- P4 stop/cancel confirmation depends on the node/harness: `REQUEST_STOP` /
  `CANCEL_RUN` only reaches `CANCELLED` after the node returns an `APPLIED`
  control receipt. Harnesses/adapters without native turn cancellation return
  explicit `UNSUPPORTED`/`UNKNOWN`/`REJECTED` receipts and the task remains
  `STOPPING`; no cancellation is faked, and files already written by a turn
  are not rolled back. See [node/README.md](../node/README.md) for native
  cancellation support per harness.
- No browser UI for pairing/device revocation yet; use project claims
  (recommended) or `bootstrap-device.sh`.
- P3 goal revision is exposed through the edge only as
  `POST /api/v1/tasks/{taskId}/goals`; the browser revision flow is delivered
  by the web client (see [clients/web/README.md](../clients/web/README.md)).
  Deploy tests drive the API directly. The coordinator requires the task to be
  `HOLDING` or `WAITING_DECISION`, the caller to be the task creator and
  authorized for the project, and current `expectedTaskRev` /
  `parentGoalVersion`; a successful revision increments `goalVersion`, closes
  the previous run, supersedes pending approvals, expires pending commands and
  queues a new `START_RUN` for the node.
- P4 task controls are exposed through the edge only as
  `POST /api/v1/tasks/{taskId}/commands`; the browser stop/cancel/replan flow
  is delivered by the web client (see
  [clients/web/README.md](../clients/web/README.md)). Deploy smokes drive the
  API through Caddy and **simulate node control receipts over the node
  protocol (`X-Node-Token`)** — they do not perform a real Codex/Claude turn
  interrupt. Control command reads (`GET /api/v1/commands/{id}`) remain
  internal; browsers observe `STOPPING`/`CANCELLED`/`UNSUPPORTED` through task
  detail (`latestControlCommand`/`nativeReceipt`/`phase`). `REQUEST_REPLAN`
  only applies from `HOLDING`/`WAITING_DECISION`; STOPPING can persist after
  an `UNSUPPORTED`/`UNKNOWN`/`REJECTED` receipt.
- Q6 ContextManifest audit is exposed read-only as
  `GET /api/v1/tasks/{taskId}/context-manifests` for task readers; it returns
  audit metadata and manifest summaries (goal/plan refs, P0/evidence digests,
  renderer, token estimate), not raw workspace artifacts, raw model prompts or
  credentials. E3 upload remains node-internal; there is no retention/export
  policy beyond insertion-order listing, and browser audit UI coverage lives
  in the web client tests.
- P6 explicit same-node takeover is exposed only as
  `POST /api/v1/tasks/{taskId}/takeover` (POST-only; task creator only;
  `HOLDING`/`WAITING_DECISION`/`AWAITING_ACCEPTANCE` phases). It closes the
  current run, supersedes pending approvals, expires in-flight commands and
  queues a new `START_RUN` with `takeoverFromRunId`; there is no GET route.
  Cross-node takeover via `targetNodeId`, active-turn `409`, rev/epoch
  conflicts and project/creator denials are enforced in the coordinator; the
  node-only workspace-bundle upload/download endpoints
  (`/v1/takeovers/{id}/workspace-bundle`) stay on the internal node protocol
  and are **not** exposed at the edge or host-node gateway. The deploy smokes
  exercise the same-node success path live; coordinator/web tests cover the
  remaining denials.
- The GoalCompiler candidate helper is exposed only as
  `POST /api/v1/goals/compile` (user-only, stateless; no task/DB writes; body
  and requirement limits enforced by the coordinator). It returns
  candidate clauses/unresolved questions/warnings and an optional
  `suggestedGoal` for the client to review; it does not create or revise a
  task. `GET`/`PUT`/`PATCH`/`DELETE`, extra/task-prefixed and `/goals` routes
  are blocked at the edge. The deploy smokes verify live through OIDC and
  auth-stub edges that `confirmedBy` is the trusted actor and the task list is
  unchanged; the web client's own tests cover the browser flow.
- **Maker-checker/RBAC is a pilot-grade approval duty, not full RBAC.**
  The shipped oauth2-proxy/Keycloak stack derives roles from OIDC groups named
  `role:approver` / `role:<project>:approver` (web partitions groups with
  `AC_WEB_GROUP_ROLE_PREFIX`, default `role:`); a custom trusted auth proxy
  may emit `X-Authenticated-Roles` (authoritative when present), and
  `AC_APPROVER_SUBJECTS` remains a fallback. There is no separate IdP
  role-claim/RBAC mapper in the default realm, no coordinator admin UI/API for
  roles or approver management, no role expiry or delegation, and no per-role
  audit beyond the decision actor. Changing `AC_WEB_GROUP_ROLE_PREFIX` or
  `AC_APPROVER_SUBJECTS` requires restarting the affected services (IdP group
  changes apply on the next login/session refresh); `AC_APPROVER_SUBJECTS`
  values are visible in container environment/config, so keep real pilot users
  in git-ignored `deploy/.env`. Maker-checker applies to
  A3 approvals of tasks whose policy sets `makerChecker=true`
  (`controlled-fix` packs, or explicit/ custom policy); non-maker tasks keep
  creator-only F25. See
  [Maker-checker roles and approver authority](#maker-checker-roles-and-approver-authority).
- **Audit-export push is operator-scheduled delivery, not a service.** The
  read-only `audit_export` CLI pushes one signed bundle to one target per
  invocation; by default there is no cursor/state, no server-side dedupe and
  no automatic retries/backoff (optional tooling adds local state/
  auto-window/bounded retry/DLQ/replay/summary). There is no mTLS/OAuth/
  custom headers, no redirects and no delete/retention; receivers must verify HMAC and dedupe on
  `X-AgentConsistency-Bundle-Digest`. URL/secret are cron/export-runner
  secrets only (not coordinator/web/notifier env); `--out` files contain
  sensitive audit data. See
  [Audit export push to SIEM/archive](#audit-export-push-to-siemarchive).
- **Approval notifications are one-way, single-webhook and invite-only.** The
  optional `notify` profile sends approval events to one operator-configured
  webhook for all projects/events selected; there is no per-project routing,
  fan-out, user mentions, custom templates, inbound chat commands,
  approval-by-chat/buttons, reply callbacks, delivery UI, FAILED-retry CLI,
  metrics/tracing or exactly-once guarantee. Webhook URL/HMAC secret are plain
  env (v1) visible to host/container config; payloads contain task/approval/
  project/actor metadata (never instructions/boundFacts/reasons). It is off by
  default and not part of backup/restore quiescing — stop it before those
  operations. See
  [Approval notifications (optional `notify` profile)](#approval-notifications-optional-notify-profile).
- **GitHub Issue intake is inbound ticket intake only and off by default.**
  The optional signed webhook creates one maker-checker/quorum task per
  `opened`/`labeled` GitHub issue with an `ac:` pack label; there are no
  GitHub comments/replies, close/reopen/label write-back, PR/merge/auto-merge
  or task-update/re-run sync, no GitHub App/JWT, no signature replay window
  beyond GitHub's delivery, no non-maker-checker pack for external issues and
  no edge rate limit/WAF. The webhook secret is a bearer capability (plain
  env, static per process); issue text is untrusted data bounded in the
  goal/audit. See
  [GitHub Issue webhook intake](#github-issue-webhook-intake).

Other known limits:

- Single-host, single-coordinator (SQLite) architecture; no HA/failover, no
  horizontal scaling. Coordinator SQLite is the availability bottleneck.
- One node runner service is provisioned; the coordinator supports multiple
  nodes, but this stack does not provide multi-node placement or a node
  scheduler UI.
- **Real model turns.** Run Claude inside the production node container
  or use the [host-node gateway](#host-node-codex-profile-supported-gateway)
  on a dedicated machine for Codex. Codex's bubblewrap sandbox can be
  blocked inside the production container. The [container smoke test](#real-model-turn-smoke-opt-in-codex-claude-and-host-node-codex)
  relaxes container isolation for lab use only. Keep those overrides out of
  production. Start with a disposable project and verify isolation before
  mounting any real repository.
- `git` is not installed in the node image. The node runner copies workspaces
  and runs its own verifier; add git in a derived image if your harness
  workflow requires it.
- Backups are not encrypted by the script and cause a short quiesced window
  (coordinator + node-runner stopped). Store backups on encrypted media and
  test restores; in-flight turns are interrupted by a backup.
- Node protocol tokens are static per-node bearer secrets (map in
  `node_tokens`, node's own token in `node_token`): no hot reload, expiry or
  mTLS; rotation requires a coordinator/node restart and a rotation list to
  avoid a mismatch window. Deploy compose runs one node-runner service
  (`AC_NODE_ID`, default `N3`); extra nodes need their own node-runner
  deployment and tokens. Legacy shared-token mode
  (`compose.shared-node-token.yaml`) has no per-node isolation.
- Logging is container-local (`json-file`); no log shipping, metrics, tracing
  or alerting. Caddy logs redact cookies/identity/project/node-token headers and
  `code`/`state`/`session_state`/`iss` query parameters; oauth2-proxy excludes `/oauth2/callback`
  from its request log. Application logs still contain actor/project/task
  identifiers.
- TLS certificate issuance/renewal is external; Caddy does not run ACME here.
  HSTS is off by default until certificates are trusted.
- No edge WAF, rate limiting or brute-force protection; no session revocation
  endpoint beyond the IdP (cookie remains valid until expiry; revoking at the
  IdP does not immediately invalidate an existing oauth2-proxy cookie unless
  you rotate `oauth2-cookie-secret`/restart the proxy or use short expiry).
- OIDC group→project mapping is claim-driven: Caddy forwards the configured
  claim as `X-Authenticated-Projects` and does not rename prefixed group
  names. IdP claim mappers must emit canonical project ids.
- The live OIDC smoke uses a test-only OIDC provider over plain HTTP inside
  the edge network; it validates the real oauth2-proxy protocol path but does
  not validate a corporate IdP, HTTPS issuer, CA trust chain, MFA/consent
  screens or real browser cookie behavior. Run a pilot login against your real
  IdP before go-live.
- `AC_ENFORCE_DEVICE_SCOPE=0` is supported for try-outs but removes project
  authorization for non-claim users; treat it as a non-production escape
  hatch.
- Node harness/turn cancellation, context policy/guard limits and verifier
  scope are documented in `node/README.md`; coordinator semantics in
  `services/coordinator/README.md`.

## 11. Deployment checks

Run commands from the repository root. Pick the checks that match your setup.
Use an isolated Docker host for smoke tests. They create containers, networks
and disposable volumes. Reserve the test project names for these scripts and
run one test at a time. Treat files in `deploy/.smoke/` and `.artifacts/` as
sensitive, especially if you use `--keep`.

| Command | Coverage and prerequisites |
| --- | --- |
| `python3 -m unittest discover -s deploy/tests -p 'test_*.py'` | Deployment assets, allowlists, token binding, device bootstrap, preflight and backup/restore with test doubles. |
| `deploy/scripts/validate.sh` | Unit tests, Compose render and configuration checks. Uses `deploy/.env` or `--env-file FILE` when provided, otherwise an isolated sample configuration. Inspect skipped checks for unavailable images or tooling. |
| `deploy/scripts/validate.sh --build --build-node` | Adds image builds. The node image needs access to the npm registry. |
| `deploy/tests/smoke/run_smoke.sh --with-node` | Caddy and auth stub, project access, approvals, signed issue intake, node protocol, control receipts, read-only SOP/evidence routes and rollback. |
| `deploy/tests/smoke/run_oidc_smoke.sh --with-node` | Exercises live OIDC with oauth2-proxy and a disposable test identity provider. |
| `python3 deploy/tests/smoke/run_notifier_smoke.py` | Sends approval events to the local `notify-receiver` with the optional `--profile notify` worker. Checks signatures, delivery and deep links. |

Use the [demo Compose command](../examples/demo/README.md#check-the-compose-configuration)
for a render with sample mounts. For live deployment, run `preflight.py`
against the actual site configuration and resolve every failed check.
Read the pass, fail and skip counts together. Omitting `--with-node`
can skip node and backup checks if the image is unavailable.

### Live OIDC test IdP

`deploy/tests/smoke/oidc_stub.py` + `compose.oidc-smoke.yaml` are **test-only**:
they are not referenced by `compose.yaml`, they listen on plain HTTP inside the
`edge` network, they auto-authenticate a fixed table of test users
(`alice` P9; `carol` P9 + `role:P9:approver`; `grace` P9 + `role:approver`;
`frank` `role:P9:approver` only; `badrole` P9 + malformed `role:bad role`;
`dave` P10; `bob` none), and they sign RS256 ID tokens
with an ephemeral key generated per run. They validate the real oauth2-proxy
protocol path (discovery → authorize → callback → token exchange → JWKS
verification → userinfo → groups → claims) without external network or a
corporate IdP. Do not reuse the test IdP or override in production.

### Real external OIDC provider (Keycloak) smoke

Run the same flow against a disposable Keycloak realm with

```bash
deploy/tests/smoke/run_oidc_smoke.sh --idp keycloak --with-node
```

The test-only `compose.keycloak-smoke.yaml` starts Keycloak inside the edge
network. The script renders `keycloak-realm.template.json` with randomly
generated client and user secrets. It checks sign-in, callback, group and
role mapping, missing or malformed claims, and approval permissions.
The test realm uses email-shaped user IDs. For a corporate IdP, confirm the
**subject mapping** for `sub`, test project membership and role revocation,
and verify HTTPS, CA trust, MFA and cookie handling in a real browser.

### Real model turn smoke (opt-in): Codex, Claude and host-node Codex

Real-model validation is opt-in (`AC_RUN_REAL_MODEL=1`), never run by
`validate.sh` or `run_smoke.sh`, and consumes real model quota. Two repeatable
scripts cover the paths:

- `deploy/tests/smoke/run_real_model_smoke.sh --harness codex|claude [--keep] ...` (`--harness` is required; no default):
  - `--harness codex`: real Codex CLI **inside the node-runner
    container** using the host Codex CLI login (`~/.codex/auth.json`), injected
    as the `codex_auth` Docker secret via the test-only
    `compose.real-model.yaml`. Because Codex's Linux sandbox needs bubblewrap,
    this mode uses a **TEST-ONLY** container-runtime override (root +
    `CAP_SYS_ADMIN` + `CAP_SETFCAP` + seccomp/AppArmor unconfined; Codex
    `workspace-write` sandbox, ExecutionGuard, ContextPolicy and central audit
    stay active). This is a lab-validation posture, **not a production
    profile**.
  - `--harness claude`: real Claude Code CLI **inside the node-runner
    container** using the host Claude CLI auth env (default
    `~/.claude/settings.json` `env`: `ANTHROPIC_AUTH_TOKEN`,
    `ANTHROPIC_BASE_URL`, `ANTHROPIC_MODEL`, or `--claude-auth-file` with a
    dotenv/JSON file), injected as the `claude_auth` Docker secret via the
    test-only `compose.real-model-claude.yaml`. **No container posture
    changes**: it runs in the unmodified production node-runner (non-root UID
    10001, `no-new-privileges`, default seccomp/AppArmor, no added
    capabilities), permission mode `acceptEdits`, with
    ExecutionGuard/ContextPolicy/central audit active.
- `deploy/tests/smoke/run_host_node_codex_smoke.sh [--keep]`: the **supported
  Codex write-turn path** for this Docker/Colima stack. Coordinator + web +
  auth-stub edge + Caddy + **host-node-gateway** run in containers; a **host
  node runner** (host Codex CLI + native OS sandbox, host auth used in place —
  no credential copy) reaches the coordinator ONLY through the loopback
  gateway (`127.0.0.1:18087`) defined by the supported
  `compose.host-node.yaml` profile. Before the task, the smoke probes the
  gateway from the host: user API/health/Q6/methods blocked (403), missing
  token 401, wrong/foreign tokens 403, spoofed `X-Node-Id`/identity headers
  ignored; after creation it proves a node-marked task read works with the N3
  token but not with N10 or user headers. Same AC01 flow, guard/audit and edge
  Q6 checks; coordinator has no published port.

All three drive the full flow through the real Caddy edge (auth-stub) and node
runner: create disposable AC01 task (P9/N3, `web/index.html` must contain
"Hello from AgentConsistency") → real START_RUN turn → policy HOLD +
CORRECTION approval → verify workspace → CORRECTION=CORRECT → real CORRECT
turn → AC01 verification (`allPass=True eligible=True`) + E2 bundle + FINAL
approval → FINAL=ACCEPT → DONE. Central ContextManifest audit is queried
read-only through the Caddy edge (Q6) with spoofed headers and checked for two
per-turn rows; logs/artifacts are scanned for credential values/JWT prefixes
without printing them.

For a Codex permission failure, check whether the host and container runtime
permit unprivileged user namespaces (`userns`) and the mount operations
bubblewrap requires. Enabling user namespaces alone may leave mount
restrictions in place. Use the dedicated host-node profile if the standard
container sandbox fails. Keep test-only privileges out of production.

The active CLI configuration determines the provider and model. Validate
the selected account, sandbox and project before running a test. The demo
only checks a small workspace edit. Verify rollback and in-flight
cancellation separately. Use the [host-node profile](#host-node-codex-profile-supported-gateway)
to review firewall and loopback isolation.

### Optional maintenance and cancellation drills

Run only against disposable test resources. Read each script's requirements
before starting. These checks are separate from the standard unit suite.

| Script | Scope |
| --- | --- |
| `deploy/tests/stage10_upgrade_drill.py` | Synthetic legacy database upgrade and volume restore. |
| `deploy/tests/stage11_maintenance_window_drill.py` | Stop and restart an isolated stack, check state and roll back using image tags for the same build. |
| `deploy/tests/stage13_cross_version_drill.py` | Upgrade from an older coordinator and restore its backup. Requires the historical Git object specified in the script. |
| `deploy/tests/smoke/run_claude_deployed_p4_cancel.py` | Interrupt a real Claude turn in a disposable stack. Requires `AC_RUN_REAL_MODEL=1` and consumes model quota. |

Each maintenance drill creates a separate `.artifacts/compat/` project directory.
The cancellation drill writes to a fresh directory under `.artifacts/control-plane/`
unless you specify a new or empty `--evidence-dir`. Keep these outputs private.

## 12. Troubleshooting

| Symptom | Likely cause / fix |
| --- | --- |
| Redirect loop or `400` from oauth2-proxy | `AC_PUBLIC_URL`/`AC_PUBLIC_HOST` mismatch, wrong OIDC redirect URI, or cookie name/`__Host-` over plain HTTP. Check `oauth2-proxy` logs and that the IdP callback is `https://<host>/oauth2/callback`. |
| `401` from web or `/identity` | Request bypassed Caddy (missing trusted header), or oauth2-proxy did not inject `X-Auth-Request-User`. Check `/identity` and Caddy logs. |
| `403` on task create/hold/revise-goal/control/decide | No project claim and no active device binding, or another subject's task. Verify `/identity` projects; add IdP claim or run `bootstrap-device.sh --subject <actor> --project <id>`. |
| `400 INVALID_ROLES` from web or coordinator | **From web (group mapping):** an OIDC group starts with `AC_WEB_GROUP_ROLE_PREFIX` (default `role:`) but its suffix is invalid/empty (e.g. `role:`, `role:bad role`, `role:bad*role`, >64 chars, >64 role groups); `/identity` and `/api/*` return `400 INVALID_ROLES` and never forward it as a project/role. Rename/fix the IdP group to `role:<safe-token>` or `role:approver`; do not disable the prefix while the IdP still emits role groups. **From coordinator:** a direct trusted `X-Authenticated-Roles` value is malformed/unsafe (tokens must match `[A-Za-z0-9_.:@|+/=-]{1,64}`, ≤64 tokens, no spaces/control/`*`). Browser-supplied copies are stripped by Caddy—if this appears with no custom proxy, check the IdP groups/prefix or a misconfigured upstream. |
| Coordinator exits at startup with `invalid AC_APPROVER_SUBJECTS configuration` | An `AC_APPROVER_SUBJECTS` entry is empty, >256 chars, contains whitespace/control/`*`/unsupported characters, or has a malformed `project:subject` prefix. Use comma-separated `subject` or `project:subject` (e.g. `P9:carol@example.com`); set empty to disable env approvers. The error lists the invalid entry category without printing secrets; fix `deploy/.env` and recreate the coordinator. |
| `403 SELF_APPROVAL_FORBIDDEN` on an A3 decision | The task has `makerChecker=true` (`approvalPolicy.makerChecker`, a `controlled-fix`/`dual-approval` pack, or custom policy) and the task creator tried to decide. A different authorized approver must decide: assign an OIDC role group (`role:P9:approver` or `role:approver` + P9 project), provide a direct trusted `X-Authenticated-Roles` value, or configure `AC_APPROVER_SUBJECTS` (`P9:subject` or bare subject with project access). Non-maker tasks keep creator-only decisions. For quorum, assign N distinct approvers. |
| `403 APPROVER_NOT_AUTHORIZED` on an A3 decision | The actor is not the creator but also not an authorized approver for the task's project: no project role-group (`role:P9:approver`), no global role (`role:approver` + project claim), no direct trusted role, no matching `AC_APPROVER_SUBJECTS` entry, or (for global role/bare env subject) the actor lacks project access via claims/device binding. Check `/identity` (`projects`, `roles`, `rolesSource`, `groupRolePrefix`) and the IdP group names (exact/case-sensitive `role:...` after the prefix); on a custom proxy check `X-Authenticated-Roles`; with role groups no allowlist entry is needed. |
| `409 APPROVAL_ALREADY_DECIDED` on an A3 decision | For a quorum approval, this actor already recorded a decision on it (one decision per actor per approval). A different eligible approver must decide; refresh the approval/task and check `decisions[]`/`decisionCount`. Replaying the **same** Idempotency-Key with the same body returns the stored response; after the approval is `DECIDED`, a new-key retry returns `409 APPROVAL_FINAL` (precedence). |
| `400`/`409` on task create or approval policy (`requiredApprovals`) | Custom `approvalPolicy` must be strict `{makerChecker:bool, requiredApprovals?:int}`: `requiredApprovals` is 1–5 (not `true`/`false`), defaults to 1, and `>1` requires `makerChecker=true`. With a scenario pack, omit `approvalPolicy` (pack is authoritative) or send matching maker-checker **and** quorum values; mismatch → `409 APPROVAL_POLICY_CONFLICT`; same Idempotency-Key with changed quorum → `409 KEY_REUSED`. |
| Approval stays `PENDING` after an approver decides / notifier shows no final event | Expected for quorum until `decisionCount == requiredApprovals`: the partial decision records an `ApprovalDecisionRecorded` outbox event (only if that event is in `AC_NOTIFY_EVENTS`; not sent for final/veto/N=1), keeps task phase/rev unchanged and queues no command. The next distinct approver must send the current `expectedApprovalRev`/`expectedTaskRev`/`boundDigest`; a veto (`REPLAN`/`REQUEST_REVISION`/`CANCEL`/`RETURN`) finalizes immediately without waiting for quorum. Check the approval view `decisions[]` and overview queue fields. |
| `401 INVALID_SIGNATURE` from the GitHub webhook | The `X-Hub-Signature-256: sha256=<64 hex>` header the coordinator computed over the exact raw body does not match the configured `AC_GITHUB_WEBHOOK_SECRET`. Update the secret in GitHub **and** `deploy/.env`, recreate the coordinator; do not log/echo either value. Missing/malformed signatures are also `401`. If GitHub shows `401` on its ping, the webhook secret is wrong. |
| `404 INTEGRATION_DISABLED` or coordinator fails startup on GitHub config | `404` means `AC_GITHUB_WEBHOOK_SECRET` is empty/whitespace (integration disabled; other `AC_GITHUB_*` values are ignored). When the secret is set, startup validates the rest: set `AC_GITHUB_HARNESS` explicitly (`codex` or `claude`; **required, no default**), a non-empty `AC_GITHUB_REPOS` map (`owner/repo=project:node`, valid project/node ids, no duplicates); `AC_GITHUB_DEFAULT_SCENARIO` if set must be an existing maker-checker pack; limits must be in range. Fix `deploy/.env` and recreate the coordinator; the startup error never echoes the secret. |
| `403 REPO_NOT_CONFIGURED` on a GitHub issue | The delivery's `repository.full_name` is not in `AC_GITHUB_REPOS` (lookup is case-insensitive; response uses the configured canonical repo). Add the repo mapping and recreate the coordinator; a GitHub repo not intended for the pilot should not be mapped. |
| `422` on a GitHub issue (`SCENARIO_*`) or `200 duplicate` / `202 ignored` | `422 SCENARIO_POLICY_UNSUPPORTED`: the `ac:` label names a non-maker-checker pack (`frontend-change`/`read-only-query`), which is not allowed for external issues. `UNKNOWN_SCENARIO_LABEL`/`AMBIGUOUS_SCENARIO_LABEL`: fix the label to exactly one existing maker-checker pack (`ac:controlled-fix`/`ac:dual-approval`/custom). `200 duplicate` means the issue was already linked to a task (one issue = one task; no re-run). `202 no scenario label` means no `ac:` label and no default scenario; add the label to the issue (a `labeled` action creates it). |
| `405`/`400`/`413` on the webhook route | `405 METHOD_NOT_ALLOWED`: POST is required on the exact path. `400 INVALID_REQUEST`: remove query parameters (`?…`) — the edge rejects them without proxying. `413 PAYLOAD_TOO_LARGE`: body exceeds `AC_GITHUB_MAX_REQUEST_BYTES` (edge and coordinator); raise it consistently on Caddy/coordinator (max 8 MiB) or shrink the payload. Other `/integrations/*` paths are not exposed (normal OIDC/web catch-all). |
| GitHub webhook created no task / issue task has no approval yet | Check the GitHub delivery response: `202 ignored` for non-`opened`/`labeled` actions, unsupported events or missing label/default. A created issue task starts `QUEUED` with `START_RUN` for the mapped node; its synthetic creator `github:<repo>#<n>` cannot hold it (P5 is creator-only) and cannot approve it. Normal flow: node runs → acceptance-eligible E2 bundle opens a FINAL approval (N=1 for `controlled-fix`, N=2 for `dual-approval`) → approvers decide via A3. If no E2 bundle is submitted, no approval exists and the task does not appear in the approver queue. |
| `X-Hub-Signature-256` or issue text appears in Caddy/coordinator logs | Should not happen: both Caddy log filters delete `X-Hub-Signature-256`/`X-Hub-Signature`, Caddy never logs bodies, and the coordinator never logs secrets/signatures/issue text. Check that the stock `deploy/caddy/Caddyfile` is mounted and no custom log format/proxy logs headers/bodies. Rotate the webhook secret if a signature/secret leaked; treat issue title/body as customer data. |
| Keycloak role group `role:P9:approver` not honored | Check the IdP group name is exactly `role:P9:approver` (case-sensitive) and the user also has the project group `P9` (or use `role:approver` with project access); confirm the claim is in the token/userinfo and `AC_WEB_GROUP_ROLE_PREFIX` is not disabled/typoed. `/identity` should show `projects` without `role:` tokens, `roles` containing `P9:approver`, `rolesSource:"groups"`; direct `X-Authenticated-Roles` (even empty) overrides group roles; stale oauth2-proxy sessions may need re-login after IdP group changes; web restart needed after prefix change. Use `AC_APPROVER_SUBJECTS` only as fallback. |
| Audit push exits `2` | Config/export error: a push URL is set without `AC_AUDIT_PUSH_SECRET`/`--push-secret`, URL is not http/https or embeds `user:pass`/`user@`, timeout is outside 1–120, DB/export/filter validation failed, or `--out` would overwrite the DB. Error text is bounded and never contains URL/secret; fix cron/runner env or flags and retry. |
| Audit push exits `3` | Export/write succeeded (`--out` file still present) but delivery failed: non-2xx, 3xx (redirects are never followed), timeout (`--push-timeout`, max 120), TLS/network/protocol error. Check receiver availability/status and HMAC secret; retry the same window — identical window/retry bytes share `bundleDigest`, so same-window receiver dedupe on `X-AgentConsistency-Bundle-Digest` is safe; overlapping windows have different digests and need record-identity/time-window dedupe. No URL/secret/body appears in errors. |
| SIEM receiver reports bad HMAC or duplicate bundles | Verify `X-AgentConsistency-Signature: sha256=<hex>` over the exact raw received body bytes with `AC_AUDIT_PUSH_SECRET` (do not re-serialize JSON); confirm secret matches the cron/runner env. At-least-once delivery is expected: same-window retries have the **same** bundleDigest (dedupe on it after HMAC); **different/overlapping windows have different bundleDigests because filters.since/until are in the digest**, so dedupe those by record identity/time-window — do not assume digest equality across windows. Empty secret/`--push-url ""` disables push; push env is not coordinator/web/notifier config. |
| `403` on a route from the browser | Route/method not in the public allowlist (by design: node/run/command/pairing/device; `GET`/`PUT` on `/goals`). Use the browser UI routes or internal tooling. |
| `403`/`409` on P3 goal revision (`POST /api/v1/tasks/{id}/goals`) | `403`: caller is not authorized for the task's project (claim/device) or is not the task creator. `409 REV_CONFLICT` / `GOAL_VERSION_CONFLICT`: refresh the task and resend `expectedTaskRev` / `parentGoalVersion`; `409 INVALID_TASK_STATE`: task must be `HOLDING` or `WAITING_DECISION` (P5 hold or CORRECTION replan/revision). |
| `403`/`409`/`412` on P4 task controls (`POST /api/v1/tasks/{id}/commands`) | `403`: caller is not authorized for the task's project (claim/device) or is not the task creator. `409 REV_CONFLICT`: refresh and use the current task `rev`; `409 RUN_CONFLICT`/`NO_ACTIVE_RUN`: use current `currentRunId`; `412 EPOCH_STALE`: use current `currentRunEpoch`; `409 INVALID_TASK_STATE`: control not valid in the task's phase (e.g. stop/cancel only on active phases, replan only in `HOLDING`/`WAITING_DECISION`); `409 KEY_REUSED`: same Idempotency-Key with a different body. |
| `403` on Q6 audit (`GET /api/v1/tasks/{id}/context-manifests`) | Caller is not authorized for the task's project (claim/device) or is not the task creator (same task-reader rules as task detail). `POST`/`PUT`/`PATCH`/`DELETE` on this path and `/api/v1/runs/{id}/context-manifests` are `403` by design at the edge (E3 node upload stays internal). |
| Q6 returns an empty list or stale audit | No managed turn / E3 manifest has been stored for that task/run yet (e.g. no model turn executed), or `runId` filter is wrong. Filter with `?runId=<currentRunId>`; manifests are append-only in insertion order; check node-runner log for `ContextManifest`/audit publish failures. |
| Task stays `STOPPING` and never becomes `CANCELLED` | Expected until the node claims the control command and returns an `APPLIED` receipt. Non-native harnesses return `UNSUPPORTED`/`UNKNOWN`/`REJECTED` and the task intentionally stays `STOPPING` (no false cancellation). Inspect `latestControlCommand.status`/`nativeReceipt` on `GET /api/v1/tasks/{id}` and node-runner logs; `GET /api/v1/commands/{id}` is internal-only and returns `403` from the browser. |
| `403` "no active device binding" despite project claims | Check `AC_OIDC_GROUPS_CLAIM`, that the claim is in the ID token/userinfo, and that `X-Authenticated-Projects` reaches the coordinator (`docker compose logs web`; `/identity` should list projects). |
| `502` from Caddy | Upstream not ready/healthy (coordinator restarting or backup/restore in progress); check `docker compose ps` and service logs. |
| Node not listed in project directory | Check `node-runner` logs; coordinator health; node credentials warnings; `AC_NODE_PROJECT_ID` matching the task project. `docker compose run --rm --no-deps node-runner --once` tests registration. |
| Node turns fail with auth errors | Configure `deploy/secrets/node.env` or run CLI login in the volume; confirm `AC_NODE_HARNESS`. |
| Caddy fails to start / TLS errors | Certificate missing/expired/wrong hostname/key; run `preflight.py`; check `caddy` logs. |
| `preflight.py` failures | Fix the listed settings/paths/secrets; placeholders are rejected unless `--allow-example`. |
| Node protocol calls return `401 NODE_UNAUTHENTICATED` / `403 NODE_FORBIDDEN` | Per-node mode: the coordinator compared `X-Node-Token` with the `node_tokens` map and the target node/header, and it did not match. Check `deploy/secrets/node-tokens` contains the node id, `deploy/secrets/node-token` matches one of that node's tokens, `AC_NODE_ID` is the intended node, and `docker compose logs coordinator` shows `per-node node protocol authentication enabled`. Missing token is `401`; wrong/foreign/cross-node/shared-only/mismatched-`X-Node-Id` is `403`. Recreate coordinator/node-runner after changing secrets. For browser requests this is expected: node routes are not public. |
| `preflight.py` reports "node token map" / "node token consistency" failure | Create `deploy/secrets/node-tokens` as a JSON object `{"N3": "<hex>", ...}` with unique ≥32-char tokens per node (rotation lists allowed), `deploy/secrets/node-token` as one line without spaces/commas for `AC_NODE_ID`, and keep `AC_NODE_ID` mapped to that token. Do not put `AC_NODE_TOKEN` in `.env` (shared mode only via `compose.shared-node-token.yaml`). |
| Node-runner cannot register after token rotation | Add the new token alongside the old one in `node-tokens` for that node and recreate coordinator; update `node-token` and recreate node-runner; then remove the old token and recreate coordinator again. Both secrets are read only at container start; see “Node protocol authentication”. |
| Live OIDC smoke fails at redirect/callback | Check `docker compose -p sinan-oidc-smoke ... ps/logs oauth2-proxy oidc-idp`, `AC_PUBLIC_URL` vs redirect URI, and that `tests/smoke/compose.oidc-smoke.yaml` is used with `run_oidc_smoke.sh` (not production compose alone). |
| Keycloak smoke cannot pull/start the IdP | `--idp keycloak` pulls `quay.io/keycloak/keycloak:26.0` (override with `AC_KEYCLOAK_IMAGE`, mirror internally if needed); Docker Hub is not required. Check `docker compose -p sinan-oidc-smoke logs keycloak`: it must log `Realm 'sinan' imported` and start listening on 8080/9000; the healthcheck uses bash `/dev/tcp` on management port 9000 (`/health/ready`). The fast fallback is `--idp stub`. |
| Keycloak login fails in the scripted browser | Inspect `deploy/.smoke/oidc-run/logs/keycloak-login-page.html` (kept with `--keep`), Keycloak log for `LOGIN_ERROR`, and the realm template's redirect URI (`__PUBLIC_URL__/oauth2/callback`). Test credentials are random per run and passed on stdin; never hardcode or log them. If the actor appears as a UUID instead of an email, the realm's user IDs are not email-shaped (opaque `sub`); align subject mapping with the IdP and re-check device bindings. |
| Caddy logs `/oauth2/callback?session_state=...` or `iss=...` | Caddy's log filter deletes `code`, `state`, `session_state` and `iss` from callback URIs; any callback query remains a leak check failure. Keycloak adds `session_state`/`iss`, which is why the filter includes them. Do not disable the log filter. |
| Real-model smoke refuses to run / no auth | It requires explicit opt-in `AC_RUN_REAL_MODEL=1` (uses real model quota). Codex modes need a host Codex CLI login (`~/.codex/auth.json`, or `--auth-file PATH`; run `codex login`). Claude mode needs host Claude CLI auth (`~/.claude/settings.json` `env` with `ANTHROPIC_AUTH_TOKEN`/`ANTHROPIC_BASE_URL`, or `--claude-auth-file`). Never commit or paste the auth material. |
| Codex container smoke fails with `bwrap: Failed to make / slave: Permission denied` or "Command denied by sandbox" | Codex's bundled bubblewrap cannot start inside the production node-runner posture (non-root UID 10001, `no-new-privileges`, default seccomp/AppArmor) in this Docker/Colima environment. The in-container Codex smoke uses a test-only root+`CAP_SYS_ADMIN`+`CAP_SETFCAP`+`seccomp=unconfined`+`apparmor=unconfined` override; do **not** fix this by disabling the Codex sandbox, ExecutionGuard or audit. Use the **host-node Codex path** (`run_host_node_codex_smoke.sh`, native OS sandbox) for supported Codex write turns, or Claude in the production container posture; see “Real model turn smoke (opt-in)”. |
| Host-node gateway returns `403 host-node gateway: path or method not allowed` | Expected for user API, health, user Q6, pairings/devices, unknown paths and wrong methods — the gateway only exposes node-protocol paths (see allowlist in “Host-node Codex profile”). A host node runner calling a blocked route is misconfigured; never add user endpoints to `caddy/host-node-gateway.Caddyfile`. |
| Host-node runner gets `401 NODE_UNAUTHENTICATED` / `403 NODE_FORBIDDEN` through the gateway | Check `node-token` matches the node id's entry in `node-tokens`, `AC_NODE_ID` matches the runner's `--node-id`, and the runner points at the gateway (`http://127.0.0.1:18087`, not the removed 18086 coordinator port). Client-supplied `X-Node-Id` is stripped; identity comes from the token. Recreate containers after token changes. |
| Host-node gateway not listening / port conflict | Ensure the profile is loaded (`-f deploy/compose.yaml -f deploy/compose.host-node.yaml`), `AC_HOST_NODE_GATEWAY_PORT` (default 18087) is free and does not collide with `AC_HTTP_PORT`/`AC_HTTPS_PORT` (`preflight.py --host-node` checks this). The gateway binds `127.0.0.1` only; do not change it to `0.0.0.0` or expose it on a LAN. Check `docker compose logs host-node-gateway` and the container healthcheck on `127.0.0.1:8081/healthz`. |
| Migrating from the old test-only host-node override (`127.0.0.1:18086`) | `tests/smoke/compose.host-node.yaml` was removed. Stop the old stack, switch to the supported top-level `compose.host-node.yaml` gateway profile, change the runner `--coordinator` URL to `http://127.0.0.1:18087`, confirm `docker compose ... port coordinator 8080` prints nothing and 18086 is closed; see “Host-node Codex profile → Migration”. |
| Claude smoke fails with auth/permission errors | Verify the host Claude CLI is logged in and `~/.claude/settings.json` `env` (or `--claude-auth-file`) contains `ANTHROPIC_AUTH_TOKEN` (or `ANTHROPIC_API_KEY`/`CLAUDE_CODE_OAUTH_TOKEN`) plus `ANTHROPIC_BASE_URL`; confirm container egress to that host. The smoke runs in production posture (`acceptEdits`, no capability/seccomp/AppArmor relaxation). |
| Real-model smoke auth scan reports a match | A credential value or JWT prefix was found in service logs or smoke artifacts. Do not print or commit the material; inspect locally, rotate the affected credential if exposure is possible, and clean kept artifacts under `deploy/.smoke/`. |
| Notifier profile is not running / no notifications arrive | The `notify` profile is off by default: start with `--profile notify` (`docker compose --env-file .env -f compose.yaml --profile notify up -d --wait`) and confirm `notifier` is in `ps`. If `AC_NOTIFY_WEBHOOK_URL` is empty the worker exits `0` immediately (disabled); set a real http(s) URL. Check `--status` (`enabled`, `dbReady`, `cursor`, `deliveries`) and `logs notifier` for delivery/retry/error lines. |
| `notifier --status` exits 2 / `dbReady:false` | The shared coordinator DB is missing/unreadable or migration 016 has not been applied. Start/upgrade the coordinator first (it applies migrations); confirm `AC_NOTIFY_DB`/`--db` points at the shared `coordinator_data` volume path and the notifier joins `backend`. Invalid env (e.g. bad format/events/URL/numeric bounds) exits 2 with a bounded config error. |
| Notifier deliveries stuck `pending`/`retry` or `failed` | `pending`/`retry` rows are due after their backoff; run `--once` to drain manually or let `--loop` run. `failed` is terminal (max attempts reached) and is not retried automatically: check the bounded `last_error` in `logs notifier` (`http <code>`, `timeout`, `network error`), fix the webhook/receiver or egress (`notify-egress` is the only outbound path for the notifier; DNS/firewall/proxy must allow it; redirects are not followed), and use a fresh target/backfill procedure if re-delivery is required. `http 429`/`5xx` count as failures. |
| No historical approval notifications on first start | First run initializes the cursor at the current max outbox id (no backlog flood). Use `AC_NOTIFY_BACKFILL=1` or `--once --backfill` on first run to start at outbox 0; once a cursor exists `--backfill` does not reset it or re-send already scanned events/FAILED deliveries. |
| Deep link missing or wrong in notification | Set `AC_NOTIFY_PUBLIC_URL` to the browser-facing base (`AC_PUBLIC_URL`); links are `{base}/?task=<urlencoded>&approval=<urlencoded>` (trailing `/` stripped). Empty base or missing IDs omit `deepLink`. |
| Receiver rejects HMAC signature | Verify `AC_NOTIFY_SECRET` matches on both sides and compute HMAC-SHA256 over the **exact raw request body bytes** (not reserialized JSON); header is `X-AgentConsistency-Signature: sha256=<hex>`. Empty secret = unsigned (no header). Dedupe on `X-AgentConsistency-Delivery`/`deliveryId`; delivery is not exactly-once. |
| Backup/restore while notifier profile is active | `backup.py`/`restore.py` do not stop the notifier. Stop it first (`docker compose --env-file .env -f compose.yaml --profile notify stop notifier`), run backup/restore, then restart it; otherwise delivery/cursor writes can race the snapshot/restore. |
| Backup/restore fails "image not available" | Build images first (`docker compose build`); backup uses coordinator/node-runner images for tar one-offs. |
| Restore reports checksum/traversal error or "unsafe link" | The backup set is corrupt/modified, or it predates the `node_data` Codex temp-dir exclusion and contains ephemeral `home/.codex/tmp` symlinks pointing at image paths. Validation refused before touching volumes; use another backup set or take a fresh backup with this version. |

## 13. File map

```text
deploy/
  README.md                      this runbook
  compose.yaml                   production stack (Caddy, oauth2-proxy, web, coordinator, node-runner; optional notifier under --profile notify)
  compose.host-node.yaml         supported optional host-node gateway profile (loopback-only node listener)
  compose.shared-node-token.yaml legacy shared-token override (migration/rollback only)
  .env.example                   non-secret configuration template (group-role prefix, roles, empty approver allowlist, notify defaults, disabled GitHub intake, empty audit-push defaults)
  .gitignore                     ignores .env, secrets, certs, backups, .smoke
  caddy/Caddyfile                TLS, header strip/inject (incl. roles boundary), API allowlist, exact signed GitHub webhook route, signature log redaction
  caddy/host-node-gateway.Caddyfile node-only allowlist, identity/roles/X-Node-Id stripping, 403 default, log redaction
  coordinator/Dockerfile         stdlib-only coordinator + notification worker image
  coordinator/entrypoint.py      container bind wrapper + per-node node_tokens map (AC_NODE_TOKENS_FILE) / legacy shared node_token -> AC_NODE_TOKEN
  web/Dockerfile                 stdlib-only web/PWA image
  node/Dockerfile                Python + Node + Codex/Claude CLI image
  node/entrypoint.sh             node container entrypoint/validation + own node_token secret -> AC_NODE_TOKEN
  node/healthcheck.py            node container healthcheck
  secrets/README.md, *.example   secret file instructions/examples (real files ignored)
  certs/README.md                TLS certificate instructions (real files ignored)
  backups/                       default backup destination (git-ignored)
  scripts/
    preflight.py                 pre-deployment configuration/cert/secret checks (+ --host-node gateway profile)
    backup.py                    quiesced, verified volume backup
    restore.py                   validated restore with safety snapshot
    bootstrap_device.py          operator P0a/P0b binding for a subject/project
    bootstrap-device.sh          wrapper running bootstrap inside the coordinator network
    validate.sh                  static + image-config + unit-test validation
    deploy_common.py             shared compose/archive/manifest helpers (node_data excludes Codex tmp)
  tests/
    test_assets.py               static boundary/compose/Caddy/allowlist/roles/approver/GitHub-webhook/group-role/audit-push invariants
    test_backup_restore.py       backup/restore safety and round-trip tests
    test_preflight.py            preflight checks
    test_bootstrap_device.py     bootstrap P0a/P0b client tests
    test_node_token.py           coordinator shared/per-node token config + test OIDC stub crypto tests
    fake_docker.py               fake Docker CLI for unit tests
    smoke/run_smoke.sh           fast isolated smoke (auth stub; tokens/claims/backup/restore)
    smoke/run_oidc_smoke.sh      live OIDC smoke (--idp stub default | --idp keycloak real external IdP; includes group-to-roles + role-group quorum)
    smoke/run_notifier_smoke.py  focused live notify-profile smoke (notifier + test-only notify-receiver; HMAC/deep link/status)
    smoke/notify_receiver.py     test-only local webhook receiver for run_notifier_smoke.py
    smoke/compose.notifier-smoke.yaml test-only notify-receiver override (never production)
    smoke/run_real_model_smoke.sh opt-in real turn smoke (--harness codex|claude; AC01→DONE)
    smoke/run_host_node_codex_smoke.sh opt-in host-node Codex smoke via supported gateway (AC01→DONE, gateway probes)
    smoke/host_node_gateway_probe.py host-side gateway allowlist/token/header probe for that smoke
    smoke/compose.smoke.yaml     test-only auth-stub + legacy-shared-rejection env override (never production)
    smoke/auth_stub.py           test-only cookie auth stub (optional test-only roles-cookie simulation)
    smoke/compose.oidc-smoke.yaml  test-only OIDC IdP override (never production)
    smoke/oidc_stub.py           test-only OIDC provider (discovery/token/JWKS/userinfo; role-group test users)
    smoke/compose.keycloak-smoke.yaml test-only real Keycloak 26 external-IdP override (quay.io; test-only heap cap)
    smoke/keycloak-realm.template.json test-only realm/client/users/groups template incl. role:approver/role:P9:approver (placeholders, no secrets)
    smoke/compose.real-model.yaml  test-only codex_auth + test-only bubblewrap runtime override
    smoke/compose.real-model-claude.yaml test-only claude_auth secret, production posture preserved
    smoke/real_model_entrypoint.sh test-only codex_auth/claude_auth secret staging wrapper
    smoke/context-manifest-fixture.json test-only Q6/E3 audit fixture (no secrets)
```

Related docs: [services/coordinator/README.md](../services/coordinator/README.md),
[clients/web/README.md](../clients/web/README.md),
[node/README.md](../node/README.md), the root `README.md`, and the
[pilot kit](../docs/pilot/PILOT-KIT.md) /
[success metrics](../docs/pilot/SUCCESS-METRICS.md) for pilot planning and
readiness checks.
