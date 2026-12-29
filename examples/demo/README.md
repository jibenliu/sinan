# Local end-to-end demo

> **Naming:** the product is **Sinan** (formerly AgentConsistency). The sample
> assertion text `Hello from AgentConsistency`, the `.agentconsistency/` state
> paths and env var names are kept as fixture/technical literals.

This Sinan demo creates a task from the browser, has the node runner execute it
with a real Codex or Claude process, and returns the correction and final
approvals to the browser.

## Prerequisites

- Python 3.10+ (the launcher only uses the standard library).
- [`uv`](https://docs.astral.sh/uv/) on `PATH`, with dependencies synced
  (`uv sync`). When `uv` is missing, the launcher falls back to the current
  Python interpreter.
- Codex CLI (`codex`) for `--harness codex`, or Claude Code CLI (`claude`) for
  `--harness claude`. The harness is always explicit; there is no implicit
  default. The CLI must be on `PATH` and authenticated for real model turns;
  the launcher inherits your environment.
- Network access and model quota for the real Codex/Claude turns.

The launcher runs the coordinator with explicit `AC_IDENTITY_MODE=dev` and
sets `AC_ENFORCE_DEVICE_SCOPE=0` / `AC_ENFORCE_PAIRING_IDENTITY=0` so the local
browser flow can use the `X-Actor` development identity stub. This is local
development identity only, not production authentication.

## One command

From the repository root:

```bash
uv run python scripts/run_demo.py --harness codex
# or
uv run python scripts/run_demo.py --harness claude
```

`--harness codex` or `--harness claude` is required whenever the node runner
is enabled (the default). Without it the launcher exits with an explicit
error before launching anything. Use `--no-runner` to start only the
coordinator and web client without choosing a harness.

`python3 scripts/run_demo.py --harness codex` works too (stdlib only). The
launcher starts:

| Process | Default endpoint | Details |
| --- | --- | --- |
| coordinator | `http://127.0.0.1:8080` | fixed port; `AC_IDENTITY_MODE=dev`; health at `GET /v1/health` |
| local Host | `http://127.0.0.1:8787` loopback Admin API | one generic `node.host` process; `--host-port` changes it; manages all demo projects |
| web client | `http://127.0.0.1:8081` | `--port` changes it; proxies `/api` to the coordinator and exposes the local Host bridge |
| demo worker | node `N3` in project `P9` | supervised by the Host with the generated profile, isolated workspaces and harness `codex`/`claude` |

State is kept under `.agentconsistency/demo/` by default: the coordinator
SQLite DB, Host registry/Admin token, generated project profile, Host logs and
per-project node stores/workspaces. Use `--state-dir PATH` to place it
elsewhere. The Host registers `examples/demo/repo` with
`examples/demo/project-profile.json`; model work happens in an isolated copy
under `<state>/host/projects/P9/workspaces/`. Accepted task changes
are mirrored to `.artifacts/output/<task-id>/` by default (override with
`--output-dir PATH`), and `.artifacts/output/latest/` points at the most
recently accepted task. The demo pack checks:
**AC01** — `web/index.html` in that workspace contains `Hello from
AgentConsistency` (the page-copy tasks); **AC02** — `index.html` exists (for
new-page tasks such as the wheel/landing page); **AC03** — `docs/analysis.md`
exists; **AC04** — all changed paths stay inside `docs/`; **AC05** —
`docs/analysis.md` cites every material ID persisted in the task Goal
`sourceRefs`, with no unknown material IDs; **AC06** — `docs/analysis.md`
uses Markdown headings covering the required section keywords (`结论/Conclusion`
through `参考/Reference`). Simple mode shows all checks and
automatically selects only those whose paths match the plan's allowed paths.
The default page-copy plan therefore selects AC01/AC02, while the **technical
analysis only** delivery type (writes limited to the chosen `docs/*.md` file)
selects AC03/AC04/AC05/AC06. AC01 remains the default acceptanceRef for the
page-copy templates.

The launcher starts the coordinator, then the Host, then the web client, and
registers the demo project through the Host Admin API. It waits for coordinator
health, Host health, web readiness and the `N3` worker heartbeat, prints the
browser URL and project status, then stays in the foreground. Child output is
echoed with `[coordinator]`, `[host]` and `[web]` prefixes and written to
`<state>/logs/{coordinator,host,web}.log`. Worker logs live under
`<state>/host/projects/<projectId>/runner.log`.

The demo source `examples/demo/repo` is a subdirectory of this repository, not
its own Git root, so the node's default `--workspace-mode auto` planner keeps
the demo on the isolated-copy workflow. Running `node.runner` against a real
Git project root can use development-session worktrees on branch
`sinan/<session>`; see [workspace providers and development sessions](../../docs/workspace-sessions.md).

Press `Ctrl-C` to stop: the launcher terminates the runner, web client and
coordinator (including their `uv`/Python/CLI child processes) and waits for the
coordinator port and web port to be released.

### Options

| Option | Default | Meaning |
| --- | --- | --- |
| `--harness codex\|claude` | required unless `--no-runner` | Host/worker harness; there is no implicit default. `claude` runs with `--claude-permission-mode acceptEdits`. |
| `--port N` | `8081` | Web client port; must differ from the coordinator's fixed port `8080`. |
| `--host-port N` | `8787` | Loopback port for the Host Admin API; must differ from the coordinator and web ports. |
| `--project-id ID` | `P9` | Project id registered for the demo worker and profile; shown in the project switcher. |
| `--reset` | off | Remove the launcher's own demo state before starting. |
| `--state-dir PATH` | `<repo>/.agentconsistency/demo` | Demo state, log and workspace location. |
| `--output-dir PATH` | `<repo>/.artifacts/output` | Accepted task changes are mirrored here under `<task-id>/` with `latest`/`latest.json`. Must not overlap the demo source, state or repository root. |
| `--no-runner` | off | Start coordinator and web client only; no Host, worker, or Codex/Claude CLI needed and tasks are not executed. |
| `--dry-run`, `--check` | off | Validate paths, config, prerequisites and ports, print the plan, and exit without starting processes, writing state or deleting anything. |
| `-h`, `--help` | | Usage. |

### What to do in the browser

1. Open the printed URL (default <http://127.0.0.1:8081>). The topbar project
   switcher lists `P9` (Demo page) and any other projects added to this Host.
   Use **Add project** to add another directory on the same machine—for
   example `examples/notes-project`, which has a `.sinan/project.json` and its
   own AC01 check. The chooser shows Git/folder facts and requires an explicit
   valid profile before starting a worker; the directory path stays on the
   local Host.
2. With a project selected, click **New task**. The default **simple mode**
   asks for the requirement, the delivery
   type (**code change** or **technical analysis only**) and optional reference
   materials (one public URL or repo-relative local path per line, up to 8).
   Materials are resolved to read-only snapshots with SHA-256 digests and
   excerpts before the agent draft; unresolved materials block the draft.
   Choose **Use Claude to draft contract** (or Codex) to generate the plan;
   review the allowed/denied paths, resolved materials and auto-selected
   acceptance checks, then click **Start**. Keep **自动通过中间确认并接受结果**
   checked to record the ordinary CORRECTION and FINAL decisions in the open
   tab. **高级模式** still exposes the full clause/contract wizard.
3. For the technical analysis flow, choose **只做技术方案分析（写 Markdown）**,
   keep `docs/analysis.md` (or another repo-relative `.md` path), and use local
   materials such as `docs/acceptance.md` or public URLs. The goal then allows
   only that exact Markdown file; material IDs/digests/sources are persisted as
   Goal `sourceRefs`, and AC03/AC04/AC05/AC06 are selected automatically. The
   runner executes the model turn in an isolated workspace, verifies the pack
   (including material citations and required Markdown section headings) and
   submits the evidence bundle; approve FINAL to reach `DONE`.
   The simple review shows the target project, worker node and
   Host/workspace label before starting.
4. In the advanced wizard use the project switcher (or profile-menu Project
   input) for the project and keep `Actor` = `actor:U7`, `Capability` = `K1`,
   `Mode` = `MANAGED_WRITE`. Select the worker automatically recommended from
   the selected project or choose it in step 3; the node card shows the Host
   and workspace label. Set **Harness** to match the Host (`codex` or
   `claude`). Click **Sample goal** if the Goal JSON is empty, then click
   **Create task**. Each task needs a unique `Client task id`; the client
   rotates it automatically after a successful creation.
5. The worker claims `START_RUN`, runs the model turn, holds the task for a
   `CORRECTION` approval, then verifies the workspace against the assertion
   pack. Enable **Auto refresh** (or use **Load tasks** / **Load task**) to
   follow the task; open the pending approval and choose **CORRECT**, then
   **ACCEPT** on the FINAL approval. The task phase becomes `DONE`, and the
   runner mirrors the changed files to `<output-dir>/<task-id>/`; for the
   analysis flow this is e.g. `.artifacts/output/<task-id>/docs/analysis.md`
   (or `.artifacts/output/latest/docs/analysis.md`). The original workspace
   remains under `<state>/workspaces/` for audit.
6. Press `Ctrl+C` in the launcher terminal to stop the stack.

For `--no-runner`, the browser still creates tasks and shows approvals, but
nothing executes them until a Host/worker is running. Legacy direct
`node.runner --source` processes can also serve the demo; the Host registers
the same project through `POST /v1/nodes/{nodeId}/projects`.

### Check the Compose configuration

The local launcher above works without Docker. To check the container mounts
for this same sample, run the following from the repository root.

```bash
AC_NODE_HARNESS=codex docker compose -f deploy/compose.yaml \
  --env-file deploy/.env.example --env-file examples/demo/compose.env config --quiet
```

This only renders the configuration. The second file selects the sample
checkout and `ac01.json`. Shell variables take precedence over both files.
For a site installation, configure the project's own paths in
[`deploy/.env`](../../deploy/README.md#3-quick-start-production).

### Reset

`--reset` deletes only the launcher's own demo state:

```bash
uv run python scripts/run_demo.py --reset --harness codex
```

- The default state directory `.agentconsistency/demo/` is owned by the
  launcher and is removed before starting.
- A custom `--state-dir` is removed only when it is empty or carries the
  `.demo-state.json` marker written by a previous launcher run for this
  repository. A non-empty directory without that marker is refused rather
  than deleted.
- The parent `.agentconsistency/` directory and manual-run state such as
  `.agentconsistency/node.sqlite3` or `.agentconsistency/workspaces/` are
  never touched.
- Accepted outputs under `.artifacts/output/` are **not** removed by
  `--reset`; remove that directory manually when a clean output slate is
  required.

### Check mode

```bash
uv run python scripts/run_demo.py --check --harness codex
uv run python scripts/run_demo.py --check --harness claude
uv run python scripts/run_demo.py --check --no-runner
```

Check mode validates the repository layout, demo source and assertion pack,
state directory, `uv`/harness CLI availability, and that the coordinator port
and web port are free. It prints the planned commands and exits `0` when the
required checks pass. It never starts a process, writes state, or deletes
anything, even with `--reset` (it only reports that the state would be
removed). While an existing demo is running, the port checks report those
ports as in use until that stack is stopped. `--check` without `--harness`
and without `--no-runner` fails with the explicit missing-harness error.

### Claude variant

```bash
uv run python scripts/run_demo.py --harness claude
```

Then set **Harness** to `claude` in the browser's Create task form. The
launcher passes `--claude-permission-mode acceptEdits` so Claude can write
inside the isolated workspace. The Claude Code CLI must be installed and
authenticated.

## Manual equivalent

For debugging, the same stack can be started by hand. The launcher does not
create the `.demo-state.json` marker for manual runs, and manual runs do not
terminate each other.

Terminal 1 - coordinator (fixed port `8080`):

```bash
AC_IDENTITY_MODE=dev AC_ENFORCE_DEVICE_SCOPE=0 AC_ENFORCE_PAIRING_IDENTITY=0 \
AC_COORDINATOR_DB="$PWD/.agentconsistency/demo/coordinator.sqlite3" \
  uv run python -m services.coordinator.api
```

Terminal 2 - one generic Host for all local projects:

```bash
uv run python -m node.host run \
  --coordinator http://127.0.0.1:8080 \
  --data-dir "$PWD/.agentconsistency/demo/host" \
  --host-id host-demo --host-label "Local demo" \
  --harness claude --port 8787
```

Terminal 3 - web client with the local Host bridge:

```bash
uv run python -m clients.web.server --port 8081 \
  --coordinator http://127.0.0.1:8080 \
  --host-bridge http://127.0.0.1:8787 \
  --host-bridge-token-file "$PWD/.agentconsistency/demo/host/host.token"
```

Then register the demo project through the Host (one-time):

```bash
uv run python -m node.host project add examples/demo/repo \
  --profile examples/demo/project-profile.json \
  --project-id P9 --display-name "Demo page" --node-id N3 \
  --data-dir .agentconsistency/demo/host
```

The static [`project-profile.json`](project-profile.json) points output at
`.artifacts/output`. For a custom output directory, use the generated
`<state>/project-profile.json` or pass a profile whose `outputDir` is absolute.

The single-project form remains supported for existing automation:

```bash
uv run python -m node.runner \
  --coordinator http://127.0.0.1:8080 \
  --node-id N3 --project-id P9 --capability-ref K1 \
  --source examples/demo/repo \
  --assertion-pack examples/demo/ac01.json \
  --harness codex \
  --store "$PWD/.agentconsistency/demo/node.sqlite3" \
  --workspace-root "$PWD/.agentconsistency/demo/workspaces"
```

Legacy nodes appear as unregistered projects in `GET /v1/projects`; they do
not gain multi-project routing. For Claude, use
`--harness claude --claude-permission-mode acceptEdits`.

## Troubleshooting

- `error: --harness is required...`: pass `--harness codex` or
  `--harness claude` (or `--no-runner` for a browser-only stack).
- `error: preflight checks failed` / missing harness CLI: install the chosen
  Codex/Claude CLI on `PATH` or rerun with `--no-runner`. `--check --harness
  codex` (or `--harness claude`) prints the full report.
- Port already in use: stop the existing demo/coordinator, or pass a
  different `--port`. The coordinator port is fixed at `8080`.
- Task stays queued or no approval appears: check that the Host is running
  (`<state>/logs/host.log`) and read
  `<state>/host/projects/<projectId>/runner.log`; confirm the browser's
  Harness choice matches the launcher's `--harness`, and that the selected
  project's worker node is online.
- Custom `--state-dir` refused: only missing, empty, or launcher-marked
  directories are managed. Remove the directory manually or choose a fresh
  path.
- A previous run left a lease: rerun with `--reset` to start from clean demo
  state. Reset never touches state outside the demo state directory.

## Tests

```bash
uv run python -m unittest scripts.test_run_demo -v
```

The launcher tests cover argument/config validation, demo asset validation,
state ownership and `--reset` safety, non-destructive `--check`, process
command construction and CLI smoke tests. They never start the stack or make
model calls. The browser-driven flow has been exercised locally with a real
Host-supervised worker: projects were added through the Host bridge and a
task reached `DONE` after CORRECTION and FINAL approvals in the client.
