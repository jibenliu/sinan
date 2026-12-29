# Accepted task outputs

Accepted task changes are mirrored into a stable output directory after the
task reaches `DONE`. This keeps generated files (for example
`docs/analysis.md`) out of random workspace IDs while leaving the isolated
workspaces and their audit evidence intact.

## Where files go

Both the node runner and the demo launcher accept `--output-dir PATH`:

- **Demo default:** `<repo>/.artifacts/output`
- **Direct `node.runner` default:** `.artifacts/output` relative to the node
  runner's working directory

`/.artifacts/` is already gitignored. The layout is:

```text
.artifacts/output/
  latest -> task-982701d46bfb40d2b18c6881b5d9c853
  latest.json
  task-982701d46bfb40d2b18c6881b5d9c853/
    .sinan-output.json
    docs/analysis.md
  sessions/
    index.json
    iter-checkout/
      index.json
      latest.json
```

- Each accepted task gets a directory named after its task ID.
- Files that differ from the baseline manifest are copied under the same
  repo-relative paths: added and modified files only. Deleted paths are listed
  in `.sinan-output.json`.
- `.sinan-output.json` records the task, run, workspace revision, baseline
  digest, candidate manifest digest, exported file hashes and deleted paths.
  For a session task it also records `sessionId`, and `latest.json` includes
  the same `sessionId` so an accepted output can be traced back to its
  development session branch.
- `latest.json` points at the most recently exported task. `latest` is a
  relative symlink to that task directory when the platform allows symlinks;
  use `latest.json` on platforms without symlink support.
- Unchanged baseline files are not copied. Use the isolated workspace or the
  existing [accepted-result export](../node/README.md#accepted-result-export-v0-stage-14b)
  when a full bundle/patch is required.
- Tasks with a valid `developmentSession` also update a per-session index
  under `sessions/<sessionId>/`. `index.json` lists the session's exported
  tasks (`taskId`, `runId`, `directory`, file paths/deleted paths, manifest
  digest) in export order (bounded to 256 tasks), and `latest.json` points at
  the most recently exported task of that session. `sessions/index.json` lists
  all known sessions and their latest task. Paths inside these indexes are
  relative to the output root. This gives multi-session work an independent
  "latest" view; the top-level `latest.json` remains the most recently exported
  task overall.
- Re-exporting an older task (`ALREADY_EXPORTED`) does not duplicate its
  session entry and does not move either the session or global `latest`
  pointer backwards. A task without `developmentSession` writes no session
  index. A node `ProjectProfile` can set `outputPolicy.sessionIndex: false` to
  keep the task-only layout.

Examples:

```bash
# demo: default output directory
uv run python scripts/run_demo.py --harness claude

# demo: explicit output directory
uv run python scripts/run_demo.py --harness claude --output-dir ./my-reports

# direct node runner
uv run python -m node.runner ... --output-dir /srv/sinan/output
```

After a task is accepted, its generated files are available at:

```text
<output-dir>/<task-id>/docs/analysis.md
<output-dir>/latest/docs/analysis.md
```

## When export runs

The node runner exports when its reconciliation loop first observes a task in
`DONE` while it still holds that run's local lease. This happens after the
normal FINAL approval; export does not change approval, E2, or guard semantics.
`CANCELLED` tasks are not exported. Runs with no changes are skipped
(`NO_CHANGES`), as are quarantined workspaces.

The export is idempotent: re-observing the same accepted task and manifest
returns `ALREADY_EXPORTED` without touching the files or `latest`.

Path layout and overlap checks live in `node/artifacts.py`
(`OutputPolicy`, `ArtifactTarget`); `node/output_export.py` uses a task target
for files and a session target for the additional session index. The node
runner validates `--output-dir` through the same policy at startup.

## Safety and limits

- **Only DONE tasks.** The function checks the coordinator-provided task phase
  before reading the workspace; it rejects non-DONE tasks.
- **No overlap.** Output cannot be the filesystem root, the repository root, a
  parent of the repository, `.git`, `examples/demo/repo` or any parent/child of
  the baseline source or demo state/workspaces, or the home directory itself or
  one of its parents (demo validation). The node runner rejects overlap with `--source` and
  `--workspace-root`.
- **No clobbering user data.** An existing `<task-id>` directory without our
  `.sinan-output.json` marker is refused. Replacing an owned task directory is
  atomic (staging directory + rename). An existing non-symlink `latest` file or
  directory is left untouched; `latest.json` still updates. The `sessions`
  directory and its children must not be symlinks; an invalid existing session
  index is refused rather than overwritten.
- **Stable snapshot check.** Exported files are hashed against the workspace
  snapshot taken at export time; a file changing during export fails the
  export. Symlinks are refused; files are bounded (2048 files, 64 MiB per file,
  256 MiB total).
- **Failure is visible but not blocking.** Export errors are logged by the node
  runner (`output-export-failed` action / `runner.log`) and the task is still
  completed; the lease is released so queued tasks proceed. There is no
  automatic retry loop or separate manual mirror command yet.
- **Not a security boundary.** The output directory contains the same data as
  the accepted workspace. Keep it outside public sharing; `.artifacts/` is
  ignored by git but not encrypted or access-controlled.
- **Demo reset scope.** `run_demo.py --reset` clears only the demo state
  directory, not accepted outputs. Remove the output directory manually if a
  clean slate is required.
- **Full export still separate.** For a bounded tar.gz, unified diff, checksum
  manifest and apply instructions, use `node.export_result`; accepted output
  mirroring is a convenience view of changed files.

## Tests

- `node/tests/test_output_export.py` covers changed/deleted manifests, latest
  pointers, idempotence, unowned output refusal, overlap rejection and the
  per-session task index/latest pointers.
- `node/tests/test_artifacts.py` covers `OutputPolicy` overlap/safety checks,
  task/session targets and identifier validation.
- `node/tests/test_material_citations.py` covers the full runner flow from a
  DONE task to `.artifacts`-style output and verifies the exported Markdown.
- `scripts/test_run_demo.py` covers the demo default/custom `--output-dir`,
  safety validation and runner command wiring.
