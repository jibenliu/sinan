# Coding agent capabilities

Choose a harness explicitly when creating a task. Check the actual CLI and the node's advertised capabilities before relying on a control. The coordinator remains responsible for task state and approvals.

| Operation | Codex | Claude Code | DeepSeek Harness (`dsh`, opt-in) | OpenCode (`opencode`, opt-in) |
|---|---|---|---|---|
| Execute a managed turn | App server | CLI subprocess | Prompt analysis only | Standalone CLI with a local model |
| Interrupt a running turn | `turn/interrupt` | Process interrupt | Unsupported | Unsupported |
| Guide the current turn | `turn/steer` with the current turn ID | Unsupported | Unsupported | Unsupported |
| Write restrictions | Native sandbox where supported plus the node guard | Node guard, requires host isolation | Read-only, write goals rejected | Node guard and per-goal macOS launcher policy |
| Resume a stored session | Durable thread identifier | Unsupported | Unsupported | Unsupported |

Workers use isolated workspaces. Verify host permissions and the requested sandbox mode before granting write access. Container support varies with runtime and kernel configuration.

## Register an adapter on the Host

Only `codex` and `claude` are built in. The Host and standalone runner accept repeatable `--adapter-manifest PATH` flags, which override `AC_HARNESS_MANIFESTS` (paths separated by `os.pathsep`). Choose one registered ID with `--harness`. The Host validates the manifests before opening its data directory, resolves relative paths at startup and passes absolute paths to each worker. Project requests cannot supply executable paths or adapter settings. Only load trusted local manifests because workers import their Python entry points.

## OpenCode with a local model

Use this [opt-in adapter](../node/adapters/opencode/capability.json) on a macOS worker with `/usr/bin/sandbox-exec`, a trusted standalone OpenCode 2.7.0 executable outside the workspace root and a local OpenAI-compatible Chat Completions service. The service must support tool calls and streaming. Only use a trusted local service approved for the prompt and project files, with no forwarding to other providers. No login or real API key is passed to the CLI.

Check the registration and run the [offline tests](../node/tests/test_opencode_loopback.py) from the repository root. Set the executable path to your pinned installation. The tests start a temporary synthetic model on loopback.

```sh
manifest=node/adapters/opencode/capability.json
uv run --frozen python -m node.adapters.registry --check --manifest "$manifest"
export AC_OPENCODE_EXECUTABLE=/opt/opencode/bin/opencode
AC_TEST_OPENCODE_LOOPBACK=1 uv run --frozen python -m unittest \
  node.tests.test_opencode_adapter node.tests.test_opencode_loopback
```

For normal use, replace the example port and model name with those of the running local service. The adapter accepts only `http://127.0.0.1:<port>/v1` and a model name without a provider prefix. The Host and standalone runner both accept the harness, manifest and model flags.

```sh
export AC_OPENCODE_BASE_URL=http://127.0.0.1:1234/v1
uv run --frozen python -m node.host run --harness opencode \
  --adapter-manifest "$manifest" --model local-coder \
  --data-dir "$HOME/.sinan/opencode-host" --turn-timeout 300
```

The worker sends the bounded prompt on stdin. Each turn uses a disposable home and `run --standalone` with project configuration disabled. The [launcher](../node/adapters/opencode/sandbox.py) restricts executable access to OpenCode, filters project settings and instructions, and permits loopback TCP for the CLI's private server and local model. Other local TCP ports can be reached under this policy. Use a dedicated worker with trusted local services. Linux, Windows, other CLI versions and trees containing links or special files are unsupported.

The node supplies the same write rules used by its guard. Without grants the CLI receives only the read tool. Grants enable edits and file creation at allowed paths, subject to explicit denials. For a new file such as `docs/analysis.md`, the launcher also permits creating the missing parent directories on that exact path. Sibling files receive no extra grant. OpenCode 2.7.0 also advertises two worktree tools under edit permission. The launcher blocks Git and access to `.git`, and the adapter rejects any tool event outside `read`, `edit` and `write`.

A successful turn needs exit code zero, coherent session and step events, completed tools and final text with a `stop` reason. Read the answer at `<workspace-root>/<workspace-id>/<nativeRef>`. Only the local owner can read this evidence file by default. A denied tool can be followed by a success message and exit code zero. The adapter reports `REJECTED` in that case. A timeout, process failure, ambiguous stream or more than 8 MiB of JSONL produces `UNKNOWN`. Inspect any partial candidate changes before retrying. There is no native cancellation, steering or session resume.

Offline checks on macOS arm64 used a real CLI and worker against a synthetic model. They covered reading, editing and creating files in a candidate, preserving the source, rejecting unauthorized and external paths, and observing a stalled local request disconnect on timeout. The [browser starter test](../quality/ui/README.md#optional-local-opencode-test) validates the Host draft, enables it, runs the real CLI, approves the checks, confirms their results and verifies the exported document against the receipt. These tests exercise orchestration with scripted model replies. Model quality remains untested.

## DeepSeek Harness

Use `dsh` for questions that can be answered from the bounded Sinan prompt, such as reviewing the supplied requirements. Select `READ_ONLY` with no file write grants. The worker advertises only the read action and the node guard rejects write grants before launching the CLI. The adapter cannot explore project files, run checks or implement changes.

From the repository root, check the [manifest](../node/adapters/dsh/capability.json) and run the synthetic tests without provider access.

```sh
manifest=node/adapters/dsh/capability.json
uv run --frozen python -m node.adapters.registry --check --manifest "$manifest"
uv run --frozen python -m unittest node.tests.test_dsh_adapter
```

For live use, provision a pinned, trusted POSIX executable outside the workspace root and its Node runtime on a trusted `PATH`. Supply `DEEPSEEK_API_KEY` through the worker's secret environment. Authorize the bounded prompt for the provider first. The following example starts a Host for the projects in its data directory.

```sh
export AC_DSH_EXECUTABLE=/opt/deepseek/bin/dsh
uv run --frozen python -m node.host run --harness dsh \
  --adapter-manifest node/adapters/dsh/capability.json \
  --data-dir "$HOME/.sinan/dsh-host" --turn-timeout 300
```

Use the same harness and manifest flags with `node.runner` for a standalone project. Omit `--model`. The adapter starts a fresh `--profile headless` invocation per turn, passes the exact prompt on stdin, requests `--permission-mode read-only --approval-policy never --json` and applies the bundled [tool exclusions](../node/adapters/dsh/context-only.yml). It uses disposable home directories and excludes Host and node tokens. The CLI reads launch settings from the current directory, so the adapter refuses workspaces with a root `.env`.

The read-only preset alone permits out-of-workspace reads. The overlay disables filesystem and search tools, shells, delegation, project instructions and web tools. Use an isolated worker with approved inputs. This configuration provides no OS-level confinement. The synthetic suite covers subprocess errors, a local coordinator and a real worker. A separate [offline smoke check](../node/tests/dsh_loopback.py) ran the installed `@deepseek-ai/dsh` 0.4.0-rc.2 CLI against a synthetic Messages service on macOS arm64. Its one request had an empty tool list, omitted project instructions and produced a local answer. The test-only launcher uses `sandbox-exec` and a synthetic key. Live models and production isolation remain unverified.

To repeat this check, point to a trusted local installation and its Node runtime. The script does not run a package installer.

```sh
uv run --frozen python -m node.tests.dsh_loopback \
  --node /opt/homebrew/bin/node \
  --dsh-js /opt/deepseek/node_modules/@deepseek-ai/dsh/lib/bin.js
```

An `APPLIED` receipt requires exit code zero, a matching session and working directory, and one completed final event with nonempty text. Read the answer locally at `<workspace-root>/<workspace-id>/<nativeRef>`, where `nativeRef` is an owner-only `evidence/dsh-*.txt` file outside the working copy. The coordinator receives the reference. The answer remains untrusted and follows the project's normal checks and approval process. CLI failures and unexpected tool activity yield `REJECTED`. Timeouts, malformed or oversized event streams (over 8 MiB) and ambiguous outcomes yield `UNKNOWN`. Inspect the receipt before starting any follow-up.

## Claude steering

The tested stream protocol queued a second user message for a later turn. It did not bind that message to the active turn. The adapter reports `UNSUPPORTED` to prevent a later, unapproved action. Use an explicit revision when the intent changes.

## Client cancellation

The Codex and Claude clients were tested with real in-flight work. Codex uses the active thread and turn identifiers. Claude uses a process interrupt and reports the interrupted execution separately from the control receipt. Waiting for the final receipt avoids treating a request as proof of cancellation.

## Coordinator cancellation

The local end-to-end check covered a running task, a cancellation request, the command receipt, closure of the run and release of its lease. A control arriving after completion may be stale. A missing receipt requires reconciliation before another write is attempted.

## Deployed cancellation

The deployed cancellation exercise used a host node running Codex with an isolated gateway and simulated sign-in. Its scope excludes a containerized writing node, equivalent deployed Claude cancellation, stop requests, active corrections, expiry and retry behavior. Validate each required combination in the pilot environment.

## Adapter contracts

Use the [capability schema](../contracts/harness/v1/capability-manifest.schema.json) and the [node guide](../node/README.md#adapter-registry-v0-stage-12a) when registering trusted adapters. The manifest records each capability's source in `evidence`. C denotes code or documentation, T automated tests, R a real model or CLI check, E an integration exercise and U a remaining limitation. A capability probe does not authorize actions.

Run `uv run --frozen python -m node.adapters.capabilities --check` to check the bundled manifests. The [reference adapter](../node/adapters/reference/harness.py) is a deterministic test fixture. External entry points execute local code with the node's privileges. Review their source and dependencies before loading them.

The [opt-in tests](../node/README.md#real-model-checks) exercise direct turns, the two built-in adapters, their node runners and Codex steering. The runner tests use a synthetic HTML file and simulated approval decisions. Browser checks and real project acceptance are separate activities.
