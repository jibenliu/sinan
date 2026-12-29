# Manual landing for development sessions

Landing is the step that takes an accepted development session from its local
review branch to the project's base branch. It stays manual: a human reviews the
session, pushes the branch, opens a pull request, merges it according to the
repository's normal workflow, and cleans up afterwards.

`node.workspace.landing` is the **read-only landing planner** for that step:

```bash
uv run python -m node.workspace.landing --store .agentconsistency/node.sqlite3
```

It opens the node SQLite store in read-only mode, runs read-only Git inspection
commands, and prints a readiness decision plus manual steps, suggested PR text
and recovery guidance. It never pushes, opens a pull request, merges, resets,
checks out, commits, deletes branches, removes worktrees or writes to the node
store. Every command in the plan is text for a human operator and is never
executed by the planner.

See [workspace providers and development sessions](workspace-sessions.md) for
how sessions, branches, review worktrees and rescue branches are created.

## What a landing plan is and is not

| Artifact | Scope | What it gives you | Writes |
| --- | --- | --- | --- |
| `session_status` | one node store | brief session/review status and landing hints | nothing |
| `landing` (this page) | one or all sessions | readiness, commits, changed files, task records, rescue guidance, suggested PR text, manual push/merge/cleanup steps | nothing unless `--write-dir` is given |
| accepted output mirror ([outputs](outputs.md)) | per task (plus a per-session index) | copies of changed files for a DONE task | output directory only |
| [accepted-result export](../node/README.md#accepted-result-export-v0-stage-14b) | one DONE task | bounded tar.gz, unified diff, checksum manifest and apply instructions | explicit `--out` directory |
| [approval records and evidence](acceptance.md) | per task/run | audit trail and checks behind the acceptance decision | coordinator/node state |

A landing plan does not replace the review, approval records, evidence or the
per-task export. It also does not merge or release anything. Use the output
mirror or accepted-result export when you need file copies or an applyable
patch, and use the coordinator/node records when you need the acceptance
evidence.

## CLI

```bash
# all sessions in the store (Markdown plan on stdout)
uv run python -m node.workspace.landing --store .agentconsistency/node.sqlite3

# one session, JSON
uv run python -m node.workspace.landing \
  --store .agentconsistency/node.sqlite3 --session iter-1 --json

# write landing-plan.md and landing.json for one session
uv run python -m node.workspace.landing \
  --store .agentconsistency/node.sqlite3 --session iter-1 \
  --write-dir ../landing-plans

# replace existing plan files that have different content
uv run python -m node.workspace.landing \
  --store .agentconsistency/node.sqlite3 --write-dir ../landing-plans --overwrite
```

| flag | default | meaning |
| --- | --- | --- |
| `--store PATH` | `.agentconsistency/node.sqlite3` | node SQLite store, opened read-only |
| `--session ID` | all sessions | plan one development session id |
| `--json` | off | print the JSON report instead of Markdown |
| `--write-dir DIR` | off | explicitly write plan files for the selected sessions; nothing is written without this flag |
| `--overwrite` | off | allow replacing existing plan files with different content (requires `--write-dir`) |

Exit codes: `0` when the inspection (and any requested write) succeeds, even if
the readiness is `blocked`, `needs_sync` or `empty`; `1` for a missing or
unreadable store, an unknown `--session`, a refused write, or `--overwrite`
without `--write-dir`; `2` for argparse usage errors. Errors print
`error: ...` on stdout, matching `session_status`.

`session_status` keeps its existing output and appends one hint per session
pointing at the landing CLI.

## Output structure

The report is deterministic for a given store and Git state (no wall-clock
timestamp), so identical plans can be compared or re-written safely.

Top level:

```json
{
  "schemaVersion": "1",
  "kind": "sinan-landing-plan",
  "tool": "python -m node.workspace.landing",
  "readOnly": true,
  "autoExecuted": false,
  "execution": {"automatic": false, "note": "..."},
  "operationsNotPerformed": ["store writes", "push", "pull request creation", "merge", "reset", "checkout", "commit", "branch deletion", "worktree removal"],
  "limits": {"sessions": 100, "commitsPerSession": 20, "changedFilesPerSession": 50, "tasksPerSession": 50, "rescueBranchesPerSession": 20, "dirtyFilesPerSession": 20},
  "sessionsTotal": 1,
  "sessionsTruncated": false,
  "sessions": []
}
```

Each session entry contains:

| field | meaning |
| --- | --- |
| `sessionId`, `projectId`, `repoRoot`, `state`, `activeTaskId`, `activeRunId` | session identity and recorded state |
| `readiness`, `reasons[]`, `reason` | one of `ready`, `blocked`, `needs_sync`, `empty`, machine codes and a human summary |
| `requiresLanding`, `alreadyMerged` | whether accepted work still needs landing; whether the head is already contained in the base ref |
| `branch`, `baseRef`, `baseBranch`, `baseCommit`, `baseCurrentCommit`, `baseMoved`, `headCommit`, `branchTip` | branch and commit facts (see "Base and branch facts") |
| `commits[]` (`hash`, `shortHash`, `subject`), `commitsTotal`, `commitsTruncated` | commits ahead of the recorded base commit, newest first |
| `changedFiles[]` (`status`, `path`, optional `previousPath`), `changedFilesTotal`, `changedFilesTruncated` | files changed between base commit and head commit |
| `tasks[]` (`taskId`, `runId`, `state`, `commit`, `commitShort`, `baseCommit`, `taskWorktree`, `rescueBranch`, `inSessionHead`), `tasksTotal`, `tasksTruncated` | task records for the session |
| `rescueBranches[]` (`branch`, `taskId`, `taskState`, `commit`, `shortCommit`, `subject`, `inSessionBranch`), `rescueBranchesTotal`, `rescueBranchesTruncated` | rescue branches detected for the session |
| `reviewWorktree`, `review` (`path`, `safe`, `exists`, `clean`, `branch`, `head`, `branchMatches`, `headMatches`, `inSync`, `dirtyFiles`, `dirtyFilesTruncated`, `issue`) | review worktree inspection; `inSync` mirrors the provider rule: safe, existing, clean, on the session branch and at the recorded head |
| `warnings[]`, `gitErrors[]` | bounded operational warnings and read-only Git inspection errors |
| `pr` | suggested PR title/body/base/head; `suggested: true`, `autoCreated: false`; `null` when no PR is suggested |
| `mergeOptions[]` | merge commit / squash / rebase-and-merge guidance for ready sessions |
| `steps[]` | manual steps, each with `id`, `title`, `description`, `commands[]`, `requiresConfirmation`, `autoExecuted: false` |
| `cleanup` | `required`, `requiresConfirmation: true`, `autoExecuted: false`, `commands[]`, `notes[]` |
| `recovery` | `null` for ready/empty; otherwise `summary`, `rescueBranches`, `dirtyReview` (`clean`, `files`, `truncated`) and `doNotRun` notes |

Output is bounded: at most 100 sessions, 20 commits, 50 changed files, 50 task
records, 20 rescue branches and 20 uncommitted paths per session; commit
subjects are clipped to 120 characters, the PR title to 100 and the PR body to
4000; warnings and Git errors are capped at 20 and 10. Truncation flags and
total counts are always included.

### Base and branch facts

- `baseRef`/`baseCommit` are the values recorded when the session was created.
  If `baseRef` is `HEAD`, landing resolves it against the repository's current
  `HEAD`; create the session with a branch ref (for example `--base-ref main`)
  when you want the base pinned to a named branch.
- `baseCurrentCommit` resolves `baseRef` in the current repository (for
  `baseRef: HEAD`, the repository's current `HEAD`). `baseBranch` is derived for
  PR text: the current branch for `HEAD`, the branch name for a branch ref, or
  `null` when the base ref is a tag/other ref.
- `baseMoved` is true when the base ref now resolves to a different commit than
  the recorded base commit. The plan still reports commits relative to the
  recorded base and warns about the moved base; resolving conflicts and
  re-running checks remains manual.
- `alreadyMerged` is true when commits are ahead of the recorded base but the
  session head is already an ancestor of `baseCurrentCommit`.
- `branchTip` is the current tip of the session branch. If it differs from the
  recorded `headCommit` (for example after manual commits), landing is blocked
  until the recorded state is reconciled.

## Readiness semantics

`readiness` is evaluated in this order:

1. **`needs_sync`** — the recorded session state is `NEEDS_SYNC`, or a task
   session is `NEEDS_SYNC`. Reasons include `session_needs_sync`,
   `task_needs_sync`, `rescue_branch_present` and any additional blockers (for
   example `review_worktree_dirty`). Do not land yet; follow the rescue
   recovery steps.
2. **`blocked`** — at least one blocker exists. The plan lists recovery steps
   instead of push/PR/merge commands.
3. **`empty`** — no blockers and no commits ahead of the recorded base. This
   includes `ACCEPTED_NO_COMMIT` tasks and `ABANDONED` (cancelled) tasks. No
   landing is needed; the session stays usable for future tasks.
4. **`ready`** — no blockers and commits ahead of base exist. The plan includes
   review, push, PR, merge, verify and cleanup steps. If `alreadyMerged` is
   true, only verify and cleanup steps are generated (no PR or merge options).

`requiresLanding` is true when there are commits ahead of base, rescue branches
or recorded task commits outside the session branch, and the head is not
already merged.

Reason codes:

| code | meaning |
| --- | --- |
| `commits_ahead` | ready: commits ahead of base are available to land |
| `already_merged` | ready: the head is already contained in the base ref |
| `no_commits_ahead` | empty: nothing to land |
| `session_needs_sync` | recorded session state is `NEEDS_SYNC` |
| `task_needs_sync` | a recorded task session is `NEEDS_SYNC` |
| `rescue_branch_present` | a rescue branch preserves accepted commits |
| `active_task` | a task is still active (`active_task_id`/`active_run_id` or a `PREPARED` task) |
| `session_not_active` | recorded state is neither `ACTIVE` nor `NEEDS_SYNC` |
| `review_worktree_dirty` | review worktree has uncommitted changes |
| `review_worktree_branch_mismatch` | review worktree is not on the session branch (or is detached) |
| `review_out_of_sync` | review worktree HEAD differs from the recorded session head |
| `review_worktree_missing` | review worktree directory is missing |
| `review_worktree_unsafe` | review path is unsafe, not a Git worktree root, or does not belong to the session repository |
| `review_inspection_failed` | review worktree status/branch/head could not be read |
| `session_branch_moved` | session branch tip differs from the recorded head |
| `branch_missing` | session branch is missing from the repository |
| `base_commit_unavailable`, `head_commit_unavailable` | recorded commit is missing from the repository |
| `base_ref_unsafe`, `branch_name_unsafe`, `invalid_base_commit`, `invalid_head_commit` | a recorded ref/commit is malformed or unsafe and was not used in Git commands |
| `repo_path_unsafe`, `repo_unavailable`, `repo_not_git` | repository path is unsafe, missing, or not a Git top-level root |
| `git_inspection_failed` | a read-only Git inspection command failed |

Readiness is an inspection decision, not a mergeability guarantee: conflict
checks, required reviews, branch protection and CI remain part of the manual
workflow.

## Manual landing flow (ready sessions)

The planner generates up to six steps. Every step has `autoExecuted: false`;
side-effecting steps are marked `requiresConfirmation: true` while review and
verification commands are inspection only.

1. **Review the session branch** — `status --short`, `log --oneline --decorate`
   and `diff --stat` against the recorded base commit in the review worktree.
2. **Push the session branch** — `git -C <review> push -u <remote> <branch>`.
   `origin` is used when configured, otherwise the first configured remote; if
   no remote exists the command uses `origin` and a warning tells you to add or
   adjust a remote. No force-push is suggested.
3. **Open a pull request** — use the suggested title/body in the `pr` object or
   the Markdown plan. The title is derived from the accepted task ids (falling
   back to the first commit subject); the body lists tasks, commits, changed
   files and verification/base notes. It is marked suggested and no PR is
   created.
4. **Merge after review and checks** — choose per repository policy: merge
   commit (keeps each accepted task commit), squash (one base commit), or
   rebase and merge (linear history). Wait for required checks and approvals;
   resolve base movement manually. The planner never merges or pushes.
5. **Confirm the merge landed** — `git -C <repo> merge-base --is-ancestor
   <headCommit> <baseRef>`; exit status 0 means the head is contained.
6. **Clean up after the merge is confirmed** — remove the review worktree
   without force, delete the local branch with the safe `-d` form, and
   optionally delete the remote branch (`git push <remote> --delete <branch>`)
   when a remote is configured and the host does not delete it automatically.
   Rescue branches are never deleted by the plan; delete them manually only
   after confirming their commits are merged.

The `cleanup` commands are also returned separately under `cleanup.commands`
with notes, `required`, `requiresConfirmation: true` and `autoExecuted: false`.
If an existing session branch contains accepted commits on a rescue branch
while the session is otherwise `ACTIVE`, the plan warns about the rescue branch
but still reports the landing readiness of the session branch itself.

## NEEDS_SYNC and dirty worktree recovery

When a task is accepted while the review worktree is dirty or out of sync, the
provider does not force an update. It preserves the accepted commit on a rescue
branch `sinan-rescue/<session_id>/<task_id>` (with a `-<6 hex>` suffix if that
name already exists), marks the task session and development session
`NEEDS_SYNC`, and leaves the recorded session head unchanged. The planner
recognizes:

- branches under `refs/heads/sinan-rescue/<session_id>/` (current provider
  naming);
- the legacy `refs/heads/sinan/<session_id>/` prefix for compatibility;
- any local branch pointing exactly at a recorded task commit that is not the
  session head and whose name is tied to the session or task (detected with
  read-only `for-each-ref --points-at <commit>`).

If no rescue branch exists but a task record is `NEEDS_SYNC` and its recorded
commit is not in the session branch, the plan still reports `needs_sync` and
offers recovery based on that recorded commit.

For a `needs_sync` session the plan omits push/PR/merge/cleanup commands and
generates recovery steps:

1. **Inspect** the dirty review worktree (`status --short`, `diff`), registered
   worktrees, and each rescue branch (`log`, `show --stat`); without a rescue
   branch it inspects the recorded task commits (`show --stat`, `branch
   --contains`).
2. **Back up uncommitted review changes** before touching anything: export a
   binary patch of tracked changes to a file, copy untracked files separately,
   `git stash push --include-untracked -m sinan-backup-<session>`, or commit
   them on a separate backup branch. No destructive reset or clean command is
   suggested.
3. **Reconcile** by merging each rescue branch into the review worktree (or
   cherry-picking its accepted commit), resolving conflicts and committing; if
   no rescue branch exists, cherry-pick the recorded task commit(s) in task
   order after restoring the branch if necessary.
4. **Verify** the review worktree is clean, on the session branch and contains
   each rescue/task commit (`merge-base --is-ancestor <commit> HEAD`).

The planner is read-only and does **not** clear `NEEDS_SYNC` or update the
recorded head. After the Git recovery, follow your normal local maintenance
process to reconcile the recorded session state/head, then re-run the landing
plan; it stays `needs_sync` until the record is reconciled. Keep the rescue
branches and review worktree until the accepted work is safely in the session
branch.

A dirty review worktree in an `ACTIVE` session is `blocked` with a
`recovery-review-dirty` step that backs up uncommitted changes (patch export
and `stash push --include-untracked`), then asks you to decide whether those
changes belong in the session. Other blockers have their own safe recovery
steps: wait for an active task, investigate an unexpected session state,
inspect the repository path/history/references, restore a missing review
worktree (`git worktree add` after checking `worktree list`), put the review
worktree back on the session branch, or fast-forward a clean review worktree
that is behind (`git merge --ff-only`).

Never use destructive reset/clean commands to "fix" a dirty review worktree or
a rescue situation: they can discard the very changes the rescue flow is
preserving. The planner never suggests or runs them.

## Write plans with `--write-dir`

`--write-dir DIR` explicitly writes the plan; without it no files are written.

Layout:

- One selected session (`--session ID`, or the store has a single session):
  `DIR/landing-plan.md` and `DIR/landing.json`.
- Multiple sessions without `--session`: one directory per session,
  `DIR/<sessionId>/landing-plan.md` and `DIR/<sessionId>/landing.json`.
- No sessions recorded: no files are written and the CLI prints "No
  development sessions recorded.".

`landing.json` uses the same schema as `--json`, with `sessions` containing
that one session and `sessionsTotal: 1`; `landing-plan.md` is the same Markdown
rendered by the human CLI output.

Writing is guarded:

- **Directory safety** — the resolved directory must not be empty, the
  filesystem root, the home directory or one of its parents; must not contain a
  `.git` component; must not be a symlink or an existing non-directory.
- **No overlap** — the directory must not overlap the project repository
  (including being inside it or containing it), any session or task worktree,
  or the node store path (a directory containing the store counts as overlap).
  This is why plans cannot be written to `.artifacts` inside the project or
  next to the review worktree.
- **No clobbering** — existing target files with identical content are left
  untouched (the plan is deterministic, so re-running is idempotent and reports
  "Unchanged landing plan"). Existing target files with different content are
  refused, and nothing is written, unless `--overwrite` is passed explicitly.
  Symlinked targets, non-regular targets and directory/symlink components
  inside the layout are refused even with `--overwrite`.
- **Preflight then atomic write** — all targets and contents are validated
  before anything is created; each file is written to a temporary file in the
  target directory and renamed into place.
- **No side effects beyond files** — writing a plan does not run any Git
  command, execute any suggested command, or modify the node store; the
  read-only guarantee below still holds. Plan files contain local repository
  paths, branch/commit data and changed file names: keep them local and out of
  public sharing; they are not encrypted or access-controlled.

`--json` with `--write-dir` still prints only the JSON report on stdout; the
written paths are available from the files themselves. Non-JSON mode prints the
Markdown plan followed by `Wrote landing plan:` / `Unchanged landing plan:`
lines.

## Read-only and safety boundary

- **Store** — opened as SQLite `file:<resolved-path>?mode=ro`; only
  `SELECT` queries against `development_sessions`, `task_sessions` and
  `sqlite_master` are issued. No migration, insert, update or write occurs.
- **Git** — only fixed read-only operations are invoked: `rev-parse`,
  `status --porcelain`, `rev-parse --abbrev-ref`, `log`, `rev-list`, `diff
  --name-status`, `merge-base --is-ancestor`, `for-each-ref`, `symbolic-ref`,
  `remote`, and `rev-parse --git-common-dir`. Commands run with
  `GIT_TERMINAL_PROMPT=0`, `GIT_OPTIONAL_LOCKS=0` (avoids index/lock refreshes)
  and `core.hooksPath=/dev/null`, with a 30 second timeout.
- **Never executed** — nothing in the plan is run: no push, fetch, PR creation,
  merge, reset, checkout, commit, branch deletion, worktree add/remove/prune, or
  store write. `operationsNotPerformed` records the categories in JSON and the
  Markdown header states the same.
- **Path validation** — the project repository must be an absolute, existing
  Git top-level root; the review path must be absolute, not a symlink, not the
  filesystem root, not overlap the project repository, and be a Git worktree
  root sharing the repository's common Git directory. A failing check marks the
  session `blocked` and the planner does not run Git against that path.
- **Reference safety** — branch, base-ref and commit shapes are validated
  before being passed to Git or embedded in suggested commands. Unsafe recorded
  references are reported as blockers and never used. Paths, refs and hashes in
  suggested commands are shell-quoted; Markdown values use inline-code/fenced
  escaping so commit subjects and paths cannot break the document structure.
- **Limits** — the plan is not a security boundary or an approval. It does not
  check remote state, PR conflicts, branch protection or CI, does not create
  PRs or push, does not execute cleanup, and cannot clear `NEEDS_SYNC` for you.
  Local paths and commit metadata appear in the output; treat saved plans as
  internal artifacts.

## Tests

- `node/tests/test_landing.py` covers ready sessions after a `DONE` task
  (commits, changed files, tasks, PR text, steps, cleanup), empty sessions
  (`ACCEPTED_NO_COMMIT` and `ABANDONED`), dirty-review blocking, `NEEDS_SYNC`
  with real rescue branches plus custom-branch and no-branch fallbacks, active
  tasks, already-merged and base-moved sessions, unsafe/missing/symlinked
  review paths, `--json`, `--write-dir` layout/idempotence/conflict/overwrite,
  write-directory safety rejections, error exit codes and read-only snapshots
  (branch, head, status, refs, worktrees and store hash unchanged).
- `node/tests/test_workspace_sessions.py` covers the provider/session lifecycle
  and `session_status` hints.

```bash
uv run python -m unittest node.tests.test_landing node.tests.test_workspace_sessions
python3 scripts/check_docs_status.py --check
```
