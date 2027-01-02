# Projects and the local Host

Sinan uses one generic **Host** per workstation instead of one command per
project. The Host owns the local project registry, validates the selected
directory, exposes only a one-way fingerprint to the coordinator and starts
one isolated worker per project. The browser chooses from the
projects visible in the coordinator and can add a directory through a local,
token-protected Host bridge.

## Ownership model

| Component | Owns | Never owns |
| --- | --- | --- |
| Local Host | Canonical source paths, explicit project profiles, worker processes, per-project state/output directories, Admin token | User identity, project ACL, task/approval authority |
| Coordinator | Stable `projectId`, display metadata, Host binding, project ACL intersection, tasks, sessions, evidence | Local filesystem paths, directory browsing, worker processes |
| Web client | Project switcher and local Host directory chooser (only when the bridge is configured) | A remote filesystem browser or browser-held Host token |
| Worker node | One project binding and its isolated workspaces | Any second project, or changing its bound directory |

`GET /v1/projects` and `GET /v1/projects/{projectId}` expose only bounded
metadata: display name, kind, leaf source label, host label, online counts and
the profile summary. They never return an absolute source or profile path.
The raw path appears only in the Host-local Admin API
(`GET http://127.0.0.1:<port>/v1/projects`) used by the local chooser.

## One Host, many workers

Start one Host on the machine that owns the project directories:

```bash
uv run python -m node.host run \
  --coordinator http://127.0.0.1:8080 \
  --data-dir ~/.sinan/host \
  --host-id host-laptop \
  --host-label "My workstation" \
  --harness claude
```

The Host listens on loopback (`127.0.0.1:8787` by default) and writes a
`0600` Admin token to `<data-dir>/host.token`. For every registered project it
starts and supervises a separate `node.runner` process with its own node ID,
store, workspace root, worktree root, output directory and log:

```text
<data-dir>/projects/<projectId>/
  node.sqlite3
  workspaces/
  worktrees/        (unless the profile sets workspace.worktreeRoot)
  output/           (unless the profile sets outputDir)
  runner.log
```

State and workspaces must stay outside every project source. The Host also
refuses project directories that overlap each other or its own data directory,
so one file belongs to at most one project. Node IDs and IDs are persisted, and
a project directory that disappears or changes its Git layout is marked
`degraded` instead of being silently rebound.

Workers are registered under the Host's logical project id. A template can
provide an explicit `nodeId` (the demo uses `N3`); otherwise the Host generates
one such as `host-laptop:w-0123abcd`. The Host rotates no credentials and keeps
no parallel state outside its data directory. A single-instance lock prevents
two Hosts from using the same data directory at once.

## Adding and selecting a project

### In the web console

When a local Host bridge is configured, the topbar project switcher lists
projects from the coordinator and offers **Add project**:

1. Browse or type a directory on the machine running the Host.
2. The Host inspects the directory and shows Git root/folder status, blocking
   path conflicts, warnings and detected profile candidates.
   For a directory with no valid profile, the preview can return `suggestedChecks`.
   Each entry pairs a top-level filename (`marker`) with a technology (`kind`).
   The fixed list covers Python, JavaScript, Rust, Go, Java and Markdown.
   This hint checks regular filenames only, skips symlinks and runs no project
   commands. It changes neither `canAdd` nor any permission.
3. Review a configured profile and choose **Add and start**. If no profile
   exists, choose a code check or an analysis document draft. With several
   options the owner must select one. Other layouts need operator-configured
   [tests](test-runners.md) or [file checks](assertion-packs.md).
4. The Host writes the registry and token, calls the coordinator node-protocol
   registration, starts the worker, and the coordinator starts listing the
   project. The console selects it and shows its worker in the wizard.

### Starting with code checks

Start with a trusted folder or Git root on macOS, a writable worker, and
the [restricted test runtimes](test-runners.md#restricted-starter-tests-on-macos).
The [personal guide](personal-guide.md#接入代码项目) shows the steps in Chinese.
The starter works with an isolated copy only. Existing profiles, including
invalid ones, take precedence. Resolve them before adding the project.

| Engine | Source under `src/` | Tests anywhere under `tests/` |
| --- | --- | --- |
| Python unittest | `.py` | Importable `test*.py` files with unittest cases |
| Python pytest | `.py` | `test_*.py` or `*_test.py` with the trusted Host installation |
| JavaScript node:test | `.js`, `.cjs`, `.mjs` | `*.test.js`, `*.test.cjs`, `*.test.mjs` |

The same pairs may occur in up to eight nested modules. For example,
`apps/orders/src/` and `apps/orders/tests/` produce a proposal with
`cwd: "apps/orders"` and both paths relative to the repository root.
Select one primary module, then optionally choose up to three additional
modules for regression checks. Only the primary source root may be edited.
Additional modules use built-in launchers. A registered local adapter can
serve as the primary. All source and test roots must be disjoint.
Changing the selection or its order invalidates the validation receipt.
See [joint checks](test-runners.md#joint-module-checks) for read access,
dependency hints and per-module evidence.

Discovery stops at the first source, test, dependency, generated or build
directory on a path. Modules need both matching source and tests. More than
eight matches disable nested proposals rather than presenting a partial set.
All files still count toward inspection limits. Use a reviewed profile for
cross-module builds, interleaved tests or larger trees.

The Host uses filenames and metadata to propose checks. A manifest is
optional. Top-level `pyproject.toml`, `setup.py`, `setup.cfg`,
`requirements.txt` and `package.json` can explain missing inputs. No package
script, project interpreter, dependency installer or model runs on inspection.
The Host scans up to 4,096 entries including the root, omits `.git`, and
allows up to 64 MiB. Tests have an additional limit of 32 MiB, 8 MiB per
file, 512 matching files and 512 cases. Links, non-regular files and unreadable
trees block the starter. The Host also recognizes `pytest.ini` and `.pytest.ini`.
Unregistered framework hints remain manual. A registered [test adapter](../examples/code-adapters/README.md)
can declare other roots, for example `shop/calc/` and `shop/checks/`. The
matching marker is a file in the inspected tree. Multiple matches require
a choice. The selected adapter and both directories appear before execution.

Use the existing Host Admin API. The local Web bridge adds the `/api/v1/host`
prefix in place of `/v1`. Keep that bridge restricted to trusted owners.
Built-in launchers use the restricted test environment. Host-registered
tools execute with the local account's permissions, including network and
filesystem access. Use a dedicated low-privilege worker and trusted projects.

1. POST `/v1/projects/preview` with `path` and optionally `kind`. A
   `codeDrafts` entry describes the engine, command example, working directory,
   write and test paths, file count, timeout and status. A blocked proposal
   carries a reason. A ready proposal carries a revision bound to source
   identity, tree metadata, engine, runtime and adapter files. The command
   is a display example. The actual launcher is fixed by the Host.
2. After reviewing scope and trust, POST the same path and kind to preview
   with `validateCodeDraft` set to the selected revision and
   `confirmTestRun: true`. A local adapter also requires `confirmOperatorRun: true`
   after the permission warning. The Host checks a private copy once with a
   30-second test timeout per suite. To include consumers, send
   `relatedRevisions` as an ordered array of one to three other revisions
   in **both** validation and activation. Omit it for a single suite.
   Parallel probes return `TEST_ALREADY_RUNNING`.
   The response adds `validation` with status, counts and a bounded reason.
   A nonempty, complete pass earns a single-use `validationId` for up to
   ten minutes. A repeat check of the same successful revision during that
   period reuses the pending receipt. A failure, skip, missing dependency,
   timeout or incomplete report cannot enable the profile. Inspecting the
   folder again has no execution side effect.
3. POST `/v1/projects` with `path`, `kind`, `confirmCodeDraft: true`,
   `codeRevision` and the matching `validationId`. Include a display name if
   desired. Do not mix this request with `profilePath` or document validation.
   The Host rechecks the revision and conflicts, consumes the receipt and
   writes `project.json`, `checks.json` and `runner.json` under a fresh
   private `<data-dir>/profile-*/`. Failed registration removes the new
   configuration. If a response is lost, inspect registered projects before
   deciding what to do. A changed or expired review requires fresh validation.
4. Review a single grant inside the declared source directory. A new
   `CODEUNIT` group requires actual changes within scope, preservation of
   passing cases and protection of the test directory. The coordinator
   checks the advertised catalog, and the worker checks the goal again at
   execution. The actual task may narrow its grant to a file or subdirectory.
   A single filename in the request can be selected explicitly. No version
   continuation, test editing, package installation or approval shortcut is
   part of this template. Accepted changes are applied to the project directory;
   the Host output mirror remains as a separate copy.

The wizard can preview [requirement checks](test-runners.md#requirement-driven-checks)
when the worker advertises a pinned code suite. The module and suite are bound
to the reviewed plan. A tool may also declare an example function. Never send
untrusted repository commands or choose a module based on a case name.

The test files and minimum passing case set are [pinned](test-runners.md#restricted-starter-tests-on-macos).
Both copies must run the same cases and retain every reviewed case.
Additional features need separate review and may need new tests.

### Refreshing a registered code project

Use the local project menu or the authenticated Host `POST /v1/projects/refresh`.
All three requests use the same project ID. No local path, command or profile
override is accepted.

1. Send only `projectId` to rescan. The Host compares the previously approved
   test directories against their pinned digests without running code.
   `changedSources` names modules whose tests changed or could not be read.
   `activeSources`, `activeEngines` and `previousCount` describe the old selection.
2. Add `validateCodeDraft`, `confirmTestRun: true` and the same optional
   adapter consent and ordered related revisions as above. Review
   `validation.modules` for joint checks and `validation.changes` for counts.
   Removals are checked per module. More checks elsewhere cannot compensate.
3. Send `projectId`, `codeRevision`, the same related revisions if any,
   `confirmCodeDraft: true` and the single-use `validationId`. The receipt
   binds the current installation and configuration, expires after ten minutes
   and cannot be reused for initial setup or another project.

The Host checks the local lease, inbox and recheck queue before stopping an
idle worker. Registration with `requireIdle: true` checks the existing Host,
node, project, source and all nonterminal tasks in one coordinator transaction.
It invalidates the earlier catalog until the next heartbeat. A pending review
or queued task prevents activation. Failed activation retains the old profile
and attempts to restart the original worker. Later crashes follow normal Host
supervision. Inspect the project after an ambiguous response. An offline
worker stays offline until started. Manual profiles remain operator-managed.
Use a separate reviewed profile for intentional engine or scope changes, or
**Remove tests** to restore the general workspace and clear the reviewed suite.

### Rechecking a saved change

An inconclusive test report can leave a personal task in `VERIFYING`.
The worker releases its local slot. The overview can display the previously
confirmed diff for this run with an unverified label. The historical preview
has size limits and may be redacted. Evidence summaries never carry the diff.

For a current three-member starter, the local owner can POST
`/v1/projects/recheck` with `projectId`, `taskId`, `runId`, `bundleId` and
`confirmTestRun: true`. A 202 response means queued. Read the task and latest
evidence to establish the outcome. The Host accepts one request per saved
inconclusive bundle. Never retry an ambiguous POST automatically. Once idle,
the worker checks the project, run, epoch, latest evidence, approval policy,
rules, suite and saved workspace before executing tests again. The original
coding tool is never invoked. A changed binding or lost worker state requires
a fresh review. A consumed request interrupted before a new report can require
a new task. There is no forced export or automatic approval.

This action requires successful scope and test-protection results, an
inconclusive regression check and no missing checks or unresolved effects.
It is unavailable for failed tests, separate approval duties, multiple votes
and independent verification contracts.

### Starting with a general AI workspace

An unconfigured directory, including an empty folder or an old repository with
several languages and directory layouts, can start with **General AI workspace**.
This draft does not require a framework, test command, source directory or test
directory. After its samples validate and the user confirms, the AI agent works
in an isolated copy on code and documents. Acceptance requires an actual change;
the same profile also advertises the analysis checks for `docs/analysis.md`, so
the project can run either code or analysis tasks.

The general workspace does not install dependencies or run the project's test
framework by default. Its code acceptance check proves that an allowed change
occurred, not that the change is correct. When a reviewed test suite is wanted,
choose **Add tests** in the project switcher. The Host discovers the same code
drafts described below, runs the selected tests in a temporary copy only after
explicit confirmation, and replaces the generated workspace profile with one
that carries the reviewed `CODEUNIT` checks and still keeps `AGENTWORK` and
`ANALYSISDOC`. The selected tests are validated again before activation.

The generated workspace profile:

- uses `isolated_copy` and excludes common dependency, build and cache directory
  names and symlinks as described below;
- applies changed files to the project directory after final acceptance and
  still keeps the normal Host output mirror;
- refuses to overwrite local project files that changed after the task started
  and reports the apply conflict instead of replacing them. The accepted mirror
  is preserved first, and the conflict paths plus an explicit retry entry are
  shown in the task page.

A completely empty directory, a project without a marker, and a project whose
`docs/analysis.md` already exists can all use the general workspace. Use the
analysis-only draft when a fixed Markdown template with no code changes is
wanted instead.

The **Output** action in the project switcher is the Host-local configuration
for the generated output behavior. It can disable writing accepted changes back
to the source, or name one additional output directory outside the project and
Host state. The worker restarts after saving. See
[accepted outputs](outputs.md#applying-to-the-project).

Once a reviewed code test suite is active, the project switcher also offers
**Test setup** for an optional dependency install or build command that runs
before the fixed tests. It is available only on Host-generated code profiles,
requires explicit trust confirmation and a 1–600 second timeout, and is stored
in the Host's local runner configuration, not in the project or task. The
command runs with the Host user's permissions in each disposable test snapshot;
the Host refuses to change it while tasks are running and restarts the worker
after saving. Disabling it removes the setup command. See
[test runners](test-runners.md#optional-dependency-and-build-setup).

The project switcher also offers **Remove tests** on a Host-generated profile
with reviewed code tests, and **Use general workspace** on a Host-generated
analysis-only profile. The action asks for explicit confirmation, refuses while
tasks are running or queued, writes a fresh general workspace profile, clears
the reviewed tests and any test setup, preserves the Host's Output settings and
restarts the worker. The previous profile directory remains on disk but is no
longer active. The general workspace can later add reviewed tests again through
**Add tests**. Manual profiles are never changed by this action.

For general code tasks the simple task form also has a local fallback that does
not call the AI goal-draft service. Enter one or more project-relative files or
directories (comma-separated, with a trailing `/` for directories) under
**Allowed paths for local planning**, then choose **Plan locally from allowed
paths**. This produces a normal Goal with explicit allow clauses for review;
it never widens permissions or creates a task without the usual confirmation.

### Starting with a document draft

An unconfigured folder with a recognized marker such as `pyproject.toml`,
`package.json` or `README.md` can instead start with the narrower analysis-only
draft. It still requires a marker and no occupied `docs/analysis.md` path. The
general workspace above is the choice for empty folders, a pre-existing analysis
file, or a project that also needs code changes.

The example applies equally to a mixed-language project. The target
`docs/analysis.md` does **not** need to exist: the task creates it in an isolated
copy. A new project or a historical project with an existing `docs/` directory
and no analysis file can therefore use the draft. A read-only worker, an existing
profile (including a broken one), or a blocked `docs/analysis.md` path still needs
manual setup. A symlink cannot act as a marker.

The generated analysis profile excludes common dependency, build and cache
directory names at any depth and sets `workspace.symlinkPolicy` to `skip`. This
keeps installed dependencies such as `node_modules`, build products such as
`target`, local caches and symlinks out of draft validation, the task's isolated
copy and the analysis context. Excluded content is deliberately unavailable to
the analysis task. The names are stored in the generated profile; see
[workspace providers](workspace-sessions.md) for `workspace.exclude` and use a
custom profile if a project needs a different set.

1. Select **Validate draft on samples**. The Host checks the isolation
   constraints, validates the profile and assertion pack, and runs its
   deterministic verifier on temporary good and bad samples. The project
   stays unregistered. No model, package manager or project script runs.
2. Choose **Enable analysis and start** to save the two files in a fresh
   private `<data-dir>/profile-*/` directory and register the worker. Returning
   to the chooser discards the browser's validation. No file is added to
   the source tree during onboarding. After a task is finally accepted, the
   generated profile applies `docs/analysis.md` to the project and the Host keeps
   an output copy as well.
3. When the worker is online, choose **analysis** in the new task form and
   keep `docs/analysis.md`. The task uses an isolated copy with the generated
   exclusions and symlink policy. The
   [analysis-doc@v1 contract](analysis-doc.md) supplies the headings. The
   `ANALYSISDOC` group checks existence, changed-path scope, material IDs and
   headings. The task's write boundary allows only the selected Markdown file.

The samples exercise those four rules. They cannot establish the quality of a
document, model availability, installed project dependencies or passing code
tests. For a reviewed test suite, choose code checks during setup or supply a
verified runner and pack. For arbitrary languages and layouts, use the general
workspace instead of the language-specific code draft.
Registration and project removal follow the usual ownership and ACL rules.
The Host Admin API also exposes `POST /v1/projects/{id}/test-setup` with
`enabled`, `command`, `timeoutSeconds` and explicit `confirmSetup`, and
`POST /v1/projects/{id}/reset-profile` with explicit `confirmReset`; the local
Web bridge exposes both under `/api/v1/host/projects/{id}/...`.

The local bridge uses its existing authenticated POST routes. The first
`/v1/projects/preview` returns a reviewable `profileDraft` and/or
`workspaceDraft` with a revision. The general workspace draft contains
`AGENTWORK`, which requires an actual workspace change, and the analysis checks;
it has no built-in test runner. Preview again with `validateDraft` set to that
revision to obtain a one-use `validationId`, valid for up to ten minutes on that
Host. The final `/v1/projects` request requires both that ID and
`confirmDraft: true` in place of `profilePath`; add
`draftKind: "workspace"` when activating `workspaceDraft`. The Host rebuilds the
selected template and checks the directory identity, conflicts and output path
again.
Changes to those inputs invalidate the review. Files elsewhere in the project
can still change. No browser-supplied command, pack or profile body is accepted.

### Supplying a profile

Detection lists candidates such as
`.sinan/project.json`, `.agentconsistency/project.json`,
`project-profile.json`, `sinan.project.json` and `.sinan/*.json`. A valid
profile must define at least one assertion pack; Sinan does not start an
unverifiable worker. A profile may set `source`, and if it does, that source
must resolve to the directory selected in the chooser.

A profile for a local project can be as small as:

```json
{
  "schemaVersion": "1",
  "source": ".",
  "workspace": {
    "defaultMode": "auto",
    "allowedModes": ["isolated_copy"]
  },
  "assertionPacks": ["acceptance/ac01.json"]
}
```

See [examples/notes-project](../examples/notes-project) for a ready-to-add
second project.

### With the Host CLI

```bash
# list local registrations (includes Host-local paths)
uv run python -m node.host project list --data-dir ~/.sinan/host

# add a project with an explicit profile
uv run python -m node.host project add /path/to/project \
  --profile /path/to/project/.sinan/project.json \
  --display-name "Billing service" \
  --data-dir ~/.sinan/host

# retire a project; active tasks must be finished or cancelled first
uv run python -m node.host project remove <projectId> --data-dir ~/.sinan/host

# enable a reviewed dependency/build setup; --confirm records explicit trust
uv run python -m node.host project test-setup <projectId> \
  --command "npm ci --ignore-scripts" --timeout 300 --confirm \
  --data-dir ~/.sinan/host

# remove that setup command
uv run python -m node.host project test-setup <projectId> --disable \
  --data-dir ~/.sinan/host

# remove reviewed tests and restore the general workspace
uv run python -m node.host project reset-profile <projectId> --confirm \
  --data-dir ~/.sinan/host
```

The CLI accepts `--project-id` and `--node-id` for stable migrations and
pre-provisioned per-node token maps. Without `--project-id`, the coordinator
allocates a random `prj-<uuid>` id.
`test-setup` requires `--confirm` before enabling a command and refuses to
combine `--disable` with `--command`; both it and `reset-profile` push the
explicit confirmation flags to the local Host Admin API. They are available
only for Host-generated profiles, preserve Output settings unless explicitly
changed, and leave running or queued tasks untouched by returning an error.

## Directory selection and trust boundaries

Directory browsing is a **local-machine management capability**, never a
general remote filesystem browser.

- The Host Admin API binds to loopback by default and requires a bearer token.
  Binding it elsewhere requires `--allow-remote-admin`; operators must place it
  behind their own trusted network control.
- The web server talks to the Host through an explicitly configured
  `--host-bridge` URL and token file. The browser never receives the token or
  the Host URL. Requests are proxied server-side only on an exact allowlist:
  capabilities, status, Host project list/add/remove, preview and directory
  listing.
- In `trusted-header` mode the Host bridge is disabled unless
  `--host-bridge-allow-trusted` (or `AC_WEB_HOST_BRIDGE_ALLOW_TRUSTED=1`) is
  set, and every bridge request still requires a valid trusted identity.
  Opting in means every authenticated user of that web server can browse
  directories on the bridged Host; enable it only for a single-admin deployment
  or behind additional authorization.
  Non-loopback Host URLs require `--host-bridge-allow-remote`, and non-loopback
  browser clients require `--host-bridge-allow-remote-client`.
- State-changing bridge calls (POST/DELETE) reject cross-origin `Origin`
  headers and require `Content-Type: application/json`; browser requests from
  another origin cannot trigger project registration or removal.
- The public Caddy edge does not allow any `/api/v1/host/*` route. It allows
  only read-only project registry GETs; project writes and directory browsing
  stay on the local bridge.
- Remote Hosts register projects through their own Host CLI or Admin API. The
  Web console only lists and selects projects that appear in the coordinator.
  Node Console on macOS remains a legacy single-runner supervisor: it does not
  register Host projects and refuses to start its direct runner for a
  project/node detected as Host-managed.

Host-local path fields are rejected by the coordinator registration endpoint
(`PR3_registerNodeProject`), including `path`, `sourcePath`, `workspacePath`,
`directory` and `root`. The registration request contains only a leaf
`sourceLabel`, a `sha256:` fingerprint, host metadata and bounded profile
summary fields.

Git directories are used as Git worktree projects only when the selected
directory is the repository root. Selecting a subdirectory inside a Git
repository is allowed only as a folder project (isolated copies); selecting a
path inside the Host data directory, the filesystem root or the home directory
is rejected. Folder projects that contain nested Git repositories show a
warning; the selected folder remains the project boundary.

## Project identity, ACLs and removal

- A project id is stable and never reused. Re-registration of the same
  Host/node/project/fingerprint reconciles metadata; a different source
  fingerprint or host is rejected (`PROJECT_SOURCE_CONFLICT` /
  `PROJECT_ALREADY_BOUND`).
- A node's project binding is immutable once set. Task creation, node
  heartbeat, command pull, command claim and worker claim all reject a
  node/task project mismatch. A registered project additionally accepts only
  its bound worker node.
- In dev mode all active projects are visible. In trusted mode
  `GET /v1/projects` is the intersection of registered projects with the
  caller's trusted project claims, active device bindings (when claims are
  absent) or approver project authority. A new project is therefore visible to
  users whose IdP claims or device bindings include its id; the local Host does
  not grant user ACLs.
- Removal is a tombstone (`removed_at`). The Host must be the bound worker,
  active tasks block removal (`PROJECT_HAS_ACTIVE_TASKS`), and a retired id
  cannot be reused. Historical tasks remain readable and the project never
  falls back to the legacy project view.
- Legacy nodes that have no registry row still appear in the project list as
  `registered: false`, so single-project `node.runner --source` deployments
  remain visible and usable.
- The read-only P1 node directory (`GET /v1/projects/{projectId}/nodes`) also
  carries optional bounded `project` registration metadata (`registered`,
  `removed`, kind, host labels, worker node id) and `host` metadata on the
  registered worker node. This lets a legacy supervisor detect a Host-managed
  project even when its worker is offline. No source path, fingerprint or
  profile data is included.

## Compatibility and limits

- `node.runner --source ... --project-id ...` remains supported for a single
  project container or an existing automation. It does not gain multi-project
  routing. `scripts/run_demo.py` now starts one Host and registers the demo
  project through the Host Admin API; its worker and generated profile live
  under the demo state directory.
- The container deployment remains a single project per node-runner container
  in this release. The generic Host is a local control-plane process; remote
  workers can still advertise legacy node bindings.
- There is no rename/edit UI in this release. Editing the profile file at its
  registered path is picked up (with its summary reconciled) on the next Host
  start; moving the project or pointing it at a different profile file
  requires removing it and adding the directory under a new id (a moved
  directory is reported as degraded, never silently rebound).
- A per-node token deployment must pre-provision the worker node id in the
  Host node-token map, or use a shared node token. The add dialog exposes an
  optional worker node id field with an explicit profile. Starter drafts
  use an automatically allocated node id. Use an explicit profile when a
  pre-provisioned id is required.
- Node Console on macOS still supervises a single legacy runner. Use the
  generic Web console plus Host CLI (or `run_demo`) for multiple projects
  until the native Host UI is migrated. It detects a Host-managed or removed
  project from the P1 metadata (or a configured node's Host binding on an
  older coordinator) and refuses to start a direct runner, showing a banner
  instead. For the legacy single-project flow, start the stack with
  `scripts/run_demo.py --no-runner`; after a Host-managed demo run, use
  `--reset --no-runner` or a fresh state directory so `P9` is unregistered
  again.
- The iOS and Android clients discover projects from `GET /v1/projects` and
  offer project selection in Settings and Create Task while keeping manual
  project-id entry as a fallback. They can create tasks with explicit
  `deliveryType`, `workspaceMode`, `developmentSession` and maker-checker
  `approvalPolicy`, display task execution metadata, and open the current
  task's Evidence & SOP tab in the Web console for Q9/Q10/Q13 evidence,
  outputs and landing views. Local directory onboarding, Host profiles,
  scenario-pack wizard templates and full evidence/output screens remain
  Web/Host-only.
