# Coding agent capabilities

Choose a harness explicitly when creating a task. Check the actual CLI and the node's advertised capabilities before relying on a control. The coordinator remains responsible for task state and approvals.

| Operation | Codex | Claude Code |
|---|---|---|
| Execute a managed turn | App server | CLI subprocess |
| Interrupt a running turn | `turn/interrupt` | Process interrupt |
| Guide the current turn | `turn/steer` with the current turn ID | Unsupported |
| Write restrictions | Native sandbox where supported plus the node guard | Node guard, requires host isolation |
| Resume a stored session | Durable thread identifier | Unsupported |

Both runners use isolated workspace copies. Always verify the host permissions and the requested sandbox mode. Probe on the deployment host before granting write access. Container support varies with runtime and kernel configuration.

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

The [opt-in tests](../node/README.md#real-model-checks) exercise direct turns, both adapters, both node runners and Codex steering. The runner tests use a synthetic HTML file and simulated approval decisions. Browser checks and real project acceptance are separate activities.
