# Sinan for Android

Use the Android client to create tasks, review approvals, revise goals, send
run controls and follow handoffs or takeovers, including output receipts and
project write-back conflict/retry status. The Kotlin `:core` module contains
the API client, validation rules and state management. The `:app` module
contains the Compose UI, settings and WebView login.

## Build and run

The build uses JDK 17, the Gradle 8.9 wrapper, Android SDK 35, build tools
35.0.0 and platform tools. The minimum Android API level is 26. If the JDK and
SDK are already installed, configure `JAVA_HOME` and `ANDROID_HOME`.

On macOS, the optional setup helper installs the toolchain under
`~/.agentconsistency-toolchains/android`. Set `ANDROID_TOOLCHAIN_DIR` to choose
a different location outside the checkout. The helper accepts SDK licenses,
downloads Gradle and populates the wrapper cache. It tries the official Gradle
distribution first and falls back to a Tencent Cloud mirror. Set
`GRADLE_DIST_URL` for a specific distribution or `GRADLE_MIRROR_URL` to change
the fallback.

From the repository root, run the setup helper if needed and build the app.

```bash
cd native/android
scripts/setup-toolchain.sh
scripts/build.sh
```

The build helper sets missing toolchain variables and runs `./gradlew test
assembleDebug`. It accepts Gradle tasks such as `test` and `assembleDebug`.
The debug APK is `app/build/outputs/apk/debug/app-debug.apk`. With `adb` on
your path and an emulator or test device connected, install the APK from
`native/android`.

```bash
adb install -r app/build/outputs/apk/debug/app-debug.apk
adb reverse tcp:8081 tcp:8081
```

Start the [local stack](../README.md#connect-to-a-local-project) and launch
**Sinan**. Port forwarding keeps the default `http://127.0.0.1:8081` usable on
the device. In the emulator, `http://10.0.2.2:8081` also reaches the host.
Open **Settings** to select an accessible project (or keep the manual
**Project id** fallback) and identity mode. When creating a task, choose a
project, load its nodes, select the node and choose Codex or Claude explicitly.

## Tests

Run these commands from `native/android`. The live checks require Python 3.10+.

```bash
scripts/build.sh test
scripts/build.sh :core:test --tests '*ApprovalPlannerTests*'
python3 scripts/live_dev_stack.py
```

The JVM tests cover API, validation, state, presentation, project-registry
discovery, task execution/approval metadata, Web deep-link URL
building/encoding and login helpers.
They also check authorization errors that a local stack with device scope
enforcement disabled would not produce.
The live script starts a disposable coordinator and web proxy on random
loopback ports. It tests the core against task, approval, control, handoff,
takeover, project-registry and audit endpoints using synthetic node receipts and workspace
bundles. Use `--coordinator-port` and `--web-port` to select ports, `--timeout`
to set the Gradle timeout and `--keep-logs` to retain the temporary directory.

### Headless emulator smoke test

On Apple Silicon with hardware virtualization, install the emulator and
the arm64 API 35 Google APIs system image, then use the debug APK.

```bash
scripts/setup-toolchain.sh --with-emulator
scripts/build.sh assembleDebug
python3 scripts/ui_smoke.py
```

The script creates a temporary AVD and dev stack, installs the APK, interacts
with Compose through `adb` and checks the UI hierarchy. It uses dev identity
and synthetic receipts. Use `--skip-dev-stack` for launch, error states and
Settings only. `--apk` selects a different APK. `--keep-avd` and `--keep-logs`
retain temporary state for debugging. Verify the takeover picker, confirmation
and handoff controls separately. These UI interactions are outside the smoke
test even though the core tests cover the state transitions.

Screenshots, UI dumps, logs and the run summary go to the ignored
`verification/ui-smoke/` directory. The script replaces that directory on
each run. If you override `--evidence-dir`, use a dedicated disposable path.
Review captures and logs for local details before sharing them.

## Configuration and identity modes

| Setting | Default | Notes |
| --- | --- | --- |
| Base URL | `http://127.0.0.1:8081` | Origin only (no path/query/credentials). Dev = web client proxy; trusted = Caddy edge. From an Android emulator, reach the host via `http://10.0.2.2:8081` or `adb reverse tcp:8081 tcp:<host web port>` (used by `ui_smoke.py`). |
| Identity mode | `dev actor` | `dev actor` or `trusted web login` |
| Dev actor | `actor:U7` | Sent as `X-Actor` only in dev mode; ignored in trusted mode |
| Project id | `P9` | Task list filter, create default and node directory; also the manual fallback when project discovery is unavailable |
| Auto-refresh | `3s` | 0 disables; 1–60s allowed; manual refresh always available |
| Login path | `/identity` | Loaded in the login WebView; must start with `/` |

Non-secret settings are stored as JSON under SharedPreferences
`com.agentconsistency.nodeclient.settings.v1` (key `settings_v1`, schema v1).
Corrupt JSON, unknown identity modes and future schema versions fall back to
defaults. There is **no cookie, token or secret field** in persisted settings;
`allowBackup="false"` keeps settings out of Android auto-backup.

**Dev mode** is loopback/local-development only: the web client must run with
`AC_IDENTITY_MODE=dev` and forwards the caller-supplied actor header to the
coordinator. In dev mode the web `/identity` document reports `mode: "dev"` and
no actor (the caller chooses it); the app sends the configured `X-Actor` and
rejects a trusted-header `/identity` response while configured for dev (and
vice versa) with an explanatory error instead of silently sending the wrong
headers.

**Trusted mode** assumes the deployment edge from `deploy/`: Caddy terminates
TLS, strips client-supplied identity headers (`X-Authenticated-*`, `X-Actor`,
`X-Node-*`), authenticates via oauth2-proxy + OIDC, and injects
`X-Authenticated-Subject` / optional `X-Authenticated-Projects` toward the web
client, whose `/api/v1/*` allowlist proxies to the coordinator. The Android
client is just another browser-like client of that edge: it never embeds IdP
client secrets and never sends identity headers itself. Trusted mode requires
HTTPS for non-loopback origins (plain HTTP is allowed only for loopback local
testing; `__Host-` secure cookies are not usable over plain HTTP).

## Request surface

The app only calls the browser-facing web client (dev) or Caddy edge
(trusted) origin; it never talks directly to the coordinator. Reads use the
same validated device identity as the rest of the client: dev mode sends
`X-Actor`, trusted mode sends only the edge `Cookie` and never `X-Actor`;
neither sends `X-Node-Id` or `X-Node-Token`, and reads do not send
`Idempotency-Key`.

- `GET /identity`, `GET /api/v1/health`
- `GET /api/v1/projects` **(PR1 project registry, added)** — accessible
  projects filtered by the coordinator for the caller's identity/claims
- `GET /api/v1/projects/{projectId}/nodes`
- `GET/POST /api/v1/tasks` (POST accepts the new optional execution/approval
  fields described below), `GET /api/v1/tasks/{taskId}`
- `GET /api/v1/approvals/{approvalId}`,
  `POST /api/v1/approvals/{approvalId}/decisions`
- `POST /api/v1/tasks/{taskId}/commands`, `POST /api/v1/tasks/{taskId}/takeover`,
  `POST /api/v1/tasks/{taskId}/goals`
- `GET /api/v1/tasks/{taskId}/context-manifests`

All responses tolerate unknown/extra fields; additive fields that are absent
or `null` decode as legacy defaults.

## Project discovery and selection

- **Accessible projects (`GET /api/v1/projects`)**: `NodeClientApi.fetchProjects`
  calls the browser-facing `/api/v1/projects` route through the same
  identity/validation/transport pipeline as `fetchNodes`. The coordinator
  already filters the list for the caller's identity and project claims, so
  the app never broadens access on its own. `ProjectSummary`/`ProjectListResponse`
  decode the bounded metadata only: `projectId`, `displayName`, `kind`
  (`git`/`folder`/`unknown`), `registered`, `sourceLabel`, `hostId`,
  `hostLabel`, `workerNodeId`, `workerOnline`, `gitRemoteIdentity`,
  `profileSummary`, `nodeCount`, `onlineNodeCount`, `createdAt`, `updatedAt`.
  Optional fields are nullable/defaulted, unknown fields are ignored and a
  blank `displayName` falls back to `projectId` (`displayLabel`). No Host
  absolute path is ever returned or displayed. Legacy node projects (nodes
  without a Host registration) appear with `registered: false`, `kind:
  "unknown"` and `workerOnline: null` so single-project deployments keep
  working. HTTP/transport/decode errors map through the normal `ClientError`
  pipeline; trusted `401`/redirect/HTML expires the session.
- **Settings → Projects**: shows accessible projects (display name, project id,
  host label, registered/legacy state, worker online/offline/unknown and node
  counts) with loading, empty and error/Retry states and a **Refresh** control.
  Selecting a row fills the Settings **Project id** draft field; no request or
  configuration change happens until **Save & apply**. The manual **Project
  id** text field stays available as a fallback (for example when discovery is
  unavailable, for another accessible id, or in dev/test setups). Saving a
  changed origin/mode (or dev actor) clears cached project discovery and
  reloads it; changing only the project id keeps the accessible list.
- **Create task → project picker**: the create form also lists accessible
  projects with **Refresh projects**. Selecting one updates `draft.projectId`,
  clears stale nodes and immediately loads nodes for the **draft** project
  through the explicit project override (`loadNodes(projectID)`), not the
  saved active project. Editing `projectId` manually also clears stale nodes
  and **Load nodes** fetches whatever id is in the field. The node list is
  only shown for the draft project; loading, empty and error states are
  distinct. The saved active project still drives the task list; **Save &
  apply** in Settings switches it.
- **Loading policy**: project discovery is lazy — it loads when entering
  Settings or Create task, on explicit Refresh, and after a successful Save &
  apply/reset. It is not part of `start()`, task auto-refresh or writes, so a
  project-list failure never blocks task/approval/control flows. A failed
  refresh keeps the last successful list and shows `projectsError`; sign-out,
  session expiry and origin/mode/dev-actor changes clear it. A newer project
  load or node load for another project supersedes an in-flight one, so a
  stale response cannot overwrite the current project's list.

---

## Trusted web login and cookie handoff

1. The user opens **Settings → Sign in** (or the list/detail sign-in prompt).
   `LoginScreen` hosts `WebLoginWebView` (Android `WebView`) loading
   `{edge}{loginPath}` (default `/identity`).
2. Caddy redirects the unauthenticated request to `/oauth2/sign_in`; the user
   authenticates with the IdP inside the WebView (redirects are followed
   normally inside the WebView).
3. After the IdP login, `/identity` returns JSON:
   `{"mode":"trusted-header","actor":"user:...","authenticated":true,
   "projects":["P9",...]}`. On each page load the client evaluates
   `document.body.innerText` and `WebLoginHandoff.identityFromJavascriptResult`
   accepts it only when `mode` is trusted, `authenticated` is true and the
   actor is non-empty; intermediate IdP pages are ignored and the WebView keeps
   waiting.
4. `CookieManager.getCookie(loginUrl)` returns the cookies applicable to the
   edge login URL. `WebLoginHandoff.cookieHeader` → core
   `CookieHeaderBuilder.fromRawHeader` rebuilds a validated `Cookie` header
   (RFC 6265 cookie-name/value checks; malformed pairs dropped). The raw
   header is treated as belonging to the edge origin only.
5. The app verifies the header with `GET /identity` using the `Cookie` header.
   Only if the edge confirms trusted mode, authenticated subject and claims
   does the app accept the session and load tasks. The cookie header stays in
   memory only.
6. API calls in trusted mode send `Cookie` and **never** `X-Actor`. The
   `HttpURLConnection` transport has no cookie jar, no cache and
   `instanceFollowRedirects = false`: an edge `3xx` redirect, `401`, or an HTML
   sign-in page is mapped to `unauthenticated`, which clears the in-memory
   session and shows a sign-in prompt.
7. **Forget session** clears the in-memory cookie/identity and session-scoped
   UI state. Android WebView's own cookie store is system/app-private managed
   and may keep the oauth2-proxy SSO cookie until it expires or the user signs
   out at the edge; the next Sign in can then complete without re-entering
   credentials. The app never writes cookies to SharedPreferences or project
   files and never logs cookies, tokens or headers.
8. WebView hardening: JavaScript and DOM storage enabled for the IdP login;
   file/content access disabled; mixed content `NEVER_ALLOW`; popups/multiple
   windows disabled; non-`http(s)` navigations (for example `intent://`,
   `file://`) are blocked; default TLS certificate validation is kept; WebView
   debugging is not enabled. The login WebView is destroyed when leaving the
   screen.

The cookie handoff relies on `CookieManager.getCookie(edgeUrl)` for domain
filtering. Test sign-in, session expiry and sign-out with the
[configured trusted edge](../../deploy/README.md) and identity provider
separately. The development smoke test bypasses WebView login.

## Tasks, approvals and controls

- **List enrichment**: only phases `WAITING_DECISION` and `AWAITING_ACCEPTANCE`
  are fetched via task detail to compute pending approvals. A detail failure
  for one row marks that row “Approvals unavailable” instead of failing the
  list; authentication failures propagate and prompt sign-in.
- **Approval card**: state/executable badges, remaining time, bound digest and
  bound facts, **advisory workspace preview** (separate from generic bound
  facts), recorded decision, optional reason. Options come from the server's
  `choices` list in server order; unknown or kind-mismatched choices are shown
  disabled. Actions are disabled unless the approval is `PENDING`,
  `executable`, and no request is in flight. Every supported choice requires a
  confirmation dialog describing its effect. Preview presence/malformed state
  never changes these gates or the A3 payload.
- **Decision request**: uses the loaded snapshot's `taskRev`, `approvalRev` and
  `boundDigest`; local preconditions reject non-pending, non-executable,
  unknown or kind-mismatched choices before any network call. The idempotency
  key is deterministic per approval snapshot + choice (safe retry on transport
  failure; a new snapshot yields a new key).
- **After submission**: no local state is flipped. The client re-fetches task
  detail and the list; the decision banner is rendered from the A3 response and
  the authoritative task phase/approvals/control are shown from the refreshed
  task. On `409`/`410`/`412` the error plus recovery hint is shown and the task
  and list are refreshed; on `401`/redirect/HTML the session is cleared and
  sign-in is requested. A rejected/stale decision never shows an “approved”
  state.
- **Latest control** (read-only projection, plus P4 actions below): the detail
  screen shows the latest control command, native receipt and a phase-aware
  explanation:
  - `STOPPING` + pending control → “not confirmed yet”; `UNSUPPORTED` /
    `REJECTED` / `UNKNOWN` / `EXPIRED` → explicitly unconfirmed and retry is
    offered; the task is never presented as cancelled;
  - `CANCELLED` + `APPLIED` receipt → confirmed cancellation;
  - `WAITING_DECISION` + `REQUEST_REPLAN` pending/APPLIED/degraded → explained,
    with the need for a P3 goal revision (available in this app);
  - `STEER_RUN` (soft active-turn steer) → dedicated queued/delivered/rejected/
    unsupported/unknown/expired wording from `nativeReceipt`; it is
    never treated as a stop/cancel or as goal approval/execution proof, and a
    newer stop/cancel/replan replaces it as `latestControlCommand`;
  - other phases → phase-specific guidance.
- **Choice semantics** (mirrors the coordinator/web client):

| Approval | Choice | Server-confirmed effect | Client presentation |
| --- | --- | --- | --- |
| CORRECTION | `CORRECT` | task → `CORRECTING`, `CORRECT` command queued | “Correction approved”; node applies within scope |
| CORRECTION | `REPLAN` | task stays `WAITING_DECISION`, `REQUEST_REPLAN` control queued | “Replan recorded”; revise goal (P3) |
| CORRECTION | `REQUEST_REVISION` | no command; task stays `WAITING_DECISION` | “Revision requested”; revise goal (P3) |
| CORRECTION | `CANCEL` | task → `STOPPING`, `CANCEL_RUN` queued | “Cancel requested — **not cancelled yet**”; `CANCELLED` only after node `APPLIED` receipt |
| FINAL | `ACCEPT` | task → `DONE`, run closed | “Accepted — task DONE” |
| FINAL | `RETURN` | task → `RUNNING`, `RETURN_FOR_REVISION` queued | “Returned for revision” |

- **P4 controls** (enabled only with a current run and exposed `currentRunEpoch`,
  with a fallback to current-run approval bound facts for older projections):

| Task phase | Offered controls |
| --- | --- |
| `PREPARING`, `RUNNING`, `CORRECTING`, `VERIFYING`, `AWAITING_ACCEPTANCE` | `REQUEST_STOP`, `CANCEL_RUN` |
| `HOLDING`, `WAITING_DECISION` | `REQUEST_STOP`, `CANCEL_RUN`, `REQUEST_REPLAN` |
| `STOPPING` with in-flight control (`PENDING`/`DELIVERED`/`ACCEPTED`) or `APPLIED` | none (explained) |
| `STOPPING` with degraded latest (`UNSUPPORTED`/`REJECTED`/`UNKNOWN`/`EXPIRED`) or none | **Retry stop**, **Retry cancel** |
| `QUEUED`, `DONE`, `CANCELLED`, `BLOCKED`, `FAILED` | none (explained) |

  A P4 request sends `expectedTaskRev`, `runId`, `epoch`, `kind` and a non-empty
  `reason`; the default reason is `android client: <action>` (retry:
  `android client: retry <action> after <status>`), and an optional user reason
  is trimmed/validated. Idempotency keys are deterministic per snapshot
  (`androidclient-control:<taskId>:<kind>:<rev>:<runId>:<epoch>`) and per retry
  attempt (`androidclient-control-retry:<...>:<latestCommandId>`), so a
  transient replay reuses the key while a new attempt gets a new key. HTTP 202
  is shown as “Stop/Cancel requested — not cancelled yet” or “Replan requested”
  and followed by a detail/list refresh; only a refreshed `CANCELLED` with an
  `APPLIED` receipt is presented as cancelled. Local validation mirrors
  documented rejections: `CONTROL_IN_PROGRESS`, `CONTROL_NOT_RETRYABLE`,
  `INVALID_TASK_STATE`, `NO_ACTIVE_RUN`, `EPOCH_UNAVAILABLE`; server
  `REV_CONFLICT`/`RUN_CONFLICT`/`EPOCH_STALE`/`CONTROL_*` errors show an
  actionable error and refresh when the state may have changed.
- **P4 steer (`STEER_RUN`, soft)** is separate from the hard-control table
  above: it never appears in the stop/cancel/replan options or retry list, and
  a pending/terminal steer never blocks stop/cancel/retry. It has its own Steer
  card, allowed only in `PREPARING`/`CORRECTING`/`RUNNING`. The Steer card is disabled while a hard control is in flight or a
  steer is already in flight; stop/cancel remain available while a steer is
  pending.
- **Create task (P2)**: local validation of identifiers + goal (required
  fields, clause polarity/subject, acceptance/source refs, duplicates); client
  id is the idempotency identity (`androidclient-task:<clientTaskId>`); after
  success the task detail opens and the list refreshes. `KEY_REUSED` is shown
  with guidance to generate a new client task id and retry; a fresh client task
  id is prepared for the next create.
- **Task execution and approval policy fields** (optional, additive P2
  fields):

| Field | Values / default | Wire behavior |
| --- | --- | --- |
| `deliveryType` | `code` (default) or `analysis` | Sent only when non-default (`analysis`); omitted for `code`/legacy |
| `workspaceMode` | `auto` (default), `isolated_copy` or `git_worktree` | Sent only when non-default; omitted for `auto`/legacy |
| `developmentSession` | optional; trimmed, `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` (1–64 chars) | Sent only when non-empty; blank is omitted |
| `approvalPolicy` | maker-checker toggle + required approvals 1..5 (default off / 1) | Sent only when maker-checker is on: `{makerChecker:true}` for 1, `{makerChecker:true, requiredApprovals:2..5}` otherwise |

  Defaults preserve legacy behavior: `code`, `auto`, no session, maker-checker
  off; a default request still encodes only the original eight fields.
  `CreateTaskScreen` offers radio options for delivery/workspace, an optional
  session field and a maker-checker switch with a 1–5 required-approvals
  stepper (disabled/off resets the quorum to 1). Local validation mirrors the
  server rules and collects all issues: enum membership; session pattern;
  session requires `code` delivery and cannot be combined with
  `isolated_copy`; `analysis` delivery cannot use `git_worktree`;
  `requiredApprovals` must be 1..5; `requiredApprovals > 1` requires
  maker-checker on. `TaskCreatePlanner.validate` and
  `NodeClientApi.validateCreateRequest` both enforce the same rules before any
  network call. The coordinator/node workspace policy remains authoritative
  for node capability limits (`WORKSPACE_MODE_UNAVAILABLE`,
  `WORKSPACE_SESSION_UNAVAILABLE`) and failures are shown without optimistic
  state; the form and client task id are kept for retry (same key + changed
  payload → `KEY_REUSED`). `TaskAccepted.developmentSession` is decoded when
  the coordinator assigns/reports one.
- **Task detail metadata**: Q1 `deliveryType`, `workspaceMode` and
  `developmentSession` are decoded with null/absent tolerance and shown in the
  task header as **Delivery**, **Workspace** and **Session** rows. Legacy tasks
  show `code (default)`, `auto (default)` and `—` respectively; unknown
  additive fields are ignored. All existing detail fields and actions are
  unchanged.
- **Web-only evidence and outputs deep link**: full Q10 evidence bundles, Q13
  evidence artifacts, SOP/evidence and output views, outputs/landing and the
  scenario-pack wizard remain **Web-only**. Project write-back status,
  bounded conflict paths and explicit **Retry apply** are shown natively on
  task detail. The core `TaskWebLinks` helper
  builds the task-specific Web URL
  `<origin>/?project=<projectId>&task=<taskId>&tab=evidence` with UTF-8
  percent-encoded query components (spaces as `%20`, e.g. `/` → `%2F`) from a
  validated origin; blank or control-character project/task ids and invalid
  origins are rejected. Task detail shows an **Evidence & outputs (Web
  console)** card with the deep link and an **Open evidence & outputs in Web
  console** button that opens the system browser/WebView via
  `LocalUriHandler.openUri` (errors are shown in the card). The Evidence & SOP
  tab id is `evidence` (other Web tab ids: `overview`, `approvals`, `goal`).
  In trusted mode the browser may ask you to sign in to the edge again; the
  app never shares its WebView session cookie. The link is outbound only — the
  app has no inbound deep links and does not fetch Q10/Q13/SOP/output views
  natively. The Android app still shows only Q6 context-manifest summary
  metadata.
- **Choose a tool for this project.** **Load nodes** uses the draft project
  ID. Select a node and then choose the matching harness. Selecting a node
  fills its ID and capability reference only. The app keeps an explicit
  selection and blocks a mismatched route. The built-in `codex` and `claude`
  options still support legacy manual routing without a directory.
- **Additional tools.** An online P1 node must advertise a harness ID,
  capability reference and a read or write action. A read-only node requires
  `READ_ONLY` and `"allow": []` in Goal JSON. Choosing its tool narrows the
  mode without deleting existing clauses. Switching tools never enables
  writes automatically. Each worker's permissions are checked separately.
  Before submitting a request for an additional tool, the client refreshes
  P1 for the selected project, harness and mode. If that worker no longer
  matches, reload the nodes and review the selection. The app sends no P2
  request in that case.
- **Check the output after acceptance.** A `DONE` task shows the worker's
  local export report, including file and deletion counts when available,
  or explains why export was skipped or failed. A missing, malformed or
  mismatched Q1 `outputReceipt` shows **Export unconfirmed**. **Check in Web
  console** opens the task overview for verification. Acceptance and local
  export leave the merge status unknown. The Android app does not export,
  download or merge files.
- **Project write-back is separate from the output receipt.** Q1
  `outputApply` reports whether accepted changes were applied to the project
  independently of the immutable output mirror receipt. A failed or
  conflicting apply displays its bounded relative conflict paths (at most 20)
  and, when eligible, an explicit **Retry apply** button. The button queues a
  lease-less, record-only `RETRY_OUTPUT_APPLY` command with a deterministic
  idempotency key; HTTP 202 only queues it, so the app reloads Q1 and reads the
  refreshed `outputApply` / `latestOutputApplyRetry` projections. The app never
  retries automatically and never writes files to the project itself.
- **Errors**: normalized `ClientError` maps transport/timeout/401/403/404/409/
  410/412/422/5xx/redirect/HTML/malformed JSON into actionable messages with
  recovery hints; `COORDINATOR_UNAVAILABLE`, control/approval and
  takeover/handoff codes have specific hints. Auto-refresh is silent (keeps
  last data on failure) while manual refresh and writes surface errors.

### Run handoff (advisory; Q1 `latestHandoff`)

- **Source/visibility**: the "Run handoff (advisory)" card decodes Q1
  `TaskDetail.latestHandoff` for the current run. It is hidden (renders
  nothing) when `latestHandoff` is absent/null — the first run, while the task
  is `QUEUED` after P3/takeover before the new `START_RUN` is claimed, or when
  no `run_handoffs` row matches `currentRunId`. `GET /v1/runs/{runId}/handoff`
  (Q7) is **not** called by the app; older handoffs are not shown.
- **Rendered fields**: prior → new run/epoch/goal version, `handoffId`,
  `priorWorkspaceRev`, prior bundle id/ref/artifact/eligible/digest, prior
  assertion summary (`total`/`PASS`/`FAIL`/`UNKNOWN`/`missing` + bounded
  `missingAssertionIds`), prior approvals (up to 16: kind/state/choice/
  approvalId/decisionRef/approvalRev/createdAt/updatedAt), manifest count and
  digests (up to 32), prior/new instruction refs, unresolved effect refs (up to
  32), `handoffDigest`, `createdAt`, and the `truncated` flag. `derived`,
  unknown and raw fields (workspace content, diffs, prompts, raw manifests,
  assertion actual/expected values, approval `boundFacts`/preview, tokens,
  secrets) are never read or copied into the model/UI.
- **Bounds and malformed input**: display caps mirror the web client (16
  approvals, 32 manifest digests, 16 missing assertion ids, 32 unresolved
  effects, 256-char refs, 128/64/32-char fields) with explicit "bounded display"
  notices and a `truncated` badge; long fields are cut with `…` and a notice.
  Missing required fields render as `—` with a notice; non-array/non-object
  sub-fields degrade best-effort; malformed approval entries are omitted; a
  non-object `latestHandoff` shows "Run handoff unavailable: malformed handoff
  data (…) … task controls are unaffected" and renders no fields. A handoff
  whose `toRunId` differs from `currentRunId` still renders but adds an
  explicit mismatch notice ("advisory prior-run context only").
- **Advisory only**: the card states that the handoff never grants write
  permission, expands allow policy or overrides P0/hard guard/deny rules, and
  that P0, the current goal, approval and A4 remain authoritative. The handoff
  never gates or enables takeover, approvals, controls or steer.
- **Limits**: current-run summary only (no Q7/history, no raw evidence/
  artifacts); the coordinator's `handoffDigest` is displayed but not
  independently re-verified by the app; old entries beyond 32/16/32 caps are
  only summarized by count/notices.

### Run takeover (P6, same node or cross-node) and progress

- **Contract scope**: P6 (`POST /api/v1/tasks/{taskId}/takeover`) is a
  user-only, F25 creator-only endpoint; node credentials (`X-Node-*`) are
  rejected before body parsing. Same-node body: `{expectedTaskRev, runId,
  epoch, reason}` (no `targetNodeId`). Cross-node body: the same fields plus
  `targetNodeId` (non-empty, different from the current run node; a target
  equal to the current node is normalized by the app to the exact same-node
  body). Unknown body fields → `400 INVALID_REQUEST`. The target must exist in
  the task's project and be online (coordinator online window, default 120s,
  P1 exposes `online`); unknown/foreign/offline → `409 TARGET_NODE_UNAVAILABLE`
  with no side effects. Same-node 202: `{taskId, fromRunId, targetNodeId,
  commandId, phase:"QUEUED", taskRev, goalVersion, reason}` (no
  `takeoverId`/`state`; `commandId` is the target `START_RUN`). Cross-node 202
  adds `takeoverId` and `state:"EXPORT_PENDING"` (`commandId` is the
  `EXPORT_WORKSPACE` command). Cross-node relay: the source node claims the
  export command without a lease and confirms a record-only receipt, uploads
  the workspace archive (`POST /v1/takeovers/{id}/workspace-bundle`, source
  node only) → takeover `READY` + target `START_RUN`; only the target node may
  download the bundle and claim the `START_RUN` → `CLAIMED` + `toRunId` and a
  Q1 `latestHandoff` from the closed run; terminal `START_RUN` receipts clear
  the stored archive (metadata kept) and a failed export/claim marks the
  takeover `FAILED` and the task `BLOCKED` fail-closed. Q1 also exposes
  `currentRunNodeId` and `latestTakeover` (`TakeoverProjection`); the Q7
  handoff endpoint remains unused.
- **Target node selection**: while the task is safe, the card fetches project
  nodes from P1 `GET /api/v1/projects/{projectId}/nodes` (auto-loaded once per
  project on entering a safe phase; **Refresh nodes** re-fetches). The default
  is **Same node — fork workspace**; every other project node is offered as
  `Target node <id> — workspace bundle transfer · online|offline|online status
  unknown · last seen <...>`. The current node (`currentRunNodeId`, falling
  back to `latestTakeover.sourceNodeId` and the locally tracked queued source)
  is excluded. Offline nodes are shown but disabled; unknown/absent `online`
  stays selectable best-effort. With no other nodes only same-node is offered;
  a nodes fetch error shows a notice and keeps same-node usable; loading shows
  a loading row; no nodes/error/current-only never blocks same-node takeover.
  The selection persists while safe and resets to same-node after a new run,
  task switch, or when a refreshed node list marks the choice offline/removed;
  `TARGET_NODE_UNAVAILABLE` closes the confirmation, resets to same-node and
  refreshes task/list/nodes. There is no cross-project target.
- **Availability/gating**: the card is visible in `HOLDING`,
  `WAITING_DECISION` and `AWAITING_ACCEPTANCE` with a known run/epoch, while a
  locally queued takeover awaits its run, and while Q1 `latestTakeover`
  progress exists (including outside safe phases). Takeover is available only
  when there is no in-flight newest control/steer command
  (`PENDING`/`DELIVERED`/`ACCEPTED`), no control/steer request or takeover
  request in flight, no queued takeover, and no cross progress in flight
  (`EXPORT_PENDING`, `READY`, or `CLAIMED` without a current run). A historical
  `CLAIMED`/`FAILED` record does **not** block a new takeover once the task is
  safe again with a current run; `FAILED` is shown as fail-closed history. The
  UI guard is deliberately stricter than the coordinator: the server allows
  takeover in a safe phase and expires in-flight steer/control/replan commands,
  while the app asks the user to wait for controls to settle.
  Stop/cancel/replan, P3, steer and approval flows are not re-gated by takeover.
- **Adaptive confirmation**: "Take over run (new thread)" opens a modal dialog
  whose copy depends on the selected target (the picker/Refresh nodes are
  disabled while it is open). Same-node: closes the current run and queues a
  NEW run/thread on the same node as a **fork** of the current workspace (no
  bundle export; the default same-node path needs no target-node picker),
  goal version unchanged, approvals superseded, controls expired, creator-only
  (F25), not complete until the node claims the new `START_RUN`. Cross-node:
  closes the current run and queues a CROSS-NODE takeover (source node
  exports → uploads to coordinator relay → target node imports before a NEW
  run/thread), naming source/target node and target status/lastSeen (or "not
  in the loaded project node list; the coordinator will validate
  availability"), progress `EXPORT_PENDING → READY → CLAIMED`, failure →
  `BLOCKED` fail-closed, and that bundle bytes/archives are never shown. Both
  require the checkbox and a trimmed reason (1..1000 chars, no NUL; empty/
  whitespace-only/NUL/overlong rejected locally with no POST; no default
  reason); `Cancel` closes without sending. A task rev/run/epoch/control change
  while open invalidates the dialog with a notice. `TARGET_NODE_UNAVAILABLE`
  closes the dialog, resets the target to same-node and shows the failure;
  `FORBIDDEN`/`NODE_FORBIDDEN` keep the dialog, reason and checkbox;
  state/conflict errors refresh and invalidate the open dialog (details in the
  global error banner).
- **Request/idempotency**: same-node keys are unchanged
  (`androidclient-takeover:<taskId>:<rev>:<runId>:<epoch>:<latestCommandId>:<fnv64>`
  over `{taskId, expectedTaskRev, runId, epoch, reason, latestCommandId}`).
  Cross-node keys include the normalized target
  (`androidclient-takeover:<taskId>:<rev>:<runId>:<epoch>:<targetNodeId>:<latestCommandId>:<fnv64>`
  over the same payload plus `targetNodeId`), so changing the target yields a
  new key. Dev mode sends `X-Actor`; trusted mode sends only the edge `Cookie`;
  neither sends `X-Node-Id`/`X-Node-Token`. Same-key/payload replay returns the
  cached 202 (also after the task became `QUEUED`); changed body with the same
  key → `KEY_REUSED`; a new key while `QUEUED` → `INVALID_TASK_STATE`.
- **202 is queued, not complete**: same-node shows "Takeover queued — task is
  QUEUED at rev N; goal vG unchanged. Awaiting new START_RUN on node X (new
  run/thread from <fromRun>; command <id>). This is not complete; the run
  handoff card appears after the node claims the new run." Cross-node shows
  "Takeover queued — task is QUEUED at rev N; goal vG unchanged. Cross-node
  takeover <id> is EXPORT_PENDING: source node S must export the workspace
  bundle and upload it for target node T (export command <id>). This is not
  complete yet; awaiting workspace export/relay and the target node's new
  START_RUN; the run handoff card appears after the target node claims it."
  The app then refreshes task/list; only the refreshed projection is
  authoritative (`QUEUED` rev+1, unchanged goal, `currentRunId`/
  `currentRunEpoch`/`currentRunNodeId` null, old run closed, approvals
  `SUPERSEDED`, in-flight commands `EXPIRED`, `latestHandoff` null, export or
  target `START_RUN` pending). No optimistic phase/run/handoff/progress is
  shown. Cross progress from Q1 `latestTakeover` supersedes local queued
  tracking; the local cross banner stays for `EXPORT_PENDING` and retires when
  progress moves to `READY`/`CLAIMED`/`FAILED` (same-node keeps its dismissible
  banner until dismissed/cleared). The locally tracked queued state clears once
  the new run appears (`currentRunId` non-null and different from `fromRunId`)
  or Q1 progress takes over. On refresh after the target claims `START_RUN`,
  the task shows the new run on the target node (`RUNNING` after `APPLIED`)
  and the Run handoff card renders from the closed run; the takeover card hides
  as an action in `RUNNING` while historical progress stays visible.
- **Progress (`latestTakeover`)**: Q1 progress is read-only and authoritative:
  `EXPORT_PENDING` (source → target, export command; task `QUEUED`, not
  complete), `READY` (bundle digest/size + target `START_RUN` queued; not
  complete), `CLAIMED` (target node, new run `toRunId`, start command; "not
  task completion or approval", see handoff), `FAILED` (error + task `BLOCKED`
  fail-closed; no new run; relay did not complete). The card state text
  mirrors these and is `PENDING` for progress, `ERROR` for `FAILED`; unknown
  states assume no completion; malformed `latestTakeover` shows a warning
  without blocking a safe-phase takeover. `takeoverId`, task, from run/epoch/
  goal, source/target nodes, export/start command ids, `toRunId`, bundle
  digest and size (`N bytes`), error, reason and timestamps are shown; bundle
  archive bytes, base64 blobs and unknown fields are never decoded or rendered.
  A `taskId` mismatch adds an advisory notice.
- **Errors and refresh**: `INVALID_TASK_STATE` (active phases report "cancel/
  stop before takeover"; repeat while `QUEUED`), `REV_CONFLICT`,
  `RUN_CONFLICT`, `EPOCH_STALE`, `KEY_REUSED`, `NO_ACTIVE_RUN`,
  `NO_NODE_TARGET` and `TARGET_NODE_UNAVAILABLE` → explicit notice + task/list
  refresh; `TARGET_NODE_UNAVAILABLE` also refreshes project nodes and resets
  the picker to same-node; `FORBIDDEN`, `UNAUTHENTICATED` and `NODE_FORBIDDEN`
  → notice without refresh; `400 INVALID_REQUEST`, local validation/gating and
  known-offline targets → notice without network/refresh. Local gating uses
  `INVALID_TASK_STATE`, `NO_ACTIVE_RUN`, `EPOCH_UNAVAILABLE`,
  `CONTROL_IN_PROGRESS` and `TARGET_NODE_UNAVAILABLE` (offline). A repeat while
  `EXPORT_PENDING`/`READY` is rejected locally as "already in progress".
- **Limits**: cross-node targets must be online in the same project; the
  coordinator online window determines availability; bundle archive transport
  is relayed through the coordinator and never displayed in the app; takeover
  is not a cancellation/approval and does not roll back already-written files;
  pending approvals are superseded and in-flight controls expired server-side;
  a failed export/import/claim blocks the task fail-closed (no automatic
  resume/retry of the same takeover; a new takeover requires the task to be
  safe again); the new run starts only when the target node claims the
  `START_RUN`; only the creator subject may take over; the app tracks only its
  own queued 202 until Q1 progress/new run arrives, so a process restart loses
  that local queued notice (task/Q1 state remains authoritative); historical
  `CLAIMED`/`FAILED` progress is visible but does not block a new safe-phase
  takeover, and there is no takeover history endpoint in the UI.

---

## Goal revision (P3) and context audit (Q6)

### P3 goal revision

- **Eligibility**: only tasks in `HOLDING` or `WAITING_DECISION` expose
  "Revise goal (P3)" and pass local validation. Other phases show an
  explanatory unavailable notice and the submit action stays disabled; the
  editor is read-only for the goal/rev fields. (The server enforces the same
  phase rule and returns `INVALID_TASK_STATE` otherwise.)
- **Draft prefill**: `expectedTaskRev = task.rev`, `parentGoalVersion =
  task.goalVersion`, `goalText` = pretty-printed current goal with the old
  `digest` removed (or the sample goal if the projection lacks one), and
  `reason` suggested only when the latest CORRECTION approval is `DECIDED` with
  choice `REPLAN` ("Replan requested via correction approval") or
  `REQUEST_REVISION` ("Revision requested via correction approval"); otherwise
  the reason starts empty and is required.
- **Request**: `POST /api/v1/tasks/{taskId}/goals` with
  `{expectedTaskRev, parentGoalVersion, goal, reason}`. P3 is a **user
  endpoint**: dev mode sends `X-Actor`; trusted mode sends the edge `Cookie`
  and never `X-Actor`; neither sends `X-Node-Id`/`X-Node-Token`. The
  `Idempotency-Key` is `androidclient-goal:<taskId>:<expectedTaskRev>:
  <parentGoalVersion>:<fnv1a64>` where the digest is over canonical compact
  JSON of `{expectedTaskRev, parentGoalVersion, reason, goal}` (object keys
  sorted recursively; array order preserved). Identical retries replay safely;
  any payload change yields a new key, and reusing a key with a changed payload
  returns `KEY_REUSED`.
- **Local validation** (all issues collected): eligible phase; draft task id
  matches the loaded task; `expectedTaskRev` is a non-negative integer;
  `parentGoalVersion` non-empty without control characters; required `reason`
  without control characters (newlines/tabs allowed); full goal parse +
  `GoalValidator`. Stale rev/parent values are deliberately **not** rejected
  locally so the server can return explicit conflict codes.
- **Conflicts / failures** (`GoalRevisionPlanner.failure`, surfaced in the
  editor; the controller refreshes detail+list for `shouldRefresh` codes and
  returns the refreshed snapshot):

| Code | Notice | Refresh task/list |
| --- | --- | --- |
| `REV_CONFLICT` (409) | “Conflict (REV_CONFLICT): the task revision changed… review the current revision and submit again.” | yes |
| `GOAL_VERSION_CONFLICT` (409) | “Conflict (GOAL_VERSION_CONFLICT): the parent goal version is not the current version… review the current goal and submit again.” | yes |
| `INVALID_TASK_STATE` (409) | revision requires `HOLDING` or `WAITING_DECISION` | yes |
| `KEY_REUSED` (409) | idempotency key reused with a different payload; review and submit again | yes |
| `FORBIDDEN` (403) | not authorized to revise this task's goal | no |
| `RUN_NOT_FOUND` / `NO_NODE_TARGET` | refresh and check phase/node | yes |
| other | user-facing message + recovery hint | on stale conflict |

- **No auto-overwrite of drafts**: after a conflict refresh the editor updates
  only the `expectedTaskRev` / `parentGoalVersion` guards from the refreshed
  snapshot (so a retry is possible) and keeps the user's edited goal text and
  reason. Explicit **Sync snapshot**, **Reset goal to current** (keeps the
  reason), **Sample goal** and **Format JSON** actions are available. Background
  auto-refresh while the editor is open never replaces draft fields; it only
  shows a "Task snapshot changed" notice with those actions.
- **No optimistic revision or run start**: after HTTP 202 the task/list (and
  Q6 summaries) are re-fetched and a banner is shown from the server response:
  “Goal revised to vN — Task rev R, phase QUEUED: START_RUN command C queued.
  Previous goal vM; pending approvals were superseded and in-flight commands
  expired. The node will start a new run at goal vN; the new run/epoch exists
  only after the node claims START_RUN.” The editor closes and the refreshed
  task shows `QUEUED`, `goalVersion N`, `currentRunId = null`. The next
  `run-2`/`epoch-2` appears only after the node claims `START_RUN` and the task
  is refreshed. A failed P3 never shows a success banner.
- **Server effect** (documented by the coordinator): a successful P3 closes
  the current run, expires in-flight commands, supersedes pending approvals,
  raises `goalVersion`, queues a new `START_RUN` and moves the task to `QUEUED`
  with `currentRunId = null`; the next node claim creates the new run/epoch.
  P3 from `WAITING_DECISION` with a pending CORRECTION approval therefore
  supersedes that approval and queues the next run.

### Q6 context audit

- **Endpoint**: `GET /api/v1/tasks/{taskId}/context-manifests` with optional
  `limit` (1–100, default 100), `runId` filter and opaque `afterCursor`. It is
  a user read: same identity headers as task reads (dev `X-Actor`, trusted
  `Cookie`), never `X-Node-Id`/`X-Node-Token`, no `Idempotency-Key`,
  `Cache-Control: no-store`. Authorization follows task read access; the edge
  / web allowlist must expose this route in trusted deployments.
- **Summary-only fields decoded and retained**: `manifestId`, `taskId`,
  `runId`, `commandId`, `goalVersion`, `p0Digest`, `manifestDigest`,
  `createdAt`, `planRef`, `renderer` (`"name version"`),
  `tokenEstimate` (`"N tokens (method)"`) + numeric value, and counts of
  `includedEvidence` / `omittedEntries` / `summarySources`. The raw arrays are
  counted and **discarded during decoding**, so evidence refs/contents, cookies
  and tokens never enter client state, logs or UI. A test fixture embeds raw
  refs, a fake `session-cookie` and `Bearer` text and proves none appear in
  decoded/serialized summaries; serializing a summary writes only summary
  fields and counts (no `manifest`/raw arrays).
- **Ordering**: the API returns insertion order (oldest first); the client
  stores/display **newest first** (`ContextAudit.newestFirst`). A "Load more"
  batch (newer pages) is prepended (`ContextAudit.mergeNewestFirst`).
- **Bounded pagination**: `TaskQueryService.loadContextManifests` fetches a
  batch of up to `maxPages` pages (default `ContextAudit.MAX_PAGES_PER_BATCH =
  5`, i.e. ≤ 500 records per initial load/refresh/Load more) starting from the
  given cursor and returns `items` (oldest-first), `pages`, `nextCursor`,
  `hasMore` and `cursorStuck`. Non-advancing or repeated cursors stop the batch
  without duplicating rows, set `cursorStuck` and disable Load more; a page
  that reports `hasMore=true` without a cursor also disables Load more. A
  failed Load more keeps existing summaries, shows a warning notice and remains
  retryable with the same cursor.
- **UI**: task detail "Context & audit (Q6)" section with Refresh, loading,
  empty, error/Retry states, count/newest-first/updated meta, summary cards
  (badges + summary rows), bounded-view notice, and a Load more button while
  the cursor advances and `hasMore` is true. `403 FORBIDDEN` shows an
  authorization/allowlist hint (task creator, matching project claim, assigned
  node, and the web/edge route allowlist); `404` shows a removed-task/allowlist
  hint. Audit failures never block task detail.
- **Refresh behavior**: audit summaries load on task selection/detail switch
  and reload on explicit Refresh, manual detail refresh, and after a successful
  P3; silent auto-refresh does not re-poll Q6. Switching tasks resets the audit
  list and cursor. The API/service support the `runId` filter; the UI currently
  displays all runs for the task (no run-filter selector).

---

## Approval workspace preview (A1/A2) and active-turn steer (P4 STEER_RUN)

### Approval workspace preview (A1/A2)

- **Placement/scope**: `approval.boundFacts.preview` on a CORRECTION (A1) or
  FINAL (A2/E2) approval is decoded and rendered inside the approval card as a
  read-only **Workspace preview (advisory)** section. Preview data is advisory
  UI/audit information only: it never changes approval state, executability, A4
  validation or the A3 decision request, and raw preview JSON is excluded from
  generic bound facts.
- **Summary-only models**: `WorkspacePreviewView` retains only known fields
  (`schemaVersion`, `workspaceRev`, optional `baselineDigest`, `generatedAt`,
  `previewDigest`, `fileCount`, node/per-file `truncated`, `redactions` count,
  bounded `files`, computed `+`/`-` for displayed files, warning/protected counts
  and notices). Unknown top-level/file keys (for example `cookie` or `token`)
  are ignored and never copied into models or rendered helpers; redaction labels
  are reduced to a count. Raw preview JSON stays untouched on
  `Approval.boundFacts` (it is covered by `boundDigest`) but is not dumped by
  `TaskPresentation.boundFacts`.
- **File rows**: path (≤512 chars), status (≤64; `ADDED`/`MODIFIED`/`DELETED`/
  `RENAMED` or a server value), non-negative integer additions/deletions
  (invalid → 0 + field notice), `binary`, `protected`, `outsideAllow`,
  per-file `truncated` and a bounded diff excerpt. Malformed file entries are
  omitted or rendered best-effort with notices; protected/outsideAllow flags
  are advisory warnings only and never grant or deny permission.
- **Bounded diff excerpts**: the raw diff is hard-sliced before splitting
  (24,000 chars), CRLF/CR is normalized to LF, disallowed control characters are
  stripped (newlines/tabs kept), and output is capped at 60 lines / 12,000
  chars per file and 48,000 chars total; extra excerpts are omitted with an
  explicit notice. Excerpts are **collapsed by default**; tapping
  `Show diff excerpt (+A / -D)` expands a monospace block. Binary files never
  display diff content. Compose renders text literally, so markup such as
  `<script>`/`<title>` is shown as text and never interpreted.
- **Summary rows & badges**: `Workspace rev`, `Preview digest` (`—` when omitted
  on A1), `Generated at`, `File count` (`N (showing M)` when bounded),
  `Additions`, `Deletions`, `Truncated`, `Redactions`, plus `Baseline digest` and
  `Schema version` when present. Badges: `schema vN`, `truncated`,
  `redactions: N`, `N warning file(s)`.
- **Notices (Preview notices)**: unsupported `schemaVersion`, missing
  `workspaceRev`/`generatedAt`, missing `previewDigest` on FINAL, invalid or
  mismatched `fileCount`, malformed entries/fields, file-list cap, diff cap,
  diff display budget, node truncation flag, `preview.workspaceRev` mismatch
  against `boundFacts.workspaceRev` (A4 revalidation remains authoritative),
  redactions, protected/outsideAllow flags.
- **Missing / malformed states**: absent or `null` preview shows “No preview
  available. The approval does not include a workspace preview; decisions and
  authorization are unchanged.”; a non-object preview or missing/non-array
  `files` shows “Preview unavailable: malformed preview data (<reason>) — No
  preview available. Decision buttons and authorization are unchanged.” Neither
  state alters `ApprovalPlanner` validation/options, executability or the A3
  body (only `choice`, `expectedTaskRev`, `expectedApprovalRev`, `boundDigest`,
  `reason`).
- **A4/F21 relationship**: the coordinator validates/binds the preview into
  `boundDigest` and A4 still revalidates `boundDigest`/`observedWorkspaceRev`;
  the preview is a human-readable baseline view, never a substitute for that
  check.

### Active-turn steer (`P4 STEER_RUN`, soft)

- **Eligibility & gating**: the Steer card is shown when the phase is
  `PREPARING`/`CORRECTING`/`RUNNING` or when `latestControlCommand` is a
  `STEER_RUN` (so the outcome stays visible after the turn ends, e.g. `HOLDING`,
  with input hidden/disabled). Input requires an active phase + known
  `currentRunId`/`currentRunEpoch` (or current-run approval epoch fallback), no
  in-flight steer (`PENDING`/`DELIVERED`/`ACCEPTED`), no hard control in flight,
  and no local write in flight. Stop/cancel remain available while a steer is
  pending; a hard control in flight disables steer; a newer stop/cancel/replan
  becomes `latestControlCommand` and visually supersedes the steer (the older
  steer stays readable through `GET /v1/commands/{id}` server-side).
- **Instruction validation**: raw character counter `N / 4000`; outer
  whitespace is trimmed; blank/whitespace-only, NUL and trimmed length >4000
  are rejected locally (no POST) with an inline Steer-card notice. Server
  instruction display is bounded to 1,000 chars with a total-length note and
  control characters stripped; markup is shown literally. `Send steer` posts
  directly (no confirmation dialog); `Clear` empties the editor and notice.
- **Request**: `POST /api/v1/tasks/{taskId}/commands` with
  `{expectedTaskRev, runId, epoch, kind: "STEER_RUN", instruction: <trimmed>,
  reason: "android client: steer active turn"}`. P4 is a user endpoint: dev
  `X-Actor`, trusted `Cookie`, never `X-Node-Id`/`X-Node-Token`. Deterministic
  `Idempotency-Key`:
  `androidclient-steer:<taskId>:<rev>:<runId>:<epoch>:<latestCommandId>:<fnv1a64>`
  over canonical JSON of the task/snapshot + exact payload; an identical
  transient retry replays, while a changed instruction/reason/rev/run/epoch/
  latest command yields a fresh key (so a second steer after a terminal one is a
  new command).
- **202 is queued, not delivered**: the response banner is titled “Steer
  queued” and states the command is `PENDING`, the task remains at the same
  phase/rev, no phase/run/lease/approval changed, and delivery is NOT yet
  confirmed. Delivery is shown only from the refreshed `latestControlCommand`.
- **Status projection** (`latestControlCommand.kind == STEER_RUN`; receipt
  reason/nativeRef/observedAt shown in the outcome; `Queued at <createdAt>`):

| Status | Steer card / latest-control presentation |
| --- | --- |
| `PENDING` | “Steer queued — not delivered yet”; “It is NOT delivered yet.” |
| `DELIVERED`, `ACCEPTED` | awaiting node receipt; delivery is not confirmed yet |
| `APPLIED` | “Steer delivered — node APPLIED receipt” (success); delivered to the active turn; not goal approval or execution proof; receipt reason shown |
| `REJECTED` | error; instruction was not applied (stale/ended/changed turn or F10 guard); receipt reason shown |
| `UNSUPPORTED` | warning; node/harness does not support native active-turn steering; no instruction delivered; receipt reason shown |
| `UNKNOWN`, `EXPIRED` | warning; delivery is not confirmed; receipt reason shown |

  `Latest steer instruction: …` is shown (bounded); the generic `Latest control
  command` card also labels `STEER_RUN` and shows the bounded instruction,
  `Queued at`, and native receipt.
- **Errors / refresh**: `STEER_IN_PROGRESS`, `CONTROL_IN_PROGRESS`,
  `INVALID_TASK_STATE`, `REV_CONFLICT`, `RUN_CONFLICT`, `EPOCH_STALE`,
  `KEY_REUSED` and `NO_ACTIVE_RUN` produce an explicit “Steer not sent (CODE)”
  notice plus the global error banner, refresh task/list, and keep the
  instruction for retry. `FORBIDDEN` shows a notice without refresh. Local
  validation/gating errors (instruction bounds, phase, no run/epoch,
  `CONTROL_IN_PROGRESS`, `STEER_IN_PROGRESS`) reject before any network call,
  show only the inline Steer-card notice, and do not refresh or set the global
  banner. A definitive 4xx ends the attempt; a retry after a terminal steer uses
  a new key.
- **No optimistic delivery**: the queued banner is never rewritten into a
  delivery claim; card/status/`controlSummary` derive solely from the refreshed
  task. `Steer` queueing changes no task phase/rev/run state/lease/approval and
  supersedes nothing; auto-refresh is suppressed while the steer POST is in
  flight.
- **Soft guidance vs hard boundaries**: steer never expands permissions, scope,
  allow/deny or P0, never approves/accepts a task or satisfies A4, and is ignored
  by stop-retry and in-flight-hard-control checks. The node may reject a stale
  steer (F10) and never auto-injects it into a later turn; a delivered steer may
  not stop an in-flight tool or roll back files. There is no steer history UI
  (only the newest `latestControlCommand`).

## Limitations

- Hold, event timelines, device pairing, raw evidence, workspace archive
  inspection and node administration are outside the Android app. Full Q10
  evidence-bundle and Q13 evidence-artifact views, SOP/evidence tabs,
  outputs/landing and the scenario-pack wizard remain Web-only; open a task's
  Evidence & SOP tab from task detail via the Web console deep link. Project
  write-back status, conflict paths and explicit retry stay available in the
  native task detail.
- The client shows the current goal, latest control and latest run handoff.
  It has no goal or steer history. Resolve a goal conflict by refreshing the
  revision and parent version, then reviewing the draft before resubmitting.
- Takeover targets must be online and in the same project. Source and target
  nodes perform export and import. The app cannot retry a stalled export or
  force a claim. Failure can leave the task blocked.
- Manifest pagination moves forward in batches of up to five pages of 100.
  Use **Load more** for additional records. Automatic refresh skips the audit.
- The debug build permits cleartext local development. Trusted sign-in
  requires HTTPS outside loopback. **Forget session** clears the in-memory
  API session and WebView may retain its own SSO cookies.
- The build produces a debug APK. Release signing, physical-device testing and
  full end-to-end authentication require separate validation. The app has no
  offline cache, push notifications, inbound deep links or localized UI; the
  evidence/output Web link is outbound only.
