# Sinan browser tests

Run these development checks from the repository root. They use Node.js 22+,
npm 10+, Python 3.12+ and a local Chrome installation. Set `AC_UI_CHROME` to
the browser executable if Chrome is outside the default macOS location.
Playwright uses the installed browser. Docker and Git history are optional
for the current tests.

```sh
npm --prefix quality/ui ci
python3 quality/ui/run_fixture.py --check
node quality/ui/run_checks.mjs
node quality/ui/run_stage8_checks.mjs
node quality/ui/run_refactor_checks.mjs
node quality/ui/run_personal_checks.mjs
node quality/ui/run_session_version_checks.mjs
node quality/ui/run_acceptance_checks.mjs
node quality/ui/run_acceptance_report_checks.mjs
```

Each command starts a disposable coordinator and web proxy on loopback.
The fixture seeds a temporary SQLite database through the coordinator API,
node protocol and signed test webhook. Playwright supplies test identity
headers. Use the fixture only for local testing. Keep `AC_UI_STATE_FILE`
unset for fresh runs, especially when testing writes.

| Command | What it checks |
| --- | --- |
| `run_checks.mjs` | 38 checks across navigation, keyboard, IME, trusted identities and the advanced creation wizard. Includes 61 layout views and 48 axe scans. |
| `run_stage8_checks.mjs` | 13 approval checks on 241 fixture tasks, including decision bodies, real rejection of truncated previews, retry behavior, accessibility, two current Python RETURN tests and fixture cleanup. |
| `run_personal_checks.mjs` | Personal workflow cases for approvals, document checks and delayed tool discovery, mobile editing, worker changes, late or invalid receipts, deletions, bounded project-apply conflicts and explicit retry, Host project output/test-setup/reset active-task flows, handoff and read-only tools. |
| `run_session_version_checks.mjs` | Chinese and English flows for worker-bound version selection, conflicts, explicit reselection and starting separately. |
| `run_refactor_checks.mjs` | Duplicate creation, lost responses, service worker upgrade and offline reload. |
| `run_acceptance_checks.mjs` | Required and optional previews, stale responses, recovery and mobile creation. |
| `run_acceptance_report_checks.mjs` | Report rendering, decision flow and read-only states with intercepted writes. |
| `stress_coordinator_concurrency.mjs` | Concurrent reads through the proxy. Any failed request or fixture traceback fails the check. |

## Optional local OpenCode test

On macOS with Chrome and the [OpenCode 2.7.0 prerequisites](../../docs/adapters.md),
set the absolute path to the standalone executable. Run from the repository
root after installing the UI dependencies.

```sh
AC_OPENCODE_EXECUTABLE=/opt/opencode/bin/opencode AC_TEST_OPENCODE_LOOPBACK=1 \
  uv run --frozen python -m quality.ui.run_opencode_starter
```

This command creates its own project, Host, worker, Web service and coordinator
on loopback. The browser validates the document profile, confirms activation,
reviews the plan and records both decisions as the task creator. A real CLI
writes a scripted sample through a temporary local model endpoint. The test
checks the visible receipt against the actual output, and verifies the source
is unchanged. Model quality and production credentials are outside this test.

Add one `--case` argument to the same command to exercise these scenarios.
The code scenarios use temporary sources and a scripted loopback model.
Python and Node use the [bilingual example](../../examples/code-project/README.md)
and [macOS test launchers](../../docs/test-runners.md#restricted-starter-tests-on-macos).
Go and Ruby run the [Host adapter samples](../../examples/code-adapters/README.md)
with local user permissions. They require installed tools and no downloads.
Single-module samples use three baseline cases.

| Case | Expected evidence |
| --- | --- |
| `document` (default) | Document sample validation, explicit draft choice, review, acceptance and `docs/analysis.md` applied to the project and exported |
| `document-auto` | Confirm both optional decisions are off by default. Opt in on a personal document, verify reset on deselection, then check both recorded decisions and the exported file |
| `python` | Select unittest, approve the baseline, apply the single-file suggestion for `src/double.py`, pass all three checks and verify the exported file |
| `node` | Same flow in English at 390 px for `src/double.js`, despite a deliberately failing package script that must never run |
| `pytest` | Three parameterized cases with an invalid project option deliberately excluded. Run the command with a trusted pytest installation |
| `modules` | Explicitly choose the second of two modules using the same engine. The unselected module fails on import. Only the selected file may change |
| `joint` | Add a fourth test after registration and select a consumer. Refresh in place and verify five passing tests, one changed file and the exported output |
| `joint-regression` | Keep all three primary tests green while a dependent module computes the wrong discount. No final decision or export |
| `ruby` | Reject an out-of-range example before creation. Existing tests stay green while one previously wrong example becomes correct. Verify both verdicts and the receipt |
| `behavior` | All original Ruby tests pass but the candidate is wrong for −4. Show the mismatch, with no final approval or export |
| `go` | A local Go toolchain with dependency downloads disabled produces a JUnit report for `shop/` and checks two examples on both copies |
| `invalid` | A truncated candidate report retains an unverified review and creates no final vote or output |
| `recover` | After that same failure, explicitly recheck in the browser. Verify two reports in one run, one code review and one accepted output |
| `broken` | Original test fails. No registration, task or model call |
| `regression` | Original test passes and edited code fails. The evidence records a failed check. No final decision or output receipt |

The built-in code scenarios include one example that has no registered
handler. The preview must flag it for manual review. Every successful code
scenario checks the requirement panel on the final approval page.
The harness checks the original file contents after each run. A failed
scenario exits nonzero. These samples do not measure model quality.

## Results and screenshots

Default reports go to `.artifacts/ui/`. Each fixture owns a temporary directory
under `.artifacts/ui/.smoke/` and removes it on shutdown. Keep local reports,
state files, browser profiles and screenshots out of version control.

Use a new output directory for each run to preserve earlier results. Both
check scripts take a **file** with `--out`. Capture takes a **directory**, reads
its `checks.json` when present and writes a report, manifest and screenshots.

```sh
out="$(mktemp -d)"
node quality/ui/run_checks.mjs --out "$out/checks.json"
node quality/ui/capture.mjs --with-1b --out "$out"
node quality/ui/run_stage8_checks.mjs --out "$out/stage8.json"
```

The screenshot matrix covers light and dark themes in English and Chinese
at 1440×900 and 390×844, plus a 1024×768 spot check. Use `--only-1b` for
the wizard or `--screen create-step1` for one screen. The manifest records
layout errors, runtime errors and file hashes. Screenshots do not undergo
pixel comparison.

The approval self-check records five answers alongside the checks file
(`stage8.json.questions.json` in this example). The default output uses
`stage8/thirty-second-questions.json` and protects an existing
`stage8/checks.json` from overwrite. Use a fresh `--out` or explicitly pass
`--allow-overwrite`.

## Historical checks in a full checkout

The Stage 0 tree ID in `test_baseline.json` provides optional Git comparison
metadata. Without that object the report marks the comparison unavailable
and still computes current source hashes.

In a full repository, `node quality/ui/verify_stage8_history.mjs` verifies
39 previous files, 14 screenshots, the baseline, reviewer report and frozen
runtime against the pinned release commit. Missing history or a changed hash
fails that command. It reads Git blobs in memory.

Older snapshot-dependent tools require `SINAN_UI_HISTORY` set to an archived
release root containing its source and original UI evidence tree. Their
integrity checks are release-specific. Use the matching archive for each
stage. They read historical inputs there and write new results to
`.artifacts/ui/`. Source distributions may omit these historical tools.
