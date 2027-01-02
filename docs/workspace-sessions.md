# Workspace providers and development sessions

This page describes the execution model behind `--workspace-mode` and
`deliveryType` / `workspaceMode` / `developmentSession`.

## Product model

```text
Project (source repository + policy)
  └─ DevelopmentSession (one branch, one review worktree, accepted baseline)
       ├─ Task A: W0 = session head → W1 accepted → session advances
       ├─ Task B: W0 = updated session head → W1 accepted → session advances
       └─ Landing (keep branch / PR / merge — a separate future step)
```

- A **DevelopmentSession** is scoped to one feature/iteration on a Git project.
  It owns branch `sinan/<session_id>` and a sibling review worktree.
- A **Task** is still one acceptance unit. In worktree mode each task gets its
  own detached worktree at the session's current head; its baseline W0 is that
  head, so evidence and candidate archives do not get mixed across tasks.
- Accepting a task commits its candidate (on the task worktree), then
  fast-forwards the session branch and review worktree. Rejected or cancelled
  tasks never advance the session.
- **Analysis delivery** uses an isolated copy and never creates a branch or
  session.
- **Output mirroring** (`docs/outputs.md`) remains a per-task view of changed
  files; it is independent from the session branch.

## ExecutionPlanner

The web wizard sends `deliveryType` (`code` or `analysis`) when using simple
mode. A task may also carry optional `workspaceMode` (`auto`, `isolated_copy`,
`git_worktree`) and `developmentSession`. The node planner combines task intent
with node policy and repository facts; it does not let free-form task text
choose arbitrary paths.

Node flags:

| flag | default | meaning |
| --- | --- | --- |
| `--workspace-mode auto\|isolated_copy\|git_worktree` | `auto` (CLI) | Node policy/default. `isolated_copy` refuses worktree requests; `git_worktree` requires a Git project root and applies to code delivery; `auto` chooses per task. |
| `--worktree-root PATH` | `<source.parent>/<source.name>.worktrees` | Root for sibling session review worktrees. Must not overlap the project or workspace root. |
| `--base-ref REF` | `HEAD` | Base ref/commit for newly created sessions. Existing sessions always join their current head. |

## ProjectProfile

Rather than passing every project setting as a separate node flag, a node can
load one versioned local JSON profile with `--project-profile PATH`:

```json
{
  "schemaVersion": "1",
  "projectId": "P9",
  "source": "repo",
  "baseRef": "main",
  "workspace": {
    "defaultMode": "auto",
    "allowedModes": ["isolated_copy", "git_worktree"],
    "worktreeRoot": "../worktrees"
  },
  "outputDir": "../out",
  "outputPolicy": {"sessionIndex": true, "applyToSource": false},
  "assertionPacks": ["packs/ac.json"],
  "assertionMapping": "packs/mapping.json",
  "testRunnerConfig": "tests/runners.json",
  "deliveryProfiles": {"analysis-doc": {"version": "1"}}
}
```

- Relative paths resolve against the profile file directory; the profile is
  read once at node start.
- Precedence is **CLI flag > project profile > built-in default**. The
  profile supplies `source`, `projectId` (default `P9`), `baseRef` (default
  `HEAD`), `workspace.defaultMode` (default `auto`), `workspace.allowedModes`,
  `workspace.worktreeRoot`, `workspace.exclude`, `workspace.symlinkPolicy`,
  `outputDir` (default `.artifacts/output`),
  `outputPolicy.sessionIndex` (default `true`; set `false` to skip the
  per-session output index), `outputPolicy.applyToSource` (default `false`;
  apply accepted isolated-copy changes to the project source),
  `assertionPacks` (at least one pack unless supplied on CLI),
  `assertionMapping` and `testRunnerConfig`.
- `workspace.allowedModes` is a non-empty subset of
  `isolated_copy`/`git_worktree`. When `defaultMode` is set it must be allowed;
  `allowedModes: ["isolated_copy"]` makes the project copy-only, while
  `["git_worktree"]` forbids analysis delivery and explicit copies.
- `workspace.defaultMode: isolated_copy` forces the node to copies and makes it
  reject worktree/session requests; `git_worktree` forces worktrees for code
  delivery and requires a Git project root.
- `workspace.exclude` is an optional list of plain directory/file **names**
  (no paths, at most 64 names). A name is skipped at any depth, both during
  copyability preflight and when an isolated copy is prepared; `.git` is
  always excluded. Source content at those names is not copied, so the agent
  cannot read it from the isolated copy. The same names are omitted from the
  workspace manifest and candidate snapshots, so files created later under an
  excluded name do not change `workspaceRev`, satisfy `AGENTWORK`, enter
  acceptance diffs, appear in the output mirror or get applied back to the
  project. Forking a workspace also drops excluded content. Git worktree
  sessions apply the same names to baseline copies, manifests/snapshots and
  accepted session commits, so generated dependency/build files created by a
  task are not committed to the session branch. A takeover bundle records the
  source workspace's exclude list in its metadata and omits excluded paths from
  the archive and manifests; the importer validates that list, applies it to
  the imported workspace, and fails closed if a bundle still contains an
  excluded path (including older bundles created before the metadata field).
  Analysis and general-workspace
  drafts use a default list for common dependency/build/cache directories
  (`node_modules`, `target`, `dist`, `build`, `cache`, virtual environments,
  Python caches and similar).
- `workspace.symlinkPolicy` is `reject` (default) or `skip`. `reject` refuses a
  source containing any symlink. `skip` omits symlinks instead of following
  them; generated analysis and general-workspace drafts use `skip` so historical repositories with
  local links can be onboarded. Skipped links are not copied and are not in the
  workspace manifest. Code profiles keep the default `reject`.
- `outputPolicy.applyToSource: true` requires
  `workspace.allowedModes: ["isolated_copy"]`. After final acceptance the node
  first writes the normal Host output mirror and then applies accepted added,
  modified and deleted files to the project directory. A failed apply leaves
  the mirror in place and is reported separately as `outputApply` with bounded
  conflict paths; an explicit `RETRY_OUTPUT_APPLY` command can retry it after
  the local conflict is resolved. The CLI can override the profile with
  `--apply-to-source` or `--no-apply-to-source`, and the Host project
  **Output** settings can change both the apply choice and the output
  directory. A target that changed after
  the task started, a symlink, an excluded name or a different existing file is
  not overwritten; the state reports `APPLY_CONFLICT` or `APPLY_FAILED`.
  The current Host enables this for profiles it generates, including the
  general AI workspace. It writes project working-tree files only and does not
  commit, push or merge.
- Unknown fields, duplicate JSON keys, wrong `schemaVersion` and invalid paths
  are rejected at startup. Paths and profile contents are never sent to the
  coordinator; the node advertises only a bounded, path-free summary
  (`projectId`, modes, profile ids, boolean `has*` flags,
  `outputSessionIndex`/`applyToSource`, pack count).

## ExecutionPlan preflight

On heartbeat the node advertises a `workspace` capability alongside its write
capability and assertion catalog:

```json
{
  "type": "workspace",
  "mode": "auto",
  "allowedModes": ["isolated_copy", "git_worktree"],
  "providers": ["isolated_copy", "git_worktree"],
  "gitAvailable": true,
  "gitRoot": true,
  "gitDirty": false,
  "supportsDevelopmentSessions": true,
  "supportsDirect": false,
  "projectProfile": {"schemaVersion": "1", "hasSource": true, "allowedModes": ["isolated_copy", "git_worktree"]}
}
```

`GET /v1/projects/{projectId}/nodes` exposes the sanitized `workspace` object
on each node view. When a node advertises it, `POST /v1/tasks` preflights the
requested workspace before creating the task:

- `workspaceMode: git_worktree` requires `gitRoot`, `git_worktree` in
  `allowedModes`, and non-analysis delivery;
- `workspaceMode: isolated_copy` requires `isolated_copy` in `allowedModes`;
- `analysis` under `auto` requires `isolated_copy` in `allowedModes`;
- `developmentSession` requires `supportsDevelopmentSessions` and code
  delivery, and cannot be combined with `isolated_copy`.

Violations return `409 WORKSPACE_MODE_UNAVAILABLE` or
`409 WORKSPACE_SESSION_UNAVAILABLE` instead of creating a task that fails at
`START_RUN`. The task's requested `workspaceMode` remains a request: the node
planner is still authoritative for the final provider, session id and base
commit. Nodes without the workspace capability (older runners) skip preflight.

Planning rules:

| task / facts | result |
| --- | --- |
| `deliveryType: analysis` (or the analysis profile goal clause) | `isolated_copy`; a worktree request/session is rejected |
| Git repo root + code delivery + node `auto` | `git_worktree` |
| non-Git source or source is only a subdirectory of a Git repo | `isolated_copy` |
| task `workspaceMode: isolated_copy` | `isolated_copy` |
| task/node requests `git_worktree` without a Git project root | planning error before a task starts |
| `ACCEPTANCE_V1` task | `isolated_copy` (worktree candidate-archiving is not enabled yet) |
| `workspaceMode: direct` | rejected; direct project writing is not implemented |

`developmentSession` is a short identifier (`[A-Za-z0-9][A-Za-z0-9._-]{0,63}`).
Omitting it creates a new session ID; sending the same value on a later task
joins that session. The field is persisted with the task and returned by
`GET /v1/tasks/{id}`. When present, the task overview shows delivery type,
workspace mode and development session in its technical details.

Simple mode shows an optional **Development session** input for code delivery.
Enter an existing (or chosen) session ID to continue that session/branch across
tasks; leave it empty to let the node create a new session ID. Analysis
delivery hides the field and never creates a branch. A UI-created session ID is
returned with the task and can be copied from its technical details into the
next task; node-generated IDs for an empty field are node-local only. Do not
send `developmentSession` to a node whose policy is `isolated_copy` or whose
source is not a Git project root; the planner rejects it rather than silently
ignoring the request.

## Inspect a session and landing hints

```bash
uv run python -m node.workspace.session_status \
  --store .agentconsistency/node.sqlite3

uv run python -m node.workspace.session_status \
  --store .agentconsistency/node.sqlite3 --session iter-1 --json
```

The command opens the node store read-only, reports each session's branch,
base/head commits, review worktree path, clean/in-sync state, task commits and
landing hints, and runs read-only `git status`/`rev-parse` inspection. It never
commits, merges, pushes, prunes or deletes. Landing remains a manual step:
open the review worktree, review the branch, then push/PR/merge according to
your normal workflow. `NEEDS_SYNC` sessions list their task records (including
any rescue branch) for manual reconciliation.

For a full read-only landing plan (commits ahead of base, changed files,
suggested PR title/body, push/merge/cleanup commands with confirmation flags,
`NEEDS_SYNC` recovery steps, and optional `--write-dir` plan files), see
[manual landing](landing.md) and `python -m node.workspace.landing`.

## Session worktree lifecycle

For a new session:

```text
<source.parent>/<source.name>.worktrees/<session_id>/review   # branch sinan/<session_id>
```

`git worktree add -b sinan/<session_id> review <base_commit>` creates the
review worktree. The project's main worktree is only read for Git operations;
it is never modified.

For each task in the session:

1. Require the review worktree to be clean, on the session branch, and at the
   recorded session head. Otherwise the task cannot start (`session busy` or
   `review worktree has uncommitted changes`).
2. Create `<workspace-root>/<workspace-id>/work` as a detached Git worktree at
   the session head. `baseline_source` is a copy of that tree without `.git` or
   any `workspace.exclude` names;
   `baseline.json`/`meta.json` follow the normal workspace format.
3. Run the managed turn, guard, verification, evidence and output mirror
   exactly as for an isolated copy. `.git` and `workspace.exclude` names inside
   the task worktree are excluded from workspace manifests, candidate snapshots
   and the output mirror.
4. On `DONE`, commit non-ignored, non-excluded changes in the task worktree
   (`sinan: accept <task-id>`), then `git merge --ff-only` that commit into the
   review worktree. The session head advances; `active_run_id` is cleared.
5. On `CANCELLED`, mark the task session `ABANDONED`, clear the active lock and
   leave the session head unchanged. The rejected task worktree stays under
   `<workspace-root>` for inspection; it is not part of the session.

If the review worktree is dirty or out of sync when a task is accepted, the
node does not force an update. It creates a rescue branch
`sinan-rescue/<session_id>/<task_id>` (a separate top-level namespace, because
Git cannot have both branch `sinan/<session_id>` and a nested
`sinan/<session_id>/...` ref), marks the session `NEEDS_SYNC`, and records the
commit on the task session. The accepted output mirror still runs. A session
in `NEEDS_SYNC` refuses new tasks until an operator reconciles it manually.
There is no automatic force/reset of a dirty review worktree.

Git commands invoked by this provider disable repository hooks
(`-c core.hooksPath=/dev/null`) and run with `GIT_TERMINAL_PROMPT=0`. The
provider does not push, open PRs, merge into the base branch, delete branches,
or remove worktrees automatically.

## Compatibility and limits

- **Git project root required.** `--source` must itself be the Git top-level
  directory. A subdirectory of a larger repository or a non-Git source falls
  back to `isolated_copy` under `auto` and errors under forced
  `git_worktree`. A project subdirectory inside a Git repo should set the
  repository root as `source` in its ProjectProfile; the planner emits a
  warning explaining why it fell back to a copy.
- **No direct provider yet.** Direct editing of the project working tree is
  rejected by the planner; this avoids weakening the guard/evidence boundary
  without a separate safety design.
- **One active task per session.** A second task for the same session cannot
  start until the first is DONE/CANCELLED. Different sessions can run in
  parallel (subject to node capacity). Cross-process locking is not implemented;
  the node store/runner is the single coordinator for a session.
- **Only non-ignored changes are committed.** Ignored/generated files remain in
  the task workspace and output mirror but do not advance the Git session;
  such tasks are recorded as `ACCEPTED_NO_COMMIT`.
- **Tracked symlinks are rejected.** Worktree sessions fail before task start
  if the repository tracks a symlink. Submodules, Git LFS and filter/smudge
  behavior are not initialized or verified; use `isolated_copy` for such
  projects until those cases are covered.
- **ACCEPTANCE_V1 remains isolated.** Its candidate archive/baseline model has
  not been validated against session worktrees.
- **Landing is a manual plan, not automation.** The session branch/review
  worktree are local review artifacts. `node.workspace.landing` prints
  review/push/PR/merge/cleanup steps and can write plan files, but it never
  pushes, opens PRs, merges, resets or deletes anything; see
  [manual landing](landing.md).
- **Project main worktree state.** Base refs resolve to commits. Uncommitted
  changes in the project's main working tree are not included in a session;
  the planner emits a "uncommitted changes" warning and the workspace
  capability reports `gitDirty`. New sessions do not change the project's
  checked-out branch.
- **Output default caveat.** When running `node.runner` from inside the project
  root, the default `.artifacts/output` overlaps `--source` and is rejected by
  the output safety check. Pass `--output-dir` outside the project (or run the
  node from a service directory).

## Tests

- `node/tests/test_workspace_sessions.py` covers planner rules, worktree
  creation, session advancement, task abandonment, dirty-review rejection,
  copy fallback, a two-task continuous iteration through `NodeRunner`, and the
  read-only session status/landing CLI.
- `node/tests/test_project_profile.py` covers profile loading, relative-path
  resolution, invalid-profile rejection, the path-free summary and CLI/profile
  precedence.
- `services/coordinator/tests/test_task_execution_metadata.py` covers the
  optional task fields, API roundtrip, node `workspace` projection and
  task-creation preflight (`WORKSPACE_MODE_UNAVAILABLE` /
  `WORKSPACE_SESSION_UNAVAILABLE`).
- `services/coordinator/tests/test_development_sessions.py` covers the
  coordinator session registry, server assignment, continuation guards and
  node reports; `node/tests/test_landing.py` covers read-only landing plans and
  `NEEDS_SYNC` recovery.
- `clients/web/tests/wizard_behavior.mjs` covers `deliveryType` in the simple
  create request body.
