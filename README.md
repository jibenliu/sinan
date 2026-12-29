# Sinan

Sinan coordinates coding tasks that need human approval. A node runs Codex or
Claude in an isolated copy of your project, checks the result against your
acceptance rules and sends evidence to the coordinator for review.

## Run the local demo

Use Python 3.10+, [uv](https://docs.astral.sh/uv/) and an authenticated Codex
or Claude Code CLI on your PATH. The demo uses a development identity and
calls a real model, so it needs network access and model quota.

From the repository root, choose the harness that matches your CLI.

```bash
uv sync
uv run python scripts/run_demo.py --harness codex
# For Claude Code, use --harness claude instead.
```

1. Open [the web client](http://127.0.0.1:8081), choose the same harness
   and create a task with the sample goal. A single generic **Host** process
   manages projects; the topbar project switcher lists them and lets you add
   another directory from the same machine (for example
   `examples/notes-project`).
2. Review the proposed change. Choose **CORRECT** to run the acceptance checks,
   then review the evidence and choose **ACCEPT** on the **FINAL** approval.
3. Press `Ctrl-C` in the terminal to stop the demo.

The [demo guide](examples/demo/README.md) covers prerequisites, saved state
and `--no-runner` for exploring the interface without running a task. See
[Projects and the local Host](docs/projects.md) for the Host/worker model,
directory selection security, explicit project profiles and migration from
single-project runners.

## Deploy a pilot

Follow the [deployment runbook](deploy/README.md) for TLS, OIDC, node
credentials and preflight checks. The pilot supports a single host and one
project per node-runner container. Keep the demo's development identity local.
The generic Host can register multiple local projects on one workstation; the
public edge keeps Host-local onboarding off by default.

For the containerized node, set `AC_NODE_HARNESS` and point these settings at
your project in `deploy/.env`.

| Setting | Value |
| --- | --- |
| `AC_NODE_SOURCE_HOST_PATH` | Project source directory on the host |
| `AC_NODE_ASSERTIONS_HOST_PATH` | Directory containing assertion packs on the host |
| `AC_NODE_ASSERTION_PACKS` | Space-separated paths to the packs inside the node container |

## Work with Sinan

- [Web client](clients/web/README.md) — create tasks, track runs and review approvals.
- [Projects and the local Host](docs/projects.md) — add and switch project directories without restarting a process per project.
- [Native clients](native/README.md) — manage a node on macOS or review tasks on iOS and Android.
- [Documentation](docs/README.md) — pilot operations, acceptance, adapters and tests.

## Run tests

Run the Python suite from the repository root.

```bash
uv run python -m unittest discover -v
```

See [development and testing](docs/README.md#integrate-and-test) for
component tests, browser checks and the T42 acceptance example.
