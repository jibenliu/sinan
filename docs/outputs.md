# Accepted task outputs

After final acceptance, the worker attempts to copy changed files into a
stable local directory. Check the task overview for the worker's receipt.
Approval can finish before the copy starts. The isolated workspace and its
audit evidence remain separate.

## Where files go

Both the node runner and the demo launcher accept `--output-dir PATH`:

- **Host default** — `<data-dir>/projects/<projectId>/output` unless a
  project profile overrides the directory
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

- Each successful export gets a directory named after its task ID.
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

For a successful export of an analysis document, look in the task folder.
The second path is convenient only while this task is still the latest export.

```text
<output-dir>/<task-id>/docs/analysis.md
<output-dir>/latest/docs/analysis.md
```

## Reading the result and continuing

Web and mobile clients display the worker's reported outcome separately from
final acceptance. The receipt describes the files at export time. A later
edit, deletion or Git merge does not update this record.

| Result | What to check |
| --- | --- |
| Exported | Open the verification details in Web. Added and modified files count as files. A deletion-only export contains the marker with its list of deleted paths. |
| No changes | Both snapshot digests match. There is no task folder to collect. |
| Skipped | Check the output configuration, missing workspace or quarantine status on the worker. |
| Failed | Check write permissions, version mismatch, invalid output or a local copy error. Treat any leftover files as unverified. |
| No confirmed receipt | The worker may be offline, running an earlier version or still reporting. Refresh or inspect the worker. The task phase alone cannot establish the outcome. |

Run the command from the Web overview in the Sinan checkout on the worker.
Replace the placeholders with the output root, the task folder and the
**marker digest** from this task. Use the task directory directly, since
`latest` can change.

```sh
python -m node.verify_output "<OUTPUT_ROOT>/<task-id>" --marker-digest "sha256:<64-hex-digits>"
```

This read-only check compares the marker bytes with the saved digest, checks
the task folder name, and verifies the sizes and hashes of the listed files.
Missing or unexpected files, symlinks and changed bytes fail the check. The
deletion count describes entries in the marker. No source files are removed.
The separate manual patch export instructions only copy a command template.
No button uploads the files or applies the patch.

The handoff preview includes the source task, project, goal version, a bounded
first line of the goal, allowed paths, an evidence hint and any available
session reference. To keep working on the same code, explicitly select the
[confirmed version](development-sessions.md) on the original machine in the
Web creation flow. Review the summary
before copying it. A plain personal task can seed the next editable request
in the same account and project. This starts a new task after review. It
does not transfer a working copy, CLI session, check results or approvals.
Existing drafts take precedence. For a template, team policy or independent
acceptance, copy the summary and follow the original review process.

## When export runs

The node runner exports when its reconciliation loop first observes a task in
`DONE` while it still holds that run's local lease. This happens after the
normal FINAL approval; export does not change approval, E2, or guard semantics.
`CANCELLED` tasks are not exported. Runs with no changes are skipped
(`NO_CHANGES`), as are quarantined workspaces.

For ordinary tasks, the runner compares the current manifest to the one
recorded for the approved evidence bundle. For independent acceptance, it
checks the accepted run, contract, baseline, candidate digest and workspace
revision. Missing evidence or changed bytes stop the export. A matching
existing marker and verified files return `ALREADY_EXPORTED` locally. The
receipt still reports a successful export. Neither the files nor `latest`
are replaced.

## Receipt delivery and recovery

Update the coordinator through migration
[027](../services/coordinator/migrations/027_output_receipts.sql) before
updating workers. See the [HTTP contract](../contracts/api/v1/openapi.yaml)
and [worker delivery logic](../node/runner/outputs.py).

- The worker sends `PUT /v1/nodes/{nodeId}/output-receipts/{runId}` with
  `Idempotency-Key: output:<runId>` through the configured node authentication
  policy. Only the owner of the current closed run for this project and task
  can report after final acceptance. Independent verification also binds the
  candidate and baseline to the accepted attempt. An identical replay gets
  the original timestamp. A different receipt returns HTTP 409.
- `GET /v1/tasks/{taskId}` can include `outputReceipt`. It contains the
  identifiers, time and fixed outcome. Successful copies include a directory
  name and marker digest. Both successful copies and no-change receipts
  include snapshot digests and counts. No absolute paths, raw errors or file
  contents are sent in a receipt. A late receipt leaves the task revision,
  decision, verification and Git state unchanged. Refresh this field even
  when the revision stays the same.
- The worker saves the report in its local SQLite `node_output_receipts`
  table in the same transaction that clears the lease. It checks one due
  report per tick. After a timeout or restart it reads the task first and
  checks the current owner and run. If a matching receipt exists, it clears
  the pending report without another write. A missing acknowledgement never
  causes another file export.
- Transient errors use delays starting at 10 seconds and doubling to a
  maximum of 300 seconds, with up to 12 attempts. A permanent refusal,
  conflicting record or exhausted budget parks the row with `next_attempt`
  set to NULL. HTTP 408 and 429 are transient. Inspect the task and the
  worker log before investigating the parked record. There is no automatic
  second export for a failed copy. A worker that never observes `DONE` with
  the matching lease has no report to retry.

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
- **Preserving existing data.** The worker publishes a verified staging
  directory by rename. It refuses an existing folder with a missing or
  different marker, including an earlier run with the same task ID.
  An existing non-symlink `latest` file or
  directory is left untouched; `latest.json` still updates. The `sessions`
  directory and its children must not be symlinks; an invalid existing session
  index is refused rather than overwritten.
- **Stable snapshot check.** Exported files are hashed against the workspace
  snapshot taken at export time; a file changing during export fails the
  export. Symlinks are refused; files are bounded (2048 files, 64 MiB per file,
  256 MiB total).
- **Failure is visible but not blocking.** Export errors are logged by the node
  runner (`output-export-failed` action / `runner.log`). The task remains
  complete and the lease is released so queued tasks can proceed. A report
  retry only sends metadata.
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

- `node/tests/test_runner.py` exercises ownership, invalid input, write-once
  semantics, permission failures, offline recovery, retry limits and lost replies.
- `services/coordinator/tests/test_acceptance_depth.py` checks independent
  votes and rejects a receipt with a different baseline or candidate.
- `node/tests/test_opencode_loopback.py` includes an opt-in local CLI run
  from a Host starter through verified output. See [adapters](adapters.md).
- `node/tests/test_output_export.py` covers changed/deleted manifests, latest
  pointers, idempotence, unowned output refusal, overlap rejection and the
  per-session task index/latest pointers.
- `node/tests/test_artifacts.py` covers `OutputPolicy` overlap/safety checks,
  task/session targets and identifier validation.
- `node/tests/test_material_citations.py` covers the full runner flow from a
  DONE task to `.artifacts`-style output and verifies the exported Markdown.
- `scripts/test_run_demo.py` covers the demo default/custom `--output-dir`,
  safety validation and runner command wiring.
