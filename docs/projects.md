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
3. The operator chooses one valid profile explicitly. Nothing is loaded or
   started before **Add and start**.
4. The Host writes the registry and token, calls the coordinator node-protocol
   registration, starts the worker, and the coordinator starts listing the
   project. The console selects it and shows its worker in the wizard.

The profile is never auto-selected. Detection only lists candidates such as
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
```

The CLI accepts `--project-id` and `--node-id` for stable migrations and
pre-provisioned per-node token maps. Without `--project-id`, the coordinator
allocates a random `prj-<uuid>` id.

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
  optional worker node id field for that case.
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
