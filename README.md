# Sinan

Sinan coordinates coding tasks from a request through review and local
delivery. Choose an online worker for the project, review the proposed scope
and checks, then decide whether to keep the result. Workers support Codex
and Claude Code, with optional [OpenCode and DeepSeek Harness adapters](docs/adapters.md).
See [how to verify the exported files](docs/outputs.md).

Any unconfigured directory, including an empty folder or a multi-language
repository, can start with a language-neutral general AI workspace. Profiles
created by the Host for that workspace, analysis drafts and code starters apply
accepted changes to the project directory and keep a copy under the Host output
directory. A local change made after the task started stops the apply instead
of overwriting it.

新用户可以先看[个人使用指南](docs/personal-guide.md)。已有 Python 或 JavaScript 项目时，按[接入代码项目](docs/personal-guide.md#接入代码项目)检查目录和测试。其他框架可以注册本机测试工具，见 [Go 和 Ruby 示例](examples/code-adapters/README.md)。也可以用[双语言示例](examples/code-project/README.md)试跑。

多模块仓库可以选一个模块改代码，另选最多三个模块一起测试。测试有更新时，在项目列表点「重查测试」，详见[重查与联合验收](docs/personal-guide.md#重查测试与联合验收)。写明预期行为后，按[需求核对结果](docs/personal-guide.md#按需求核对结果)查看测试线索、未覆盖的场景和示例实测结果。

See the [个人工作台改进计划](docs/personal-workbench.md) for the phased
single-user workflow, tool support and verification record.

For a single local developer, the Web console avoids treating the approval
process as a second job: simple-mode Start can fold the duplicate pre-run
confirmation, final acceptance stays with you, and an active run exposes
guidance and interrupt controls directly from the task overview. See
[single-developer workflow](docs/solo-developer-workflow.md).

For a thin, local multi-role planning loop around those Sinan tasks, the
separate [delivery MVP](docs/delivery-mvp.md) package keeps product and
architecture artifacts, a human plan gate that material scope, acceptance or
authority changes re-open, an optional AI shadow requirement triage driven by
a versioned capability registry, read-only task/evidence sync and
human-approved memory candidates outside the coordinator.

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

1. Open [the web client](http://127.0.0.1:8081). Ask to change the welcome
   text in `web/index.html` to `Hello from AgentConsistency`. Choose your
   online tool, review the scope and check descriptions, then start. A single generic **Host** process
   manages projects; the topbar project switcher lists them and lets you add
   another directory from the same machine (for example
   `examples/notes-project`).
2. Review the change and start the checks. You can opt in to automatically
   start checks on a personal task. Review the evidence before accepting the
   result. Check the output directory separately for exported files.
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
