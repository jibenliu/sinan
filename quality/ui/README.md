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
| `run_refactor_checks.mjs` | Duplicate creation, lost responses, service worker upgrade and offline reload. |
| `run_acceptance_checks.mjs` | Required and optional previews, stale responses, recovery and mobile creation. |
| `run_acceptance_report_checks.mjs` | Report rendering, decision flow and read-only states with intercepted writes. |
| `stress_coordinator_concurrency.mjs` | Concurrent reads through the proxy. Any failed request or fixture traceback fails the check. |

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
