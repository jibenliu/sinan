# Sinan for iOS

The SwiftUI client lets you browse accessible projects, create tasks with
execution and approval-policy options, revise goals, steer or stop runs,
review approvals and follow run handoffs. It supports same-node and
cross-node takeovers, worker output receipts and project write-back
conflicts/explicit retry, and opens web-only evidence and output views through
a task deep link. A macOS target shares the same screens and Swift core.
For managing a runner, use [Node Console](../macos/NodeConsole/README.md).

## Build and launch

Use Xcode with Swift 6 and the iOS Simulator and macOS SDKs. The deployment
targets are iOS 17 and macOS 14. Python 3.10+ runs the project generator and
local integration checks. Both app targets use the local `NodeClientCore`
Swift package.

From the repository root, build the apps and run the core tests.

```bash
cd native/ios
./Scripts/build.sh
```

The script regenerates `NodeClient.xcodeproj` from `App/Sources`, tests the
core, compiles the arm64 simulator target and ad-hoc signs the macOS app.
Use `--ios-only` or `--mac-only` for a single target. The `--clean` flag removes
the local `build/` directory first. Logs are in `build/logs/`. To regenerate
the project after adding Swift files, run `python3 Scripts/generate_xcodeproj.py`
from `native/ios`.

- For iOS, open `NodeClient.xcodeproj`, choose the `NodeClient` scheme and a
  simulator with a compatible runtime, then run the app. The build script
  produces `build/ios/Sym/Debug-iphonesimulator/NodeClient.app` without
  launching the simulator.
- For macOS, choose the `NodeClientMac` scheme or open
  `build/DerivedData/Build/Products/Debug/NodeClientMac.app`.

Start the [local stack](../README.md#connect-to-a-local-project) for development
or configure the [trusted edge](../../deploy/README.md). In **Settings**, select
the web base URL, identity mode, project (from **Accessible projects** or the
manual **Project id** fallback) and refresh interval. Trusted users sign in
through WKWebView. Tap **+** to create a task: pick an accessible project or
edit `projectId`, pick an online node, choose its tool, and optionally set delivery,
workspace, development session and approval policy. Open a task for metadata,
controls, approvals and audit summaries, and use **Open Evidence & SOP in Web**
for web-only evidence and output views.

## Tests

From `native/ios/NodeClientCore`, use `swift test` for the core suite. To run
the optional integration test against an existing disposable web stack, supply
its URL.

```bash
NODECLIENT_LIVE_BASE_URL=http://127.0.0.1:18081 swift test --filter LiveDevStackIntegrationTests
```

To start a disposable development stack and run the CLI and XCTest checks
together, run the following from the repository root.

```bash
cd native/ios
python3 Scripts/live_dev_stack.py
```

The script starts a development coordinator and web proxy on loopback ports
18080 and 18081. The checks cover the accessible project registry, task
execution and approval-policy fields, approval decisions and previews, goal
revisions, controls and steer receipts, handoff, takeover and manifest summaries.
They seed synthetic node traffic and workspace bundles, without calling models.
Use `--coordinator-port` and `--web-port` for other ports, `--keep` to retain
temporary state and logs, or `--skip-xctest` to run only the CLI checks.

## Headless CLI

In `native/ios/NodeClientCore`, inspect the available commands and connect to
a running local web client.

```bash
swift run NodeClientCheck --help
swift run NodeClientCheck --base-url http://127.0.0.1:8081 --mode dev --actor actor:U7 identity
swift run NodeClientCheck --mode dev list
```

Use the following commands after `swift run NodeClientCheck --mode dev`.
Replace the example identifiers with those from the task or approval.
Mutation commands change the selected project.

| Action | Command arguments |
| --- | --- |
| List accessible projects | `projects` |
| Inspect a task or approval | `show TASK_ID` or `approval APPROVAL_ID` |
| Create a task | `create --harness codex --client-task-id ios-manual-1` or select `--harness claude`; optionally add `--delivery-type analysis --workspace-mode isolated_copy`, `--workspace-mode git_worktree --development-session feature-1`, or `--maker-checker --required-approvals 2` |
| Decide an approval | `decide APPROVAL_ID CORRECT --reason "reviewed"` |
| Revise the goal | `revise-goal TASK_ID --goal-file goal.json --reason "narrow the allowed write scope"` |
| Stop or replan | `control TASK_ID REQUEST_STOP --reason "operator stop"` or `control TASK_ID REQUEST_REPLAN` |
| Retry a degraded control | `retry-control TASK_ID CANCEL_RUN` |
| Guide an active turn | `steer TASK_ID --instruction "Prefer smaller edits and keep tests green."` |
| Take over a run | `takeover TASK_ID --reason "fresh thread after review" --confirm`, optionally with `--target-node NODE_ID` |
| Read handoff and audit summaries | `handoff TASK_ID` or `manifests TASK_ID --limit 100`, optionally adding `--run-id RUN_ID` to filter manifests |

The CLI requires an explicit `--harness` for creation. `projects` lists the
accessible project registry, and `show` prints the task's `deliveryType`,
`workspaceMode` and `developmentSession` alongside the existing detail fields.
In trusted mode, provide the edge cookie through `NODECLIENT_COOKIE` in the
environment and use
`--base-url https://sinan.example.com --mode trusted identity`. Keep session
values out of command arguments and saved logs. Exit codes are `0` for success,
`1` for usage or configuration errors and `2` for request errors.

## Application structure

`App/Sources` contains the shared SwiftUI views. `NodeClientCore` implements
request handling, validation, session management and presentation logic.
The app and `NodeClientCheck` use the same core.

### Request surface

The app uses only the browser-facing web client/edge routes (the same
allowlist as `clients/web/server/` and `deploy/caddy/Caddyfile`):

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/identity` | dev identity document / trusted web-login verification |
| GET | `/api/v1/health` | coordinator health |
| GET | `/api/v1/projects` | accessible project registry (PR1 `projects`, filtered by identity/claims; no Host paths) |
| GET | `/api/v1/projects/{projectId}/nodes` | node directory for create-task and takeover target pickers (`online`, `lastSeen`) |
| GET | `/api/v1/tasks?projectId=&creator=&limit=&afterCursor=` | task list |
| POST | `/api/v1/tasks` | create task (P2, `Idempotency-Key`; optional `deliveryType`, `workspaceMode`, `developmentSession`, `approvalPolicy`) |
| GET | `/api/v1/tasks/{taskId}` | task detail (goal, approvals, current run/epoch/node, `deliveryType`/`workspaceMode`/`developmentSession`, latest control, latestHandoff, optional latestTakeover, outputReceipt, outputApply and latestOutputApplyRetry) |
| POST | `/api/v1/tasks/{taskId}/goals` | P3 goal revision (`Idempotency-Key`) |
| POST | `/api/v1/tasks/{taskId}/commands` | P4 stop/cancel/replan + STOPPING retry, soft `STEER_RUN` (`Idempotency-Key`) |
| POST | `/api/v1/tasks/{taskId}/takeover` | P6 explicit same-node or cross-node takeover (`Idempotency-Key`; optional `targetNodeId`) |
| GET | `/api/v1/tasks/{taskId}/context-manifests` | Q6 context-manifest audit summaries |
| GET | `/api/v1/approvals/{approvalId}` | approval detail incl. advisory `boundFacts.preview` (A2; CLI / refresh) |
| POST | `/api/v1/approvals/{approvalId}/decisions` | approval decision (A3, `Idempotency-Key`) |

The app sends requests through the web proxy or trusted edge. It fetches
details sequentially for tasks awaiting approval, with a list limit of 100.
A failed lookup marks that row’s approvals unavailable. Session expiry
prompts sign-in. Context summaries load when the user opens a task and on
subsequent detail refreshes. The project registry uses the same dev/trusted
identity headers as other reads; the coordinator filters it for the caller and
legacy node projects remain listed for compatibility.

The [web proxy](../../clients/web/README.md) and the
[trusted edge](../../deploy/README.md) must allow read-only task context
manifests and the goal, command and takeover mutations. The client treats
403 and 404 on the context route as an unavailable audit and keeps the task
detail accessible. Previews, handoffs and takeover progress come from the
existing task and approval responses. Workspace bundle uploads and downloads
use node-only endpoints. The app never receives archive bytes.

## Configuration and identity modes

| Setting | Default | Notes |
| --- | --- | --- |
| Base URL | `http://127.0.0.1:8081` | Origin only (no path/query/credentials). Dev = web client proxy; trusted = Caddy edge. |
| Identity mode | `dev actor` | `dev actor` or `trusted web login` |
| Dev actor | `actor:U7` | Sent as `X-Actor` only in dev mode; ignored in trusted mode |
| Project id | `P9` | Task list filter + create default + node directory; pick from **Accessible projects** or edit manually as fallback |
| Auto-refresh | `3s` | 0 disables; 1–60s allowed; manual refresh/pull-to-refresh always available |
| Login path | `/identity` | Loaded in the login WKWebView; must start with `/` |

Non-secret settings are stored as JSON under UserDefaults key
`com.agentconsistency.nodeclient.settings.v1` (schema v1); corrupt or future
schemas fall back to defaults. There is **no cookie, token or secret field** in
persisted settings.

**Dev mode** is loopback/local-development only: the web client must run with
`AC_IDENTITY_MODE=dev`; the browser-supplied actor header is forwarded by the
web proxy to the coordinator. The app rejects a trusted-header `/identity`
response while configured for dev (and vice versa) with an explanatory error
instead of silently sending the wrong headers.

**Trusted mode** assumes the deployment edge from `deploy/`: Caddy terminates
TLS, strips client-supplied identity headers (`X-Authenticated-*`, `X-Actor`,
`X-Node-*`), authenticates via oauth2-proxy + OIDC, and injects
`X-Authenticated-Subject` / optional `X-Authenticated-Projects` toward the web
client, whose `/api/v1/*` allowlist proxies to the coordinator. The iOS client
is just another browser-like client of that edge: it never embeds IdP client
secrets and never sends identity headers itself. Trusted mode requires HTTPS for
non-loopback origins (plain HTTP is allowed only for loopback local testing; a
`__Host-` secure cookie is not usable over plain HTTP).

---

## Trusted web login and cookie handoff

1. The user taps **Sign in** → `LoginSheet` presents `WebLoginWebView`
   (`WKWebView`, `WKWebsiteDataStore.default()`), loading `{base}/identity`.
2. Caddy redirects the unauthenticated request to `/oauth2/sign_in`; the user
   authenticates with the IdP inside the web view (redirects are followed
   normally here).
3. After the IdP login, `/identity` returns JSON:
   `{"mode":"trusted-header","actor":"user:...","authenticated":true,
   "projects":["P9",...]}`.
4. The navigation delegate detects that JSON (`isTrusted && isAuthenticated &&
   actor`), reads all WebKit cookies, maps them to `CookieRecord`s, and passes
   them to `AppModel.completeLogin`.
5. `CookieHeaderBuilder` (core) selects only cookies that RFC 6265 would send
   to the base origin: domain-match (host-only exact; `.domain` suffix for
   non-IP hosts; IP hosts exact only), path-match, `Secure` only on HTTPS, not
   expired, valid name/value (control characters / `;` rejected defensively).
   **IdP-domain cookies are excluded.** The resulting header is ordered
   longest-path-first then by name for determinism.
6. The app sends `Cookie: <selected cookies>` on `GET /identity`; only if the
   server confirms `mode=trusted-header`, `authenticated=true` and a subject
   does it accept the session. The cookie header is kept in memory only.
7. API calls in trusted mode send `Cookie` (never `X-Actor`). `URLSession` is
   ephemeral with cookies/cache/credential storage disabled and **redirect
   following disabled** for all API calls (including P3/P4/STEER/P6/Q6): an edge `3xx`
   redirect, `401`, or a `200` HTML sign-in page is mapped to `unauthenticated`,
   which clears the in-memory session and shows a sign-in prompt.
8. **Forget session** clears the in-memory cookie/identity (and session-scoped
   UI state). WebKit may still hold the oauth2-proxy SSO cookie in its own
   system cookie store until it expires or the user signs out at the edge; the
   next Sign in can then complete without re-entering credentials. The app does
   not read `Set-Cookie`, does not write cookies to UserDefaults/project files,
   and never logs cookies or identity tokens.

The local checks cover cookie selection, identity and header handling, and
session expiry. Verify the full WKWebView login and sign-out flow separately
against the configured identity provider.

## Tasks and approvals

- **List enrichment**: only phases `WAITING_DECISION` and `AWAITING_ACCEPTANCE`
  are fetched via task detail to compute pending approvals. Row labels:
  “Action needed: 1 pending CORRECTION”, “2 pending approvals
  (CORRECTION/FINAL)”, “No pending approvals”, “Approvals unavailable”.
- **Approval card**: pending/executable badges, remaining seconds, bound digest
  and bound facts (excluding the raw `preview`, which is rendered separately),
  advisory workspace preview, decision options from the server’s `choices`
  list (unknown or kind-mismatched choices are shown disabled as unsupported),
  optional reason. Actions are disabled while another decision is in flight;
  all known choices require a confirmation dialog describing the effect. The
  preview never changes executability, choices, confirmations or the A3 body.
- **Decision request**: uses the loaded snapshot’s `taskRev`, `approvalRev` and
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
- **Choice semantics** (mirrors the coordinator/web client):

| Approval | Choice | Server-confirmed effect | Client presentation |
| --- | --- | --- | --- |
| CORRECTION | `CORRECT` | task → `CORRECTING`, `CORRECT` command queued | “Correction approved”; node applies within scope |
| CORRECTION | `REPLAN` | task stays `WAITING_DECISION`, `REQUEST_REPLAN` control queued, pending approvals superseded | “Replan recorded”; revise the goal (P3) to queue a new run |
| CORRECTION | `REQUEST_REVISION` | no command; task stays `WAITING_DECISION` | “Revision requested”; revise the goal (P3) to queue a new run |
| CORRECTION | `CANCEL` | task → `STOPPING`, `CANCEL_RUN` command queued | “Cancel requested — **not cancelled yet**”; `CANCELLED` only after node `APPLIED` receipt |
| FINAL | `ACCEPT` | task → `DONE`, run closed | “Accepted — task DONE” |
| FINAL | `RETURN` | task → `RUNNING`, `RETURN_FOR_REVISION` queued | “Returned for revision” |

### Approval workspace preview (A1/A2 `boundFacts.preview`)

- **Source**: `approval.boundFacts.preview` returned by A1/A2 (and Q1). No
  extra endpoint; the preview is covered by the approval `boundDigest` and is
  advisory UI/audit data only — it never grants permission or substitutes for
  A4's `boundDigest` + `observedWorkspaceRev` revalidation.
- **States**:
  - `missing`: no `preview` key (or `null`) — the approval card shows “No
    preview available…” for pending approvals; decisions/authorization are
    unchanged;
  - `malformed`: `preview` is not an object, or `files` is missing/not an array
    — explicit “Preview unavailable: malformed preview data (…)”, no raw data
    echoed, decisions unchanged;
  - `available`: best-effort normalized preview with notices (mirrors the web
    client) — non-object file entries are omitted, invalid fields are rendered
    best-effort, `fileCount` mismatch/workspaceRev mismatch/unsupported schema/
    truncation/redaction flags produce warnings.
- **Summary**: `workspaceRev`, `previewDigest` (optional on A1; required on E2
  FINAL and a warning when absent), optional `baselineDigest`, `generatedAt`,
  `fileCount` (with `(showing N)` when bounded), total additions/deletions
  across rendered files, truncated/redactions (`count` or bounded labels),
  schema version, and warning file count.
- **Files/diffs**: path, status (ADDED/MODIFIED/DELETED/RENAMED), +/- counts,
  binary, protected, outsideAllow, node-truncated, and bounded diff excerpts
  in a collapsed disclosure. Binary files never render a diff (even if one was
  supplied). `protected`/`outsideAllow`/redactions are advisory flags only.
- **Bounds/escaping**: 24 rendered files, 60 diff lines and 12,000 characters
  per file, 48,000 characters total diff budget, 512-character paths/fields,
  redaction labels bounded and sanitized; all text is sanitized for control
  characters and rendered with SwiftUI `Text` as literal plain text (no HTML
  interpretation). The raw `preview` JSON is excluded from generic bound-facts
  display, so binary/huge/redacted diff text is never dumped there.
- **Advisory/A4 note**: shown with every preview/missing/malformed state:
  “Advisory only: this workspace preview is UI/audit information, not execution
  proof or approval. A4 revalidates the workspace and approval boundDigest
  before applying; preview content may be truncated or redacted by the node.
  Decision buttons remain gated by approval state and executability.”

### P3 goal revision

- **Eligibility**: `HOLDING` or `WAITING_DECISION` only (mirrors the web
  client). The editor is offered only in those phases; the submit button is
  disabled otherwise, and the core planner rejects ineligible phases locally.
- **Request**: `POST /api/v1/tasks/{taskId}/goals` with `expectedTaskRev`,
  `parentGoalVersion`, the full replacement `goal` (validated shape: instruction
  ref, allow/deny clauses, acceptance refs, source refs) and a required
  `reason`. The editor prefills the current goal, rev and parent version; the
  user may edit them.
- **Idempotency**: `nodeclient-goal:<taskId>:<expectedTaskRev>:<parentGoalVersion>:<payloadHash>`
  where the hash is FNV-1a 64-bit over canonical sorted-key JSON of the payload.
  Identical payloads replay safely; a changed payload gets a new key; reusing
  a key with a changed payload yields `KEY_REUSED`.
- **Conflicts**: stale `expectedTaskRev` → `REV_CONFLICT`; stale
  `parentGoalVersion` → `GOAL_VERSION_CONFLICT`; phase changed →
  `INVALID_TASK_STATE`; `KEY_REUSED`; `FORBIDDEN`. The UI shows a conflict
  notice, refreshes task detail and list, updates the snapshot fields from the
  refreshed task, and never marks the goal revised locally.
- **Server-confirmed effect**: `202` with `goalVersion`, `previousGoalVersion`,
  `phase: QUEUED`, `taskRev`, `commandId` (new `START_RUN`). The coordinator
  closes the old run, expires in-flight commands, supersedes pending approvals
  and bumps `goalVersion`; a new run/epoch exists only after the node claims
  `START_RUN`. The outcome says `START_RUN` is queued and avoids claiming a run
  started. After refresh the task is `QUEUED`; when the node claims the command
  it becomes `RUNNING` with the next run/epoch.

### P4 hard task controls and STOPPING retry

- **Availability** (mirrors web `renderTaskControl`; hard controls ignore
  `STEER_RUN` for in-flight/latest checks):
  - normal `REQUEST_STOP` / `CANCEL_RUN`: current run + phase in
    `PREPARING`, `RUNNING`, `HOLDING`, `WAITING_DECISION`, `CORRECTING`,
    `VERIFYING`, `AWAITING_ACCEPTANCE`; disabled while any control is in flight
    (`PENDING`/`DELIVERED`/`ACCEPTED`) or the run epoch is unknown;
  - `REQUEST_REPLAN`: current run + `HOLDING`/`WAITING_DECISION`, same busy
    gating;
  - `STOPPING` retry (`Retry stop` / `Retry cancel`): current run/epoch, no
    in-flight control, and latest control absent or degraded
    (`UNSUPPORTED`/`REJECTED`/`UNKNOWN`/`EXPIRED`); default retry matches the
    latest degraded `REQUEST_STOP`/`CANCEL_RUN`; both retry kinds are offered;
  - no actions in `QUEUED` (no run), `DONE`, `CANCELLED`, `BLOCKED`, `FAILED`.
  - Run epoch resolution: Q1 `currentRunEpoch`, then latest control epoch (same
    run), then approval bound facts (`runId`/`epoch`); if unavailable controls
    stay disabled and the hint says auto-refresh will enable them.
  - A pending `STEER_RUN` never blocks stop/cancel/replan; a hard control in
    flight disables steer. If a stop/cancel/replan is queued after a steer, Q1
    `latestControlCommand` points at the newer hard control (the steer remains
    readable via Q3; the native client only renders a steer status while Q1's
    latest command is that `STEER_RUN`).
- **Confirmation**: every action opens a dialog explaining the effect, run,
  epoch, and that HTTP 202 only queues the command. `Cancel run` / `Retry
  cancel` are destructive; `Request stop` / `Retry stop` explain that
  cancellation is NOT confirmed until the node returns an `APPLIED` control
  receipt; `UNSUPPORTED`/`REJECTED`/`UNKNOWN`/`EXPIRED` leave the task in
  `STOPPING`.
- **Idempotency**: normal
  `nodeclient-control:<taskId>:<kind>:<rev>:<runId>:<epoch>`; retry
  `nodeclient-control-retry:<taskId>:<kind>:<rev>:<runId>:<epoch>:<degradedCommandId>`
  (attempt token `previousControl.commandId`, or `none` when no control is
  reported). Replaying the same retry request returns the original queued
  command; each new degraded command yields a new key; retrying while a control
  is in flight is rejected locally (`CONTROL_IN_PROGRESS` hint) and by the
  server (`409 CONTROL_IN_PROGRESS`).
- **Outcome / no optimistic CANCELLED**: after 202 the client refreshes task
  detail, list and Q6 and renders the authoritative phase/control. The outcome
  banner says e.g. “Stop requested — awaiting node confirmation” / “Cancel
  requested — not cancelled yet” / “Retry queued — task remains STOPPING” and
  never claims cancellation. Only a refreshed task in `CANCELLED` with an
  `APPLIED` control receipt is presented as cancelled. A steer receipt while
  `STOPPING` is record-only and does not replace the newer hard control or
  change task phase/rev.
- **Conflict handling**: `REV_CONFLICT`, `INVALID_TASK_STATE`,
  `CONTROL_IN_PROGRESS`, `CONTROL_NOT_RETRYABLE`, `NO_ACTIVE_RUN`,
  `RUN_CONFLICT`, `EPOCH_STALE`, `KEY_REUSED` show explicit messages and
  refresh detail/list; `FORBIDDEN` is shown without refresh. Local validation
  failures (e.g. stale confirmation or missing epoch) show a notice and refresh
  the task rather than sending an invalid request.

### Active-turn steer (P4 `STEER_RUN`, soft guidance)

- **Contract (F10)**: `POST
  /api/v1/tasks/{taskId}/commands` with `kind: "STEER_RUN"`, `instruction`
  (trimmed 1..4000 code points, no NUL), `expectedTaskRev`, `runId`, `epoch`
  and audit `reason`. Allowed only in `PREPARING`, `CORRECTING` or `RUNNING`;
  queueing changes no task phase, `taskRev`, run state, lease or approval and
  emits no `TaskPhaseChanged`/`RunStopRequested`. Soft guidance only: it cannot
  expand permissions/scope/allow-deny/P0; hard guards/P0 still enforce.
- **Core/UI gating**: `SteerPlanner` mirrors the web client: instruction
  editor/send/clear enabled only in active phases with a known run/epoch and
  when no steer or hard control is in flight; disabled while a hard control is
  in flight; stop/cancel remain available while a steer is pending; a terminal
  steer allows a new attempt. `latestControlCommand` with kind `STEER_RUN`
  drives the status card; the generic latest-control summary also renders the
  steer state.
- **Idempotency**: `nodeclient-steer:<taskId>:<rev>:<runId>:<epoch>:<length>:<hash>:<attemptToken>`
  where `<hash>` is FNV-1a 64-bit over `instruction + U+001F + reason` and
  `<attemptToken>` is the latest steer command id (or `none`). Retrying the
  same attempt while no steer was recorded (e.g. network failure) reuses the
  key/payload; a new attempt after a terminal steer or a rev/run/epoch/instruction/
  reason change gets a new key. Same key + changed payload → `KEY_REUSED`;
  same key + same payload replays the cached 202 (including after terminal).
- **Statuses / no optimistic delivery**: HTTP 202 is `PENDING` only — the
  outcome says “queued — awaiting node delivery; NOT delivered yet”. The
  status card renders from the refreshed `latestControlCommand`:
  - `PENDING` → queued, not delivered; `DELIVERED`/`ACCEPTED` → awaiting node
    receipt, not confirmed;
  - `APPLIED` → “Steer delivered” with `nativeReceipt` (reason/nativeRef);
    explicitly “not goal approval or execution proof”;
  - `REJECTED` → stale/ended/changed turn or F10 guard; no delivery claim;
    `nativeReceipt.reason` shown (bounded/sanitized);
  - `UNSUPPORTED` → node/harness has no native steer; “no instruction was
    delivered”; `UNKNOWN`/`EXPIRED` → unconfirmed.
  The latest instruction is shown bounded at 1000 code points (literal markup
  stays plain text; note reports total length when capped). F10: nodes reject
  steers whose `createdAt` precedes the active turn start or whose turn ended/
  changed and never auto-inject them into a later turn; the coordinator records
  `REJECTED` verbatim (record-only).
- **Conflicts**: `STEER_IN_PROGRESS` (another steer for the run is in flight),
  `CONTROL_IN_PROGRESS`, `INVALID_TASK_STATE` (outside active phases / stale
  run), `REV_CONFLICT`, `RUN_CONFLICT`, `EPOCH_STALE`, `KEY_REUSED`,
  `NO_ACTIVE_RUN`, `FORBIDDEN` map to explicit notices with refresh for the
  conflict/stale codes. Instruction/validation failures are rejected locally
  (empty/whitespace/NUL/over-4000/missing), matching coordinator 400s.
- **Stop/cancel interaction**: a pending steer is not auto-cancelled; stop or
  cancel queues normally (`STOPPING`, rev+1) and becomes the newer
  `latestControlCommand`; a later steer receipt is record-only and leaves the
  hard control/latest projection untouched; only the hard control's `APPLIED`
  receipt moves the task to `CANCELLED`. Hard-control retry eligibility ignores
  `STEER_RUN`.

### Run handoff (Q1 `latestHandoff`)

- **Source**: Q1 `TaskProjection.latestHandoff`, which the coordinator sets only
  when a `run_handoffs` record has `toRunId == currentRunId` (first run / before
  the new run’s `START_RUN` claim → `null`). The native client decodes it as a
  raw `JSONValue` and normalizes it in `RunHandoffParser`, so absent/null,
  malformed-whole and best-effort-partial states are distinguishable.
- **Build timing**: the coordinator records the handoff at the new run’s
  `START_RUN` claim, from the most recent prior run. It therefore appears for
  P3/REPLAN/REQUEST_REVISION→P3 new runs and for both same-node and cross-node
  takeover new runs (after the target/source node claims the new `START_RUN`).
  While a takeover is `QUEUED` (including `EXPORT_PENDING`/`READY`), Q1
  `latestHandoff` is `null`.
- **Summary-only content**: `handoffId`, `taskId`, `fromRunId`/`fromEpoch`/
  `fromGoalVersion`, `toRunId`/`toEpoch`/`toGoalVersion`, `priorWorkspaceRev`,
  prior bundle id/ref/artifactRef/eligible/digest, `assertions` +
  `assertionSummary` (total/PASS/FAIL/UNKNOWN/missing/missingAssertionIds only
  — never actual/expected values), `priorApprovals` (approvalId, kind, state,
  choice, decisionRef, approvalRev, timestamps; never boundFacts/preview),
  `priorManifests`/`priorManifestCount`/`priorManifestDigests`, `instructionRefs`
  (prior/new), `unresolvedEffects` (`call:`/`event:`/`command:` refs),
  `handoffDigest`, `createdAt` and `truncated`. The parser never exposes unknown
  raw fields (workspace contents, prompts, raw manifests, boundFacts, tokens).
- **Bounds/warnings (mirrors web)**: 16 prior approvals, 32 manifest digests,
  16 missing assertion ids, 32 unresolved effects, 160-char refs, 128-char
  ids/digests, 32-char epochs/goal versions, 64-char timestamps, 160-char
  instruction-ref display cap; missing/malformed fields render as `—` with a
  count warning; non-array approvals / non-object manifests or instructionRefs
  / non-array effects produce best-effort notices; long fields set display
  truncation; `truncated: true` from the coordinator is surfaced; `toRunId`
  differing from `currentRunId` adds an advisory warning (never silently
  treated as current).
- **Advisory note**: rendered with available, malformed and CLI output:
  “Advisory prior-run context only: this handoff never grants write permission,
  expands allow policy or overrides P0, hard guard or deny rules. P0 and the
  current goal remain authoritative; approval and A4 still govern execution.
  The node validates the current run; this handoff is not an authorization or
  A4 override.”
- **UI/CLI**: `RunHandoffCard` renders the summary, bundle, assertion counts,
  approvals, manifest digests, instruction refs, unresolved effects, notices
  and advisory note with selectable monospaced text; absent handoff hides the
  card; malformed shows a warning card with no raw data; CLI `show` prints the
  compact line + assertions + notices + advisory note, and `handoff <taskId>`
  prints the full bounded sections.
- **Digest verification**: live checks recompute `handoffDigest` over canonical
  sorted compact UTF-8 JSON excluding `createdAt` and `handoffDigest`, matching
  the coordinator.

### P6 run takeover (same-node fork or cross-node bundle relay)

- **Endpoint/contract**: `POST /api/v1/tasks/{taskId}/takeover` with
  `expectedTaskRev`, `runId`, `epoch`, `reason`, optional `targetNodeId` and
  required `Idempotency-Key` (`P4:takeover_run`); user-only (node headers/tokens
  rejected with `NODE_FORBIDDEN`); only the task creator subject (F25). The
  native client never calls coordinator node routes; it only calls
  `/api/v1/projects/{projectId}/nodes` and `/takeover` through the web/edge
  origin.
- **Target selection**: `GET /api/v1/projects/{projectId}/nodes` is fetched
  when takeover becomes available or Q1 carries takeover progress; the picker
  defaults to **Same node — fork workspace** and lists other project nodes with
  `online`/`lastSeen`/capability. The current run node
  (`currentRunNodeId`, or `latestTakeover.sourceNodeId` when the current run
  node is unknown) is excluded. `online == false` nodes are disabled; unknown
  online status stays selectable and the coordinator remains authoritative.
  Duplicate/empty node ids are dropped and the list is bounded to 64 nodes
  (overflow note). Fetch failures keep same-node takeover available and show a
  retry notice; current-only and empty directories are explained; `Refresh
  nodes` forces a fetch. Nodes are fetched with the same dev/trusted identity
  headers as other API calls.
- **Request shape / idempotency**:
  - Same-node (nil/empty target, or target equal to the current node): body is
    exactly `{expectedTaskRev, runId, epoch, reason}`; key is
    `nodeclient-takeover:<taskId>:<expectedRev>:<runId>:<epoch>:<reasonLength>:<fnv64(reason)>`
    — unchanged from the same-node-only client.
  - Cross-node: body adds `targetNodeId`; key becomes
    `nodeclient-takeover:<taskId>:<expectedRev>:<runId>:<epoch>:<targetNodeId>:<reasonLength>:<fnv64(reason)>`
    so a different target is a different attempt (the coordinator digest also
    includes `targetNodeId`). Selecting the current node normalizes to the
    same-node request/key. Target control characters and >128-char ids are
    rejected locally; offline known targets are rejected locally; unknown
    targets pass through for coordinator validation.
- **Gating**: safe phases only (`HOLDING`, `WAITING_DECISION`,
  `AWAITING_ACCEPTANCE`), known current run+epoch, no in-flight control (hard
  or steer) and no other task action in flight; active turn phases
  (`PREPARING`/`CORRECTING`/`RUNNING`) show “stop or cancel the active turn
  first” and are rejected locally; `QUEUED`/`STOPPING`/terminal phases are
  unavailable. An in-progress cross-node takeover (`EXPORT_PENDING`/`READY`, or
  `CLAIMED` without a new run yet) blocks new takeover attempts; a historical
  `CLAIMED` row for an existing new run does not block a later takeover on the
  new run’s node. Stop/cancel/P3/P4/steer/preview/approval flows are unchanged;
  takeover is disabled while one of them is in flight.
- **Confirmation/reason**: the UI requires opening an adaptive confirmation
  block, checking an explicit box and entering a reason; CLI requires
  `--confirm` and `--reason`. Same-node text explains the workspace fork
  (no bundle export, no target picker needed); cross-node text names source and
  target node (+ online/lastSeen when known, or “not in the loaded project node
  list; the coordinator will validate availability”), explains source export →
  coordinator relay → target import (bundle relay, **not** same-node fork),
  says bundle bytes/archives are never shown, and warns that progress is
  `EXPORT_PENDING → READY → CLAIMED` and failures become `BLOCKED` fail-closed.
  Core `TakeoverPlanner.prepare(task:reason:confirmed:targetNodeID:targetNode:)`
  rejects `confirmed == false` and trims/validates 1..1000 code points with no
  NUL. The reason is the audit reason, not the goal.
- **Outcome (202) / no optimistic completion**:
  - Same-node response: `{taskId, fromRunId, targetNodeId, commandId,
    phase:QUEUED, taskRev, goalVersion, reason}`; `commandId` is the queued
    `START_RUN`. The client shows queued wording and an in-memory tracker until
    Q1 shows the new run/handoff (same-node takeovers create no
    `latestTakeover` row).
  - Cross-node response adds `takeoverId` and `state:"EXPORT_PENDING"`;
    `commandId` is the source node’s `EXPORT_WORKSPACE` command (the target
    `START_RUN` is created only after the source uploads the workspace bundle).
    The client shows cross-node `EXPORT_PENDING` queued wording
    (“not complete yet; awaiting workspace export/relay and target node
    claim”) and relies on Q1 `latestTakeover` for READY/CLAIMED/FAILED.
  - In both cases the task becomes `QUEUED`, `currentRunId`/epoch/current node
    become null, goal version is unchanged, pending approvals become
    `SUPERSEDED` (approvalRev+1, not executable), in-flight commands become
    `EXPIRED`; old run is closed. HTTP 202 is never presented as completion.
- **Cross-node progress (`latestTakeover`, read-only)**:
  - `EXPORT_PENDING` — source exports workspace; export command id shown; task
    QUEUED; not complete.
  - `READY` — bundle uploaded (`bundleDigest`/`bundleSize`, target
    `START_RUN` id); awaiting target node claim; not complete.
  - `CLAIMED` — target claimed the new `START_RUN` (run-2/epoch+1 created,
    `toRunId` set, handoff recorded); target claim is not task completion or
    approval; the run handoff card appears alongside it. Progress stays visible
    as history on the new run.
  - `FAILED` — export/upload/claim failure; the coordinator blocks the task
    fail-closed (`BLOCKED`); progress says no new run was started and the
    relay did not complete; action is unavailable; error/reason shown.
  - Unknown states show a warning and never assume completion. Malformed
    `latestTakeover` (non-object) shows a warning card with no raw data.
    Fields are bounded/sanitized (takeoverId/source/target/run/command ids 128,
    error/reason 512, timestamps 64, bundle digest 128, bundle size as bytes;
    warning cap 20; `taskId` mismatch warning). Archive bytes, bundle content,
    raw manifests and workspace contents are never requested or rendered; Q1
    projections and CLI output are checked to contain no archive fields.
  - In the integration test, the source node claims `EXPORT_WORKSPACE`, uploads a
    `tar.gz` archive (format/size/sha256 validated by the coordinator), the
    target node downloads before claim and the source is forbidden; target
    claim produces `CLAIMED` + run-2/epoch-2 + handoff; terminal `START_RUN`
    receipt clears the stored archive (download then returns
    `TAKEOVER_BUNDLE_UNAVAILABLE`) while digest/size remain in `latestTakeover`.
- **After claim**: run-2/epoch+1 is created on the target/source node, the run
  handoff is recorded and Q1 `latestHandoff` becomes available; the client’s
  refresh clears the queued tracker (or matches the cross-node `takeoverId`)
  and the run handoff card appears. The new run’s phase/active-turn controls
  behave as before.
- **Errors**: `INVALID_TASK_STATE` (active turn → “cancel/stop before
  takeover”; other states → safe-phase wording), `REV_CONFLICT`,
  `RUN_CONFLICT`, `EPOCH_STALE`, `KEY_REUSED`, `NO_ACTIVE_RUN`,
  `NO_NODE_TARGET` refresh the task and show explicit notices;
  `TARGET_NODE_UNAVAILABLE` (unknown/foreign/offline cross-node target) shows
  explicit “choose an online target node or same-node takeover” wording,
  refreshes task/list **and** the project nodes, resets the target selection,
  and keeps same-node takeover available; `FORBIDDEN` (creator-only),
  `UNAUTHENTICATED`, `NODE_FORBIDDEN` show explicit errors without claiming
  success. Local validation errors (missing confirmation, reason, offline
  target, invalid target id) never send a request.

### Q6 context-manifest audit summaries

- **Endpoint**: `GET /api/v1/tasks/{taskId}/context-manifests` with optional
  `runId`, `afterCursor`, `limit` (1..100). Authorization follows task read
  access (creator/project claims/assigned node in trusted/device-scope
  deployments; dev mode is an unenforced local-actor stub).
- **Loading**: Q6 returns insertion order (oldest first); the client follows
  forward pages (default 100/page, bounded at 50 pages = 5000 records) and
  presents summaries **newest first**. If the bound is hit, `hasMore` stays
  true and the UI shows a truncation warning instead of claiming completeness.
- **Summary fields**: goal version, run id, optional command id, manifest id,
  plan ref, P0 digest, manifest digest, token estimate (`value tokens
  (method)`), renderer (`name version`), included/omitted/summary-source counts,
  and coordinator recording `createdAt`. Full digests are shown (selectable,
  monospaced) and the CLI prints them; raw manifest evidence refs/contents,
  `includedEvidence` bodies, cookies and tokens are never printed or rendered.
- **Errors**: `403` → “Context audit unavailable” with an authorization +
  allowlist hint; `404` → not-found/route-not-exposed hint; session expiry
  propagates to the sign-in flow; other errors keep existing rows and show a
  warning with retry. Q6 failures never block task detail. Both the web proxy
  and Caddy edge allowlists expose the read-only route.

### P2 create task

Local validation of identifiers + goal (required fields, clause
polarity/subject, acceptance/source refs, duplicates); client id is the
idempotency identity (`nodeclient-task:<clientTaskId>`); after success the task
detail opens and the list refreshes. `KEY_REUSED` is shown with guidance to
generate a new client task id and retry.

**Choose an execution tool.** In the app, load nodes for the selected project
and pick an online node. The tool picker starts empty. Choose the tool that
the node reports in P1. Changing the project or node clears that choice.
The app checks the node ID, capability reference, tool name and declared
actions against the current project again before submitting. If the node
changes or goes offline, refresh the directory and choose again.

A read-only tool requires `READ_ONLY` mode and an empty `allow` array in the
goal JSON. **Read-only sample** replaces the editor contents with an example
that has an empty `allow` list. Editing modes require the node's `write` action. Picking a node
leaves permissions unchanged. The selection stays in memory and the request
body retains its existing format. The CLI and callers without directory
context still require an explicit `codex` or `claude` choice.

### Accessible project registry and selection

- **Source**: `GET /api/v1/projects` (PR1) returns `{"projects":[...]}` filtered
  by the coordinator for the caller's identity/claims (dev lists active
  projects; trusted intersects Host registrations with the caller's project
  claims and also lists legacy node projects). Fields are bounded metadata:
  `projectId`, `displayName`, `kind`, `registered`, `sourceLabel`, `hostId`,
  `hostLabel`, nullable `workerNodeId`/`workerOnline`/`gitRemoteIdentity`,
  `profileSummary`, `nodeCount`, `onlineNodeCount` and nullable timestamps.
  No Host-local path is ever returned; `sourceLabel` is a leaf label only.
- **Models**: `ProjectSummary`/`ProjectListResponse` decode tolerantly:
  `projectId` is the only required field, optional/nullable worker, Git,
  profile and timestamp fields fall back to safe defaults, `displayName`
  falls back to `projectId`, unknown `kind` values map to `unknown`, unknown
  fields are ignored, malformed or duplicate entries are skipped, and a missing
  `projects` array is reported as an invalid response.
- **Transport**: `NodeClientAPI.fetchProjects()` uses the same identity,
  validation and transport pipeline as `fetchNodes`: dev sends `X-Actor`,
  trusted sends only the edge session cookie and never `X-Actor`; 401/redirect/
  HTML in trusted mode clears the session and prompts sign-in; 403/5xx/malformed
  JSON propagate as `ClientError`.
- **Settings**: the **Accessible projects** section lists each project's
  display name, `projectId`, kind, source label, Host label, registration state
  (registered/legacy), worker online state and online/total node count, with a
  Refresh control plus loading, empty and error states. Selecting a project sets
  the Settings draft `Project id`; **Apply** still saves configuration and
  reloads tasks/nodes. The manual **Project id** text field remains available
  as a fallback for projects not listed or when the registry is unavailable.
- **Create task**: the form lists accessible projects with Refresh and
  loading/empty/error states. Selecting a project updates `draft.projectId`,
  clears stale nodes and fetches `GET /api/v1/projects/{draft project}/nodes`.
  Manual `projectId` edits still work: changing the id clears nodes for the
  previous project and **Load project nodes** fetches nodes for the edited id.
  Nodes are shown only when they belong to the current draft project; the
  project picker never infers or selects a harness.
- **CLI**: `NodeClientCheck projects` prints the accessible project list and
  `result projects=N`, using the same identity headers as the app.

### Task execution fields and approval policy (P2 additive)

`POST /api/v1/tasks` accepts optional additive fields alongside the original
eight (`clientTaskId`, `projectId`, `nodeId`, `harness`, `mode`, `capabilityRef`,
`sopRef`, `goal`). Native defaults preserve legacy behavior: `code` / `auto` /
no session / maker-checker off. Defaults are omitted from the wire body, so a
legacy 8-field request keeps its exact shape.

| Field | UI / accepted values | Wire behavior |
| --- | --- | --- |
| `deliveryType` | Delivery picker: `code` (default) or `analysis` | Omitted for default `code`; sent explicitly for `analysis` |
| `workspaceMode` | Workspace picker: `auto` (default), `isolated_copy` or `git_worktree` | Omitted for default `auto`; sent explicitly for non-default values |
| `developmentSession` | Optional text field, trimmed before validation | Sent only when non-empty; 1–64 characters matching `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` |
| `approvalPolicy` | Maker-checker toggle + required approvals stepper 1–5 | Sent only when maker-checker is on, as `{"makerChecker": true, "requiredApprovals": N}`; turning it off omits the field and resets the quorum to 1 |

- **Local validation mirrors the coordinator**: enum values must be exact;
  `developmentSession` must match the regex; a session cannot be combined with
  `analysis` delivery or `isolated_copy`; `requiredApprovals` must be 1–5 and
  values greater than 1 require maker-checker on. Invalid drafts are rejected
  by `TaskCreatePlanner.validate`/`prepare` and by
  `NodeClientAPI.validateCreateRequest` before any network call. Workspace
  availability (for example `git_worktree` on a Git project root or a node
  policy that forbids a mode) remains server-authoritative; a rejected create
  surfaces the coordinator’s `ClientError` message and code.
- **Response**: `TaskAccepted.developmentSession` is decoded when the
  coordinator assigns or echoes a session (absent for legacy tasks), and the
  create success notice shows it when present. `TaskCreateRequest` encoding
  omits nil optional fields. The CLI `create` command exposes
  `--delivery-type`, `--workspace-mode`, `--development-session`,
  `--maker-checker` and `--required-approvals`, with the same local rules.

### Task detail metadata and Evidence/output web deep link

For a `DONE` task, the app shows the worker's export receipt. Successful
exports show file and deletion counts. Other outcomes distinguish an
unchanged workspace, a skipped export and an export failure. A missing,
malformed or mismatched receipt displays **Export unconfirmed**. Refresh
or use **Check output in Web** to inspect the task. Verify any repository
merge separately.

Project write-back is tracked separately from that immutable receipt. Q1
`outputApply` shows whether accepted changes were applied to the project,
including bounded relative conflict paths (at most 20) and the reason. When an
explicit retry is eligible, task detail offers **Retry apply**, which queues a
lease-less, record-only `RETRY_OUTPUT_APPLY` command with a deterministic
idempotency key. The 202 response only queues the command; the app reloads Q1
and displays the refreshed `outputApply` / `latestOutputApplyRetry` state. It
never retries automatically and never writes project files itself.

- **Detail metadata**: Q1 includes additive `deliveryType`, `workspaceMode` and
  `developmentSession`. `TaskDetail` decodes them tolerantly (absent/null for
  legacy rows and older payloads); the detail header shows **Delivery**,
  **Workspace** and **Session** rows, rendered as `code (legacy default)` /
  `auto (legacy default)` / `—` when the fields are absent. Unknown fields
  remain tolerated.
- **Deep link format**: web console task links are
  `<base origin>/?project=<projectId>&task=<taskId>&tab=evidence` (tab ids:
  `overview`, `approvals`, `evidence`, `goal`). `TaskWebLinkBuilder` validates
  the origin with the same http(s)-only `BaseURL` rules as Settings and
  percent-encodes `project`, `task` and `tab` with RFC 3986 unreserved
  characters only, so `URLSearchParams` round-trips values exactly (`+` becomes
  `%2B`, never a form-style space). Empty or control-character ids return nil.
- **UI**: task detail exposes **Open Evidence & SOP in Web** in the toolbar and
  in the web-only card; it opens the current task's Evidence & SOP tab through
  `Platform.openURL`. The existing **Open Web Client** button still opens the
  web client root. The card explains which views remain web-only.
- **Web-only boundary**: full **Q9/Q10/Q13 evidence views** (Evidence & SOP),
  **outputs/landing**, the **scenario-pack wizard**, Hold (P5), task/run event
  timelines, raw evidence inspection and raw context-manifest contents remain
  in the web client and are reached from this task deep link. Output receipts,
  project write-back conflict paths and explicit **Retry apply** stay
  available in native task detail. Deep links are
  outbound only: the app does not register a URL handler, accept inbound deep
  links or keep an offline cache. Native task list/detail, approvals, previews,
  handoff, takeover, P3/P4/steer, Q6 summaries and delivery/workspace/session
  metadata remain available in the app.

---

## Control and guidance presentation

`TaskPresentation.controlSummary` and the P4 panel present the latest control
without ever converting a queued or degraded control into a cancellation:

- `STOPPING` + `PENDING`/`DELIVERED`/`ACCEPTED` → “Stop/cancel pending node
  confirmation”; retry disabled until the control ends degraded;
- `STOPPING` + `UNSUPPORTED`/`REJECTED`/`UNKNOWN`/`EXPIRED` → explicit
  “unconfirmed / not cancelled” text, retry available, receipt reason shown;
- `STOPPING` + `APPLIED` → “awaiting task refresh to confirm CANCELLED”;
- `CANCELLED` + `APPLIED` → confirmed cancellation;
- `WAITING_DECISION` + `REQUEST_REPLAN` → pending / APPLIED / degraded copy
  pointing at P3 goal revision;
- `latestControlCommand` with kind `STEER_RUN` → queued / awaiting node receipt
  / delivered (`APPLIED`) / rejected (stale/F10) / unsupported / unconfirmed
  copy from `SteerPlanner.status`, including `nativeReceipt` reason/nativeRef
  and bounded instruction display; the dedicated steer panel shows the same
  status plus the editor when in an active phase;
- run handoff card → prior-run summary/bundle/assertions/approvals/manifests/
  instruction refs/effects with advisory note; hidden when absent, warning on
  malformed, notices for bounded/missing fields;
- takeover card → target node picker (same-node default, online/offline/
  lastSeen, current-node exclusion, fetch error/loading/empty states, Refresh
  nodes), safe-phase/progress/queued/FAILED+BLOCKED wording, adaptive
  same-node/cross-node confirmation text + checkbox + reason, tracked queued
  state (not complete), read-only `latestTakeover` progress (no archive bytes),
  and explicit “stop or cancel the active turn first” gating;
- guidance for `HOLDING`/`WAITING_DECISION` points at P3 revision and P4
  replan; `REPLAN`/`REQUEST_REVISION` decision outcomes point at P3 revision in
  this client;
- other phases show phase-specific guidance (queued/preparing/running/
  correcting/verifying/awaiting acceptance/done/blocked/failed) and control
  availability.

---

## Error handling

Normalized `ClientError` maps transport/timeout/401/403/404/409/410/412/422/
5xx/redirect/HTML/malformed JSON into actionable messages with recovery hints.
P3/P4 conflict codes (`REV_CONFLICT`, `GOAL_VERSION_CONFLICT`,
`INVALID_TASK_STATE`, `KEY_REUSED`, `CONTROL_IN_PROGRESS`,
`CONTROL_NOT_RETRYABLE`, `NO_ACTIVE_RUN`, `RUN_CONFLICT`, `EPOCH_STALE`,
`NO_NODE_TARGET`, `RUN_NOT_FOUND`, `STEER_IN_PROGRESS`) are mapped by the
planners into explicit notices and refresh decisions. Takeover errors
(`INVALID_TASK_STATE`, `REV_CONFLICT`, `RUN_CONFLICT`, `EPOCH_STALE`,
`KEY_REUSED`, `NO_ACTIVE_RUN`, `NO_NODE_TARGET`, `FORBIDDEN`, `UNAUTHENTICATED`,
`NODE_FORBIDDEN`, `TARGET_NODE_UNAVAILABLE`) are mapped by `TakeoverPlanner`
with refresh flags and explicit creator/node/cross-node wording. Invalid steer
instructions (missing/empty/whitespace/NUL/>4000 code points; instruction on
non-steer kinds) are rejected locally by `SteerPlanner` and
`NodeClientAPI.validateTaskControlRequest`, matching coordinator 400s; invalid
takeover requests (missing confirmation, trimmed reason empty/over-1000, NUL,
empty/control/oversize `targetNodeId`, offline known target) are rejected
locally by `TakeoverPlanner`/`NodeClientAPI.validateTakeoverRequest`.
`TARGET_NODE_UNAVAILABLE` refreshes nodes and resets the target selection;
`TARGET_NODE_UNAVAILABLE` recovery guidance directs the user to pick an online
node or keep the same-node fork.
Auto-refresh is silent (keeps last data and
shows a non-destructive error) while manual refresh/pull-to-refresh shows
errors; a 401/redirect/HTML in trusted mode clears the in-memory session and
prompts sign-in.

## Limitations

- Full Q9/Q10/Q13 evidence views (Evidence & SOP), outputs/landing, the
  scenario-pack wizard, Hold (P5), event timelines, raw evidence inspection,
  raw manifest contents, node administration and device pairing are web-only
  and outside this app; task detail deep-links to the web console's Evidence &
  SOP tab for those views. The node pickers serve task creation and takeover.
  Project write-back status, conflict paths and explicit retry are shown in
  native task detail.
- The app shows the current goal, latest handoff, latest takeover and bounded
  preview excerpts. It has no history browser, side-by-side diff viewer or
  raw workspace viewer.
- Manifest pagination reads at most 50 pages of 100 records. The UI indicates
  when additional records remain.
- Takeover requires working source and target nodes. The integration script
  exercises the relay using a synthetic archive. Real workspace export and
  import run on the nodes.
- Retry a degraded stop or cancellation manually. A retry cannot extend an
  expired node lease, and a queued task without a run cannot use these controls.
- Refresh runs while the app is active. Task web deep links are outbound only
  (`project`, `task`, `tab=evidence`); the client has no inbound URL handler,
  background fetch, push notifications, offline cache or persistent Keychain
  session.
- The client sends eligible edge cookies selected by host, path and transport.
  WebKit can retain its own cookies after **Forget session**.
- The local build covers the simulator and an ad-hoc macOS app. Device
  provisioning, App Store packaging, an app icon, localization, accessibility
  audits and automated UI tests are outside the build. Verify runtime behavior
  separately on the intended simulator or device.
