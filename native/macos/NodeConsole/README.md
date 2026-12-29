# Sinan Node Console for macOS

Node Console is the **legacy single-project runner supervisor** for macOS. It
launches one Python `node.runner --source ...` process, displays its logs and
polls the coordinator for health and node registration. Use **Open Web Client**
to create tasks, review approvals and inspect evidence. The
[native clients](../../README.md) guide covers the mobile apps and the shared
local environment.

## Host-managed projects: Node Console refuses to start a runner

The coordinator and web client support generic multi-project Host management.
Node Console is **not** a Host manager: it does not manage Host projects,
project profiles, workspace modes, delivery profiles or output directories, and
it does not pass those settings to `node.runner`. Do not run Node Console
against a Host-managed project. If the configured project/node is Host-managed
(or a removed Host project), Node Console blocks **Start Runner** and
`NodeConsoleCheck --run-once` refuses to spawn a runner.

Use the Host worker plus the Web console (or the Host CLI) for Host-managed and
multi-project work:

```bash
# Host worker for local projects; registered projects are managed in the Web console.
uv run python -m node.host run --harness codex

# Register / inspect / remove Host projects.
uv run python -m node.host project add /path/to/project --profile project-profile.json
uv run python -m node.host project list
uv run python -m node.host project remove <projectId>
```

See [Projects and the local Host](../../../docs/projects.md) for the Host,
project profiles, workspace modes, delivery profiles and output directories.
Migrating Node Console to the generic Host UI is a separate follow-up.

### When Node Console is allowed to start

Node Console keeps supporting the legacy single-project flow (for example the
demo with `--no-runner`): an unregistered project, such as `P9` after
`scripts/run_demo.py --no-runner`, is not Host-managed and works as before.
`scripts/run_demo.py` **without** `--no-runner` starts a Host and registers demo
project `P9`; in that mode `P9` is Host-managed and Node Console will refuse to
start a second runner for it.

The demo state directory (`.agentconsistency/demo` by default) keeps that Host
registration across restarts. If you previously ran the default Host demo,
`--no-runner` alone reuses the coordinator database and `P9` stays Host-managed:
start from fresh demo state
(`uv run python scripts/run_demo.py --reset --no-runner`), or point Node Console
at an unregistered project id.

Node Console detects Host management from the coordinator's project node
directory response (`GET /v1/projects/{projectId}/nodes`):

| Directory response | Node Console behavior |
| --- | --- |
| `project.registered == true` (active Host registration with `hostId`, `hostLabel`, `workerNodeId`) | Host-managed: Start disabled, banner shown, `--run-once` refused (exit `3`) |
| `project.removed == true` (removed Host project tombstone) | Host-managed: Start disabled, banner shown, `--run-once` refused (exit `3`) |
| Configured node carries `host` metadata and `project` is absent (older coordinator fallback) | Host-managed: Start disabled, banner shown, `--run-once` refused (exit `3`) |
| `project.registered == false`, `project.removed == false`, `kind: "unknown"` | Legacy unregistered project: allowed as before |
| `project` and node `host` metadata both absent (older coordinator) | Legacy/unknown: allowed as before |
| Directory probe fails (coordinator unreachable/error) | Unknown: SwiftUI keeps existing behavior (does not classify); `--run-once` refuses to spawn and exits `3` |

The `project` object is additive and optional: no local paths, source
fingerprints or profile data are included, and older payloads without it decode
as before. Only the **configured** node's `host` metadata is used as the
older-coordinator fallback.

In the SwiftUI app the **Coordinator**, **Node** and **Task-ready** chips keep
their existing health/registration semantics. For a Host-managed project:

- a prominent banner in the status header and the **Node Runner** card names
  the project/Host, explains that Node Console is a legacy single-runner
  supervisor, and points to the Host worker + Web console / Host CLI;
- **Start Runner** and the Node menu item are disabled, and `startRunner()`
  re-probes the project node directory immediately before spawning, so a stale
  "legacy" status cannot start a runner once the project becomes Host-managed;
- the **Project Node Directory** card shows the project registration badge
  (`Host-managed project`, `Removed Host project` or `Legacy project`) and the
  `Host worker` node's Host label when reported; an empty Host-managed
  directory no longer tells you to start the legacy runner;
- **Open Web Client** remains available;
- **Task-ready** is never ready for a Host-managed/removed Host project and
  lists the reason.

`NodeConsoleCheck --probe` prints the project registration and Host-managed
verdict and still exits `0` when the probe itself succeeded; `--run-once`
prints `Runner policy: REFUSED (...)` and exits `3` without starting a runner.
See [Headless diagnostics](#headless-diagnostics-nodeconsolecheck).

## Prerequisites

- macOS 14 or later, Xcode with Swift 6 and the macOS SDK.
- A Sinan checkout with `pyproject.toml` and `node/runner/__init__.py`, Python 3.10+
  and `uv`. Set `AC_REPO_ROOT` if the console cannot locate the checkout.
- An authenticated Codex or Claude CLI to execute managed tasks. Building the
  console and probing registration require no harness login.

## Quick start

In one terminal, start the coordinator and web client from the repository
root. `scripts/run_demo.py` starts a Host and registers project `P9` by
default; Node Console is a legacy single-runner supervisor and will refuse a
Host-managed project, so pass `--no-runner` to keep the local stack in legacy
single-project mode for this node.

```bash
uv run python scripts/run_demo.py --no-runner
```

If an earlier Host demo run registered `P9` in the reused demo state, use
`uv run python scripts/run_demo.py --reset --no-runner` (or a fresh
`--state-dir`) so the project is legacy/unregistered again.

In another terminal, start the console from the same checkout.

```bash
cd native/macos/NodeConsole
swift run NodeConsole
```

The repository root is auto-detected from the working directory (or from the
built executable's location when launched inside the checkout). Defaults match
the local demo stack: `N3` / `P9` / `K1`, source `examples/demo/repo`,
assertion pack `examples/demo/ac01.json`. No harness is preselected: choose
**Codex** or **Claude** in Configuration before starting; validation blocks
Start until a harness is selected.

1. Check the header chips: **Coordinator**, **Node N3**, **Task-ready**,
   **Runner**. The console polls every `poll-seconds` (default 2s; at least 1s
   in the app).
2. Select a harness (**Codex** or **Claude**) if none is selected, then click
   **Start Runner**. The console builds and spawns
   `uv run python -m node.runner ...`, streams stdout/stderr into **Runner
   Logs**, and the runner sends its first D1 heartbeat immediately (then every
   15s). The node should appear in **Project Node Directory** and **Task-ready**
   should become **Ready**.
3. Click **Open Web Client** to create a task, approve corrections, and accept
   results in the browser client.

If the banner says **Host-managed project — legacy runner blocked**, the
coordinator reports that `P9` (or your configured project) is managed by a
Host. Start the stack with `scripts/run_demo.py --no-runner` for the legacy
Node Console flow (use `--reset` if the reused demo state already contains a
Host registration for `P9`), or manage the project with the Host worker and Web
console.

If the coordinator requires a node token, configure the
[environment, Keychain or session field](#node-token-handling) before starting
the runner.

### Run the packaged `.app`

```bash
cd native/macos/NodeConsole
./Scripts/build-app.sh          # release build + dist/NodeConsole.app (ad-hoc signed)
open dist/NodeConsole.app
```

When launched from Finder the app has no `AC_NODE_TOKEN` and a minimal `PATH`.
Use the Keychain or secure field for the token; `uv` and harness CLIs are
auto-detected in the standard user tool locations and the child `PATH` is
enriched accordingly.

### Headless diagnostics (`NodeConsoleCheck`)

From `native/macos/NodeConsole`, validate the configuration and probe a
running coordinator. `--probe` prints health, the node directory, the optional
project registration (`HOST-MANAGED`, `legacy/unregistered` or not reported by
an older coordinator) and the Host-managed verdict. `--run-once` probes the
project node directory first and refuses to spawn the runner when the project
is Host-managed/removed or the directory cannot be verified. To exercise
registration, use an isolated legacy project and queue. A runner started with
`--run-once` can execute a pending task.

```bash
swift run NodeConsoleCheck --help
swift run NodeConsoleCheck --harness codex --probe

# Only for a legacy unregistered project: launch the runner for one tick and probe.
swift run NodeConsoleCheck --coordinator http://127.0.0.1:8080 \
  --node N3 --project P9 --harness codex --run-once --probe
```

`--harness codex|claude` is required (no default); without it the CLI reports
`[harness] Select a harness (Codex or Claude) ...` and exits `1`.

`NodeConsoleCheck --help` lists all options. Exit codes: `0` ok, `1`
configuration/token issues, `2` probe failed, `3` runner failed **or runner
start refused** (Host-managed/removed project, or project node directory could
not be probed before `--run-once`), `4` usage error. The CLI never accepts a
token on the command line; it reads `AC_NODE_TOKEN` or the Keychain
(`--token-source automatic|environment|keychain|none`; the secure-field source
is app-only).

`--probe` reports the project registration and Host-managed status and still
exits `0` when the probe itself succeeded (even for a Host-managed project;
**Node readiness** will be `NOT READY`). `--run-once` prints
`Runner policy: REFUSED (...)` with the same explanation as the app and exits
`3` without spawning `uv` or the runner for a Host-managed/removed project or
when the project node directory cannot be read. It prints
`Runner policy: ALLOWED (legacy/unregistered project; no Host registration
detected)` for legacy projects. `--run-once` appends `--once` to the generated
runner command; the SwiftUI console never does that and always runs the
long-lived runner.

## Configuration reference

All non-secret fields are editable in the sidebar and can be persisted with
**Save Settings** (UserDefaults key
`com.agentconsistency.nodeconsole.settings.v1`, JSON `PersistedSettings`
schema v1). The token is not part of that schema.

| Field | Default / behavior |
| --- | --- |
| Coordinator URL | `http://127.0.0.1:8080`; must be `http(s)://`, no embedded credentials/query/fragment; trailing `/` stripped; a base path prefix is preserved |
| Web client URL | `http://127.0.0.1:8081`; same URL rules; opened in the default browser |
| Repository root | Empty → auto-detect (`AC_REPO_ROOT`, cwd ancestors, executable/bundle ancestors); must contain `pyproject.toml` and `node/runner/__init__.py` |
| Node id | `N3`; non-empty, no control characters; passed as `--node-id` |
| Project id | `P9`; non-empty, no control characters; percent-encoded as one path segment in `GET /v1/projects/{projectId}/nodes` |
| Capability ref | `K1`; passed as `--capability-ref`; compared with the directory's `capabilityRef` |
| Source repository | `examples/demo/repo`; relative to repo root or absolute; must be a directory |
| Assertion pack(s) | `[examples/demo/ac01.json]`; relative to repo root or absolute; at least one; duplicates removed preserving order; each passed as `--assertion-pack` |
| Harness | **No default — required**: select `codex` or `claude` explicitly; a missing selection is a validation issue and blocks Start; fixes managed-write flags below |
| Workspace root | `.agentconsistency/workspaces`; relative to repo root or absolute; must not be an existing file |
| Node store | `.agentconsistency/node.sqlite3` (or `:memory:`); relative to repo root or absolute; must not be a directory |
| Poll seconds | `2`; validated `0...20`; passed as `--poll-seconds` and used for status polling (clamped to 1s minimum in the app) |
| uv executable | Empty → auto-detect; explicit path relative to repo root or absolute; must be an executable file |
| Token source | `automatic` (default), `environment`, `keychain`, `session`, `none` (see below) |
| Repository root field | Persisted as an absolute path; empty triggers discovery on every launch |

Validation reports **all** issues at once and blocks Start until the resolved
configuration and token are valid. A harness must be selected explicitly: new
or reset configurations start with `harness == nil` and are never defaulted to
Codex; persisted settings that already contain an explicit harness keep it.
Path fields support `~`.

Node Console does not expose or pass Host project profiles, workspace modes,
delivery profiles or output directories. It always generates the legacy single
`node.runner --source ...` command below (when the project is not Host-managed).

### Generated runner command

```text
<repo-root> $ <uv> run python -m node.runner \
  --coordinator <coordinator-url> \
  --node-id <node-id> \
  --project-id <project-id> \
  --capability-ref <capability-ref> \
  --source <source-repo> \
  --workspace-root <workspace-root> \
  --store <node-store> \
  --harness <codex|claude> \
  --assertion-pack <pack> [--assertion-pack <pack> ...] \
  --poll-seconds <n> \
  [--codex-sandbox workspace-write --codex-approval-policy never]
  | [--claude-permission-mode acceptEdits]
```

Managed-write flags mirror the local demo launcher (`scripts/run_demo.py`):
Codex uses `workspace-write` + `never`, Claude uses `acceptEdits`, matching the
node's execution-guard requirements. The console does **not** expose `--model`,
`--plan-ref`, context-budget overrides or alternative sandbox modes; use the
Python runner CLI directly for those. `--node-token` is never passed on argv.

### Child environment

- Inherits the console environment (`HOME`, `TMPDIR`, locale, harness
  credentials) so Codex/Claude CLI auth continues to work.
- Always removes any ambient `AC_NODE_TOKEN`, then sets it **only** when the
  resolved token source yields a token.
- Sets `PYTHONUNBUFFERED=1` so runner output streams into the log view.
- Enriches `PATH` with `~/.local/bin`, `~/.cargo/bin`, `/opt/homebrew/bin`,
  `/usr/local/bin`, `/usr/bin`, `/bin`, `/usr/sbin`, `/sbin` after inherited
  entries (Finder launches have a minimal `PATH`).
- Adds `HOME` if the inherited environment lacks it.

---

## Architecture

```text
native/macos/NodeConsole/
├── Package.swift                     # SwiftPM (tools 6.0, macOS 14+), no external deps
├── Sources/
│   ├── NodeConsoleCore/              # testable core, no SwiftUI/AppKit
│   │   ├── Configuration/            # config model, validation/resolution, locator, uv resolver, persisted settings
│   │   ├── Secrets/                  # redacted NodeToken, token stores (Keychain/in-memory), token resolver
│   │   ├── Runner/                   # command builder, line decoder/log store, POSIX child process, runner service
│   │   └── Coordinator/              # HTTP base URL, health/directory/host models, status evaluator, Host-management + start policy, direct probe client
│   ├── NodeConsole/                  # SwiftUI app target (@main, AppDelegate, ConsoleModel, Views)
│   └── NodeConsoleCheck/             # headless diagnostics CLI built on NodeConsoleCore
├── Tests/NodeConsoleCoreTests/       # XCTest suite including opt-in integration tests
├── Resources/Info.plist              # bundle metadata for build-app.sh
├── Scripts/build-app.sh              # release build + ad-hoc signed .app bundle
└── README.md
```

Layer boundaries:

- `NodeConsoleCore` contains **all** configuration validation, command
  building, token resolution/redaction, process supervision, status decoding
  and status evaluation, including Host-managed project detection and the
  runner-start refusal policy. It imports only Foundation, CFNetwork, Security
  and Darwin, and is exercised by `swift test` without a window server.
- `NodeConsole` is the SwiftUI layer (`ConsoleModel` + views). It owns UI
  state, Keychain read caching, polling tasks, and `NSWorkspace`/`NSPasteboard`
  interactions. No business rules are implemented only in views.
- `NodeConsoleCheck` reuses the same core, giving a headless code path for
  configuration, probes and runner smoke tests.

Runner supervision: `PosixChildProcess` spawns the child with
`posix_spawn` in its own process group (`POSIX_SPAWN_SETPGROUP`, plus reset
signal defaults/mask, `cwd` set via `posix_spawn_file_actions_addchdir_np`,
stdin `/dev/null`, stdout/stderr pipes). `NodeRunnerProcess` decodes both
streams line-by-line and appends to a `RunnerLogStore` ring buffer; stop sends
`SIGTERM` to the process group, waits up to the grace period for both the
leader and group to disappear, then escalates to `SIGKILL`. The app stops the
runner in `applicationShouldTerminate` (`.terminateLater` until shutdown
completes); closing the last window quits the app.

Status evaluation is pure and deterministic (`CoordinatorStatusEvaluator`):
health probe result + directory probe result + expected node identity + local
runner-running flag → `ConsoleStatus`. The probe client and evaluator are
tested separately and together against a real loopback HTTP server.
Host-managed classification and the start refusal are pure helpers
(`HostManagementDetector`, `HostManagementPolicy`, `RunnerStartPolicy`) shared
by the evaluator, the SwiftUI model and `NodeConsoleCheck`, so the guard is
unit-tested without SwiftUI.

---

## Coordinator polling and status semantics

- **Transport**: `URLSessionConfiguration.ephemeral` with
  `connectionProxyDictionary` setting `HTTPEnable`, `HTTPSEnable`,
  `SOCKSEnable`, `ProxyAutoConfigEnable` and `ProxyAutoDiscoveryEnable` to
  `false`; cookies, URL cache, credential storage and cookie handling disabled;
  `waitsForConnectivity = false`; 2s request/resource timeout; cache policy
  `.reloadIgnoringLocalCacheData`. Requests include `Accept: application/json`,
  `User-Agent`, `X-Client-Kind` and `X-Client-Version`.
- **Endpoints**: `GET {base}/v1/health` and
  `GET {base}/v1/projects/{percent-encoded projectId}/nodes` (unfiltered
  directory; the console checks harness/capability itself so it can explain
  mismatches instead of just hiding the node). The directory response's
  additive fields are decoded tolerantly: optional top-level `project`
  registration metadata (`projectId`, `registered`, `removed`, optional `kind`,
  `hostId`, `hostLabel`, `workerNodeId`) and optional per-node `host` metadata
  (`hostId`, `hostLabel`, `sourceLabel`, `kind`).
- **No token and no identity**: both endpoints are unprotected in the
  coordinator contract. Probes never send `X-Node-Token`, `X-Node-Id`,
  `X-Actor`, `Authorization` or cookies. The console deliberately does not poll
  task lists/approvals, because that requires user identity it must not spoof.
- **Polling**: health and directory requests run concurrently, every
  `poll-seconds` (minimum 1s in the app), plus immediately on launch, manual
  Refresh, and runner state changes. Edits to coordinator/node settings take
  effect on the next tick (the current probe is not cancelled mid-flight).
  **Start Runner** additionally re-probes immediately before spawning (see
  [Runner lifecycle and logs](#runner-lifecycle-and-logs)).
- **Timing**: `checkedAt` is recorded after both probes complete; probe latency
  is displayed in tooltips and the node directory header.

### Task-ready definition

**Ready** means all of the following are true; otherwise the header lists each
reason explicitly:

1. Coordinator health returned HTTP 200 with `status: "ok"` (any other status
   is shown as **Degraded**).
2. The project node directory request succeeded.
3. The directory lists the configured `nodeId` in the configured project.
4. Its reported harness matches the configured harness; missing harness is an
   issue (older coordinator nodes may omit it).
5. Its `capabilityRef` matches the configured capability ref.
6. `lastSeen` is a valid ISO-8601 timestamp and is not stale: age ≤ 45s
   (`checkedAt - lastSeen`; strict `> 45s` is stale).
7. `availableActions` contains `write` (managed write node).
8. The configured project/node is **not Host-managed**: `project.registered`
   and `project.removed` are false and the configured node carries no `host`
   metadata. Legacy/unknown state passes; a Host-managed project is never
   task-ready, even when its node is registered and healthy.
9. The node runner process is currently running in this console.

If the runner just started, the node may still be absent from the directory
until its first heartbeat; the reason text explains the self-registration
delay. If a node is registered but has compatibility issues, it is shown as
**Registered (issues)** and the issues are listed under the directory and in
the task-ready reasons.

Other state handling:

- Health unreachable/HTTP error/timeout → **Unreachable** (red) and reasons;
  directory failure → **Unavailable**; both are best-effort and independent.
- Unhealthy health (`status != "ok"`) is **Degraded**, not ready.
- Node directory entries with missing/odd optional fields still decode;
  required contract fields (`nodeId`, `capabilityRef`, `lastSeen`,
  `availableActions`) missing → invalid response for the whole probe.
- Optional `project` registration metadata is additive:
  `registered == true` (active Host registration), `removed == true`
  (tombstone), or the configured node's `host` metadata (older-coordinator
  fallback) classify the project as Host-managed. `registered == false` +
  `removed == false` (typically `kind: "unknown"`) is a legacy unregistered
  project and keeps the existing behavior. A malformed `project`/`host` value
  is ignored rather than failing the required `nodes` list.
- A Host-managed or removed Host project keeps the health and node-registration
  chips unchanged but is never task-ready; the reasons explain the Host/project
  and that Node Console is a legacy single-runner supervisor. The **Node
  Runner** card and status header show a prominent banner and disable Start.
- When the configured node is absent from a Host-managed project's directory
  (offline Host worker, empty node list), the `project` metadata still catches
  the project; the reason no longer suggests self-registering a legacy runner.
- Directory failure is **Unknown** (not classified as Host-managed), so the
  SwiftUI app keeps its existing behavior; `NodeConsoleCheck --run-once` fails
  closed by refusing to spawn without a verifiable directory probe.
- `lastSeen` accepts whole-second (`...Z`) and fractional-second ISO-8601, plus
  numeric offsets.
- Initial state before the first probe is **Unknown**, not ready.

### Open Web Client

Validates the configured web client URL (`http`/`https`, no credentials) and
opens it with `NSWorkspace.shared.open(_:)` in the default browser. The button
does not embed a web view and does not pass any token or identity; browser
session/identity is whatever the web client's own configuration uses (in
production, the trusted auth proxy). The browser uses the system proxy, unlike
the console's direct probes.

---

## Node token handling

### Sources and precedence

| Source | Behavior |
| --- | --- |
| `automatic` (default) | `AC_NODE_TOKEN` → Keychain → secure field → token-less dev mode |
| `environment` | Only `AC_NODE_TOKEN`; missing/invalid is an error shown in the UI |
| `keychain` | Only the login Keychain item; missing/invalid/unreadable is an error |
| `session` | Only the SecureField value in memory; empty/invalid is an error; not persisted |
| `none` | Token-less dev mode; ignores env/Keychain/field and removes ambient `AC_NODE_TOKEN` from the child environment |

Fail-closed behavior for `automatic`: if a higher-precedence source is present
but invalid or unreadable (for example `AC_NODE_TOKEN` contains a newline, or
Keychain access is denied), the console reports an issue and does **not**
silently fall through to a lower-precedence token. Blank/whitespace-only env
values are treated as unset (matching the Python runner); tokens are trimmed
and validated to reject control characters/line breaks.

### Storage

- **Not persisted in project files, settings or the app bundle.** The token
  value is not a field of `NodeConsoleConfiguration` or `PersistedSettings`.
  UserDefaults stores only non-secret fields plus the token *source*; a saved
  `session` source is downgraded to `automatic` because the field is never
  written.
- **Keychain (opt-in, explicit)**: **Save to Keychain** stores a generic
  password in the user's login Keychain with service
  `com.agentconsistency.nodeconsole`, account `node-token`, label
  "Sinan Node Token". **Remove from Keychain** deletes it. The label is display
  metadata only: lookup/update/delete match on service + account, so items
  stored before the Sinan rename remain readable; such an item keeps its old
  label until it is deleted and re-saved. Nothing
  is written to the Keychain automatically. Reading is lazy and cached: when
  `AC_NODE_TOKEN` is present under `automatic`, the Keychain is not touched.
  The first read of an item created by a different code signature may trigger
  a normal macOS Keychain access prompt.
- **Secure field**: `SecureField` bound to an in-memory `@Published` string.
  It is cleared by the Clear button, after **Save to Keychain**, and on quit;
  it is never copied to the pasteboard by the app.
- **Environment**: `AC_NODE_TOKEN` in the app's environment (recommended for
  terminal launches and rotation; not written anywhere by the app).

### Transport to the runner

- Token **value** is passed to the child only as `AC_NODE_TOKEN` in the child
  environment; it is never an argv element, never `--node-token`, and never
  appears in the command preview (`AC_NODE_TOKEN=***` indicator only).
- Any ambient `AC_NODE_TOKEN` in the inherited environment is removed first,
  so choosing `none`/`session` cannot leak an environment token to the child.
- The console's own probes never send the token (health and directory are
  unprotected). The runner sends `X-Node-Token` to the coordinator's protected
  node routes; the console never handles user identity.

### Never logged

- `NodeToken` has a redacted `description`/`debugDescription`; raw access is
  limited to `withRawValue` for trusted sinks (child env, Keychain write).
- `RunnerCommand`'s `description`/`debugDescription` use the redacted preview.
- `RunnerLogStore` passes every line through token redaction **before**
  storing; this also catches a token split across pipe chunks (lines are
  reassembled first) and tokens echoed by a harness. Both stdout and stderr
  are redacted; copied logs use the redacted buffer.
- Token validation/Keychain error messages never include the token value.
- Tests assert the synthetic token is absent from command previews, argv,
  child logs, copied/log-store snapshots, persisted settings JSON and token
  summaries.
- The console itself writes no log file and performs no telemetry. Runner
  stdout/stderr only exists in the in-memory bounded buffer (1000 lines).

### Threat model / limits

- The child environment is visible to same-user processes (for example
  `ps eww`); environment passing is a deliberate compatibility choice matching
  `node.runner`'s documented `AC_NODE_TOKEN` contract. Prefer Keychain or
  short-lived environment tokens on shared machines.
- The app is ad-hoc signed, not Developer ID signed or notarized, and not
  sandboxed; the Keychain item uses default login-Keychain protection. A
  production build should use a stable Team ID so Keychain ACLs stay attached
  to the app across updates.
- Token rotation is supported by the coordinator (comma-separated list) but
  the console stores one token value; rotate by updating the env/Keychain. The
  console does not hot-reload a token into an already running runner (restart
  the runner).
- The console does not display token values, not even masked/partially.

---

## Runner lifecycle and logs

- **Start preconditions**: resolved configuration valid, token resolution has
  no issues, no runner is active, and the project is not classified as
  Host-managed by the latest status. Issues are listed in the sidebar and Start
  is disabled with the first issue (or the Host-managed explanation) in its
  tooltip. The **Node** menu's Start Runner item is disabled while the project
  is Host-managed.
- **Host-managed guard before spawn**: `startRunner()` first refuses immediately
  if the current status is Host-managed. Otherwise it re-probes health + the
  project node directory right before spawning (the button is disabled while
  this check runs). If the fresh directory reports an active Host registration,
  a removed Host project, or the configured node carries `host` metadata, the
  console shows the refusal message, keeps Start disabled, and spawns nothing.
  If the configuration (coordinator/node/project/capability/harness) changes
  while the probe is in flight, the console refuses to spawn and asks you to
  start again. Transient unknown state — before the first probe, a failed
  directory probe, or an older coordinator without metadata — keeps existing
  behavior and does not block the legacy runner.
- **Spawn**: `uv` resolved to an absolute executable; child runs in the
  repository root with the generated argv and environment; own process group;
  stdin `/dev/null`.
- **Logs**: stdout and stderr are read on separate background readers, decoded
  line-by-line (`\n`/`\r\n`, partial lines and split UTF-8 handled), stamped
  with local time and stream (`OUT`/`ERR`/`SYS`), redacted, and stored in a
  1000-line ring buffer. A trailing unterminated line is flushed on exit.
  System lines record the redacted launch command, start pid, and exit status.
  Output is streamed to the UI in order; **Follow** auto-scrolls, **Copy**
  copies redacted lines, **Clear** empties the buffer (line ids stay monotonic).
- **Exit handling**: `ProcessExit` reports exit code or terminating signal;
  non-zero exits show a warning banner and the exit line. Exit is reported
  after both pipes drain (bounded to 2s so a stray descriptor in a grandchild
  cannot hang completion).
- **Stop**: `SIGTERM` to the whole process group, wait up to 5s for leader and
  group to exit, then `SIGKILL` to the group (and leader fallback), wait up to
  2s. State is `stopping` while in progress; the outcome distinguishes
  graceful termination, forced kill, already-exited, and failed-to-stop. A
  failed stop puts the runner back to running so it can be retried.
- **Quit**: `applicationShouldTerminate` returns `.terminateLater` when the
  runner is active, stops polling, stops the runner with a 5s grace period,
  then replies; the last window closing quits the app. There is one runner per
  console; no auto-restart (a crashed runner stays exited until restarted).
- The console reports process exit. Check the coordinator for task state and
  control receipts. The [Python runner](../../../node/README.md) manages
  harness execution and needs an authenticated CLI for real tasks.
- The runner may emit its own startup line about whether a node token is
  configured; it never prints the value, and the console redacts it anyway.

---

## Build, test and package

```bash
cd native/macos/NodeConsole

# debug build (all targets)
swift build

# full test suite (hermetic; live/keychain tests skip unless opted in)
swift test

# Use an isolated coordinator with no pending tasks and configure AC_NODE_TOKEN if required.
NODECONSOLE_LIVE_COORDINATOR_URL=http://127.0.0.1:8080 \
  swift test --filter LiveCoordinatorIntegrationTests

# opt-in login Keychain round-trip (uses a random service and deletes it)
NODECONSOLE_RUN_KEYCHAIN_TESTS=1 swift test --filter testKeychainTokenStoreRoundTripOptIn

# package a macOS .app bundle (release, ad-hoc signed)
./Scripts/build-app.sh
```

`Scripts/build-app.sh` options: `--debug`, `--output DIR`, `--no-sign`,
`--help`. It builds the release binary, assembles
`dist/NodeConsole.app/Contents/{Info.plist,MacOS/NodeConsole,Resources/README.md}`,
validates `Info.plist` with `plutil -lint`, signs ad-hoc with `codesign --sign -`,
verifies with `codesign --verify --deep --strict`, and runs the bundled binary
with `--version`. The bundle targets the build host's architecture.
For a universal binary, use `swift build -c release --arch arm64 --arch x86_64`
and re-sign the bundle after replacing the executable.

Test layout (XCTest, `Tests/NodeConsoleCoreTests/`):

| Area | What is covered |
| --- | --- |
| Configuration / URL / locator / uv | URL validation & normalization, loopback detection, path-segment encoding, repo discovery order, uv/PATH resolution, all configuration validation branches and issue aggregation, probe-plan derivation, persisted settings round-trip/corruption/session downgrade |
| Token handling | validation/trim/control chars, redacted descriptions, redaction of repeated/chunk-split occurrences, resolver precedence/fail-closed/missing/invalid/read-error matrix, in-memory store, opt-in Keychain round-trip, no token fields in settings JSON |
| Command builder | exact Codex/Claude argv, managed-write flags, repeated packs, paths with spaces/quotes, token only in child env, ambient env token removal, preview redaction, `:memory:` store, missing-pack error, PATH enrichment |
| Logs | line decoding (CRLF, partial, split UTF-8, invalid bytes, EOF flush, empty lines), ring buffer, monotonic ids, redaction, update ordering |
| Child process / runner service | stdout/stderr/exit code, cwd/env/dev-null stdin, signaled exit, SIGTERM graceful stop, SIGTERM-ignored → SIGKILL escalation, grandchild process-group kill, already-exited stop, partial-line flush, double-start rejection, launch failure state, restart after exit, child-echoed token redaction |
| Coordinator status | health/directory/error decoding tolerance, timestamp formats, evaluator readiness matrix (health, registration, harness/capability/stale/write-action issues, runner state, multi-node selection, initial state), direct-session proxy-disable config, request anonymity |
| Host-managed guard | tolerant decoding of optional `project` registration metadata and node `host` metadata (active, legacy, removed, old payload without metadata, malformed fields); detection (active registration with offline worker, removed tombstone, legacy unregistered, old payload, configured-node host fallback, other-node non-trigger); evaluator exposure/reasons and unchanged legacy readiness; pure `RunnerStartPolicy`; refusal wording/banner titles/registration summaries; `NodeConsoleCheck --help`, `--probe` reporting and `--run-once` refusal (exit `3`, no `uv` spawn, fail-closed on unverifiable directory) against a loopback stub |
| Loopback probe client | real POSIX-socket HTTP server on 127.0.0.1: request paths/headers/no-token, project-id encoding, success/error/malformed/timeout/connection-refused mapping, probe+evaluator integration, dead `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` environment, URLError mapping |
| Live (opt-in) | real coordinator health/directory probe; real `uv run python -m node.runner` launched through `NodeRunnerProcess`, D1 self-registration, task-ready, token env + no token in logs, graceful SIGTERM stop, readiness drop after stop |

The suite is hermetic by default: it starts only a local 127.0.0.1 test socket
and shell stubs, makes no external network calls, starts no real model turns,
and skips the live-coordinator and login-Keychain tests unless the documented
environment variables are set. The `NodeConsoleCheck` policy tests launch the
built CLI binary against a loopback stub with a marker-only fake `uv`; the
refusal cases assert the fake `uv` is never invoked, and no test starts the
real Python runner.

## Troubleshooting

| Symptom | Likely cause / fix |
| --- | --- |
| "Repository root could not be located automatically" | Launch from the checkout, set `AC_REPO_ROOT`, or choose the checkout with **Browse…**. The root must contain `pyproject.toml` and `node/runner/__init__.py`. |
| "Could not find `uv`" | Install `uv` or set the uv executable path in **Advanced runner paths**; the console searches `PATH` plus `~/.local/bin`, `~/.cargo/bin`, `/opt/homebrew/bin`, `/usr/local/bin`, `/usr/bin`, `/bin`. |
| Coordinator chip shows Unreachable | Start the coordinator; verify coordinator URL/port; confirm no firewall blocks loopback. Probes are direct and ignore system proxies. |
| Start Runner is disabled / "Host-managed project — legacy runner blocked" | The coordinator reports that the configured project is managed by a Host (or is a removed Host project). Node Console is a legacy single-runner supervisor and will not start a second runner. Use the Host worker + Web console, or restart the demo with `scripts/run_demo.py --no-runner` for the legacy flow. |
| `NodeConsoleCheck --run-once` exits `3` with `Runner policy: REFUSED` | The project is Host-managed/removed, or the project node directory could not be probed. Run `--probe` to inspect the registration; use the Host worker/Web console for Host-managed projects, or fix coordinator connectivity for a legacy project. |
| Prompt says "The coordinator, node or project settings changed while checking the project directory" | The configuration was edited during the pre-spawn probe. Review the settings and click **Start Runner** again. |
| Node chip shows Not registered | Start the runner, check logs for coordinator errors (often a token mismatch → `403 NODE_FORBIDDEN` in runner logs), and wait for the next heartbeat. |
| Node chip shows Registered (issues) | Read the issue line: harness/capability mismatch, stale heartbeat, missing write action, or invalid `lastSeen`. |
| Runner exits immediately | Expand logs; common causes: missing `ac01.json` pack, missing source directory, invalid token, or `uv` failing to sync. |
| "No node token is stored in the Keychain" | Save the token first, or choose `automatic`/`environment`/`none`. |
| Keychain prompt / access error | Unsigned/ad-hoc builds may prompt on first read; choose Always Allow, or use `AC_NODE_TOKEN` for terminal launches. |
| Open Web Client does nothing | The web client URL must be a valid `http(s)` URL and the browser client must be running; the console only opens the default browser. |

## Limitations

- Node Console is a **legacy single-project runner supervisor**. It does not
  manage Host projects, project profiles, workspace modes, delivery profiles or
  output directories, and it refuses to start a runner for a Host-managed or
  removed Host project. Use the Host worker + Web console / Host CLI for
  multi-project work; migrating Node Console to the generic Host UI is a
  separate follow-up.
- The console manages one runner at a time. It has no automatic restart. Use
  the Python runner directly for advanced model, context and sandbox options.
- **Task-ready** checks registration, capability, heartbeat, Host-managed state
  and process state. Actual execution also depends on harness authentication
  and task acceptance.
- Coordinator probes bypass system proxies. The browser uses its own proxy
  settings when opening the web client.
- The local bundle uses ad-hoc signing for the host architecture. Packaging
  does not provide notarization, a sandbox, hardened runtime or automatic updates.
- The CLI checks the shared core. Check the SwiftUI controls, Keychain prompts,
  file selection and quitting with an active runner separately on a desktop.
