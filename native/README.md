# Sinan native clients

| Application | Use it to |
| --- | --- |
| [macOS Node Console](macos/NodeConsole/README.md) | Legacy single-project runner supervisor: checks registration, opens the web client, and refuses to start a direct runner when it detects a Host-managed project. |
| [iOS client](ios/README.md) | Discover and select accessible projects, create and review tasks, submit approvals, revise goals, steer, take over and track runs in SwiftUI. Includes a macOS target for testing the shared UI. |
| [Android client](android/README.md) | Discover and select accessible projects, create and review tasks, submit approvals, revise goals, steer, take over and track runs in Jetpack Compose. |

For onboarding a local directory, creating or removing projects, and managing
Host workers, use the Host CLI or the Web console's project switcher /
directory chooser; see [Projects and the local Host](../docs/projects.md).
Host onboarding stays local to the machine running the Host; native clients
never submit filesystem paths to the coordinator.

## Coverage of the multi-project and execution changes

| Capability | Coordinator / Host / Web | macOS Node Console | iOS / Android |
| --- | --- | --- | --- |
| Host-managed multi-project registry, local directory chooser, explicit profile | Yes | Refuses Host-managed projects (legacy runner only) | Not applicable: Host onboarding is local-only by design |
| `GET /v1/projects` discovery and project selection | Yes | No project picker; uses P1 project metadata only to refuse Host-managed projects | Project picker in Settings and Create Task, with manual project-id fallback |
| `GET /v1/projects/{projectId}` detail | Yes | No | Not required for the picker (list carries bounded metadata) |
| Online tool selection and write permissions | Project worker and capability checks | Opens Web | Choose an online tool for the project, including registered third-party tools. Read-only tasks require empty write grants |
| Accepted output status | Worker receipt and local verification instructions | Opens Web | Worker status or unconfirmed. Open Web to verify the local files |
| Version-checked continuation | Select the previous confirmed version in the Web wizard | Opens Web | Use Web for a checked version. A session ID alone does not pin a Git version |
| Task create `deliveryType`, `workspaceMode`, `developmentSession` | Yes | Not exposed (legacy runner flags only) | Yes, with local validation mirroring the coordinator |
| Task create `approvalPolicy` (maker-checker / quorum) | Yes | Not exposed | Yes (maker-checker toggle + required approvals 1–5) |
| Task detail delivery / workspace / session metadata | Yes | Opens Web for detail | Yes (task header rows) |
| Full Q9/Q10/Q13 evidence, SOP, outputs and landing views | Yes | Opens Web | Web task deep-link (`?project=…&task=…&tab=evidence`) |
| Scenario-pack wizard and Web delivery-profile templates | Yes | Opens Web | Web only; native can still send raw Goal JSON plus `deliveryType` |
| Existing task/approval/preview, P3 goal revision, P4 controls/steer, P6 takeover, Q6 audit | Yes | Supervises the legacy runner; opens Web | Yes |

Native project pickers only show projects the coordinator allows for the
current identity (trusted project claims, device binding or approver
authority). Directory onboarding and project-removal confirmation remain on
the local Host bridge / Host CLI.

## Connect to a local project

From the repository root, start the coordinator and web client with Python 3.10+
and `uv`.

```bash
uv sync
uv run python scripts/run_demo.py --no-runner
```

The coordinator listens on `http://127.0.0.1:8080` and the web client on
`http://127.0.0.1:8081`. Development identity is for local use only.

1. To run tasks, either follow the [demo guide](../examples/demo/README.md) to
   start the Host-managed stack (`scripts/run_demo.py --harness codex|claude`),
   use the Host CLI (`uv run python -m node.host run ...`), or use the legacy
   single-project Node Console flow below. Running tasks with a real harness
   can consume model quota.
2. Point the mobile client at the web client. In the Android emulator use
   `http://10.0.2.2:8081` or configure `adb reverse tcp:8081 tcp:8081`.
3. Open **Settings** (or the Create Task form) and refresh the project list.
   Choose a project, then select its node, choose the harness explicitly and
   create the task. The local defaults remain project `P9` and actor
   `actor:U7`; the manual project-id field is still available when the project
   list cannot be loaded.
4. With a Host-managed project, keep the Host worker running and use the Web
   console for local project onboarding, profiles, evidence, outputs and
   lane/landing views. Node Console detects the Host binding and refuses to
   start a second runner for it.

### Legacy single-project Node Console flow

Node Console still supervises one direct `node.runner` for an **unregistered**
project, for example `P9` started by `scripts/run_demo.py --no-runner`. It does
not pass Host profile, workspace, delivery or output flags. If the coordinator
already holds a Host registration for the configured project (for example
`P9` after a default Host-managed `run_demo.py` run), Node Console shows a
Host-managed banner and refuses to start the runner; `run_demo.py --reset
--no-runner` or a fresh `--state-dir` returns to the legacy demo project.

For [trusted deployments](../deploy/README.md), set the mobile base URL to
the HTTPS edge and sign in through the embedded browser. Node credentials
belong to the runner and are separate from the user's web session. The Web
deep link opens the system browser (or WebView) and does not share the app's
in-memory trusted session; the edge may prompt for a separate sign-in.

## Client compatibility

The native clients send `X-Client-Kind` (`ios`, `macos` or `android`) and
`X-Client-Version` for compatibility checks. The coordinator can enforce
minimum versions with `AC_MIN_CLIENT_VERSIONS`. An outdated client receives
HTTP 426 `CLIENT_VERSION_UNSUPPORTED` when this check is enabled. Node runner
protocol requests are exempt. These headers convey no identity or permissions.
