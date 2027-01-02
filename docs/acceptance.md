# Acceptance and delivery

## Choose the checks

Start with a task whose outcome a second person can verify. Describe the intended behavior, allowed files, forbidden actions and budget. For an export that spans multiple pages, define which records qualify and how to handle duplicates. A clickable button or a successful HTTP response alone cannot demonstrate the contents of the download.

The Web create wizard selects acceptance checks whose assertion paths match the plan's allowed paths by default; selecting an incompatible check shows a warning and blocks Start until it is removed or replaced. AC IDs remain references to the operator-installed packs.

The default workflow uses the node's [assertion packs](assertion-packs.md). The operator installs them with `--assertion-pack`. If a pack uses child assertions, supply the reviewed parent mapping with `--assertion-mapping`. Use explicit identifiers. A name prefix does not establish ownership. Packs may include operator-registered local test suites (`tests_pass`, `tests_fixed`, `tests_preserve`): the node runs the suite against the baseline and candidate copies and records per-case evidence. Test commands and test files are node configuration, never task input; see [local test runners](test-runners.md). Reference materials resolved in simple mode are persisted as Goal `sourceRefs` and can be checked with `material_citations`; see [materials and citations](materials.md).

For code iteration on a Git project root, the default node planner can run tasks in development-session worktrees on branch `sinan/<session>` while keeping the project's main worktree untouched; analysis and non-Git projects stay on isolated copies. See [workspace providers and development sessions](workspace-sessions.md).

Evidence bundles submitted over `E2` are available as bounded `Q10` summaries and as immutable content-addressed artifacts through `Q13` (`GET /v1/tasks/{taskId}/evidence-artifacts/{contentRef}`); see [evidence artifacts](evidence-artifacts.md).

## Optional independent verification

This feature is off by default. Before enabling it for one project, configure the coordinator's `AC_ACCEPTANCE_PROJECTS_FILE` and `AC_VERIFIER_TOKENS_FILE` and the node's `--acceptance-config`. Keep the project scope and permitted read locations narrow. Store credentials outside the project and give the verifier a separate identity, working directory and permissions. The verifier runs one job at a time. The [isolated exercises](../quality/acceptance/pilot/README.md) use synthetic identities and disposable data.

1. Preview the goal and resolve questions about missing criteria or access. A plan without a way to obtain required evidence cannot start a verified task.
2. Confirm the criteria, evidence requirements, permissions and budget. A different way of observing the same result may be proposed within these limits. Changes to the requirements or authorization need fresh confirmation.
3. Review the baseline, the proposed change and the evidence for that exact candidate. A missing observation, a stale candidate or an unknown outcome must be investigated. Do not reuse evidence from a different candidate.
4. Approve, return or stop the task under the configured policy. A correction lets work continue. Final acceptance still needs the authorized reviewer or the required set of distinct reviewers.

The [contract examples](../contracts/acceptance/v1/README.md) use synthetic data. The [API specification](../contracts/api/v1/openapi.yaml) defines the endpoints. Keep automatic correction and sign-off disabled for an initial pilot. Validate real identities, permission boundaries, backups and restoration in the intended environment before considering wider use.

### Selecting checks in the personal wizard

The selected online worker supplies the catalog. Check descriptions are shown
in the plan. A protected file may be checked for changes even outside the write
scope. Task creation cannot change a worker's advertised tool, refresh its
heartbeat or use a missing check from a different catalog. An unobserved
worker ID can be reserved by a task but does not appear in the node directory
until a heartbeat or the first successful legacy claim.

The coordinator returns a conflict for a changed tool (`NODE_HARNESS_MISMATCH`),
a write grant on a read-only worker (`NODE_READ_ONLY`), a missing check
(`NODE_CHECKS_CHANGED`) or a document with incomplete coverage
(`ANALYSIS_CHECKS_INCOMPLETE`). Reload the project and review the new plan
before creating a task. Legacy workers without a catalog have no descriptive
preflight. The verifier still runs the actual registered checks.

### Check the export preview

When the coordinator infers criteria, it compares the requested filter and page range with the registered test data. In the [paid-order example](../contracts/acceptance/v1/samples/paid-export.json), “Export all paid orders exactly once, excluding unpaid orders” checks that O1, O3 and O4 each appear once across two pages. If you simply ask to “Export orders” and one fixture matches, the criterion shows its default filter and page range. Confirm these before starting.

| Request | Preview with the paid-order fixture |
| --- | --- |
| Export unpaid orders or export only the current page | `PLAN_ONLY` until a fixture covers the requested records and pages. |
| Export the current page or all filtered results | `NEEDS_INPUT`. Specify one range and preview again. |
| Forbid bulk export, print labels as well, or include a date in the filename | `PLAN_ONLY`. Counting IDs cannot verify these conditions. |

Check `unresolved` for the source paragraph and the missing evidence or question. Any gap blocks creation, even if a method covers part of the request. For wording outside the local rules, supply explicit criteria with independently verifiable checks. Confirm that they cover every obligation in the original text.

## Export the accepted change

When a node runner accepts a task, it also mirrors the changed files into its output directory (`--output-dir`, default `.artifacts/output`, demo default `<repo>/.artifacts/output`) under `<task-id>/`, with `latest`/`latest.json` pointing at the last accepted task. This is a convenience view of changed files, not a merge or release; see [accepted task outputs](outputs.md).

Profiles with `outputPolicy.applyToSource: true` additionally apply the accepted
files to the project working tree. The current Host sets this for the analysis,
code and general-workspace profiles it generates. Apply is fail-closed when a
target changed after the task started; it still does not commit, push or merge.

Open a completed task and use its delivery guidance on the node host. Check the task, selected run and approved workspace against the [export instructions](../node/README.md#accepted-result-export-v0-stage-14b). Choose a new output directory. Review the manifest, changed files and their checksums before transferring an export. A snapshot can contain customer source code and data. Keep it out of the product distribution.

A task in `DONE` has passed its acceptance process. Merging, publishing or deploying the accepted change requires a separate decision.

## Blocked takeover

If a transfer fails and the task stays `BLOCKED`, inspect the recorded failure and contact the operator. The Web console does not provide a takeover retry or cancellation operation in that state. Confirm the last known effects and the original workspace before starting a replacement task. See [run takeover](../clients/web/README.md#run-takeover-p6-same-or-cross-node).
