# Local test runners and W0/W1 test assertions

The default verification path can run an operator-registered local test suite
twice — once on the baseline source copy (W0) and once on the candidate
workspace copy (W1) — and record per-case evidence in the normal evidence
bundle. This adds **local test files and existing tests** to acceptance without
turning task input into executable commands.

The feature is opt-in: a node only runs tests when it is started with
`--test-runners PATH`. Assertion packs using test kinds without that flag
evaluate `UNKNOWN` (`TEST_RUNNER_NOT_CONFIGURED`) rather than passing.

## Trust boundary

- The node owner writes the runner JSON; the task, reviewer, Web UI and model
  cannot upload or edit it.
- An assertion names a registered suite (`parameters.suite`). It cannot supply
  a command, URL, interpreter, parser or working directory.
- Test files are taken from the baseline source (`testPaths` under the W0
  source), or from an operator-provided local directory
  (`testSourceDir`). Candidate edits to those test paths are overwritten before
  execution, so changing tests cannot change the verdict.
- The runner executes trusted local test code with the permissions of the node
  account. It is not a sandbox for malicious test code. Use a dedicated
  low-privilege node account and review the test source.

## Register a suite

Create a JSON file on the node host, for example `test-runners.json`:

```json
{
  "suites": {
    "unit": {
      "command": ["/path/to/venv/bin/python", "-m", "unittest", "discover", "-s", "tests"],
      "cwd": ".",
      "timeoutSeconds": 120,
      "report": "json",
      "testPaths": ["tests/"]
    },
    "junit": {
      "command": ["/path/to/venv/bin/python", "tests/run_junit.py", "{report}"],
      "report": "junit",
      "testPaths": ["tests/", "local-tests/"]
    }
  }
}
```

Start the node runner with the file:

```bash
uv run python -m node.runner ... \
  --assertion-pack /path/to/pack.json \
  --test-runners /path/to/test-runners.json
```

The file is validated before the node starts. Unknown fields, unsafe paths,
missing `testPaths`, invalid report formats or non-integer timeouts cause an
error and no node starts.

| suite field | required | meaning |
| --- | --- | --- |
| `command` | yes | Non-empty string array (`1..64` entries, each `≤1024` chars). Executed without a shell. `{report}` is replaced by a temporary report path; `SINAN_TEST_REPORT` also points there. |
| `cwd` | no | Repo-relative directory, default `.`. Must resolve inside the temporary snapshot. |
| `timeoutSeconds` | no | Integer `1..600`, default `120`. On timeout the process group is killed; the snapshot result is `UNKNOWN` / `TEST_TIMEOUT`. |
| `report` | no | `json` (default) or `junit`. |
| `testPaths` | yes | Non-empty unique list of repo-relative files or directories. These paths are replaced in both snapshots with the trusted test source. |
| `testSourceDir` | no | Absolute local directory containing the trusted tests; when omitted, tests come from the baseline source. |

Limits: at most 32 suites, 512 cases per report, 512 expected cases per
assertion, 2 MiB report, 8 MiB per test file, 32 MiB total overlaid test source.

## Report formats

### JSON

The command must emit one JSON object on stdout, or write it to the
`{report}` path:

```json
{
  "cases": [
    {"id": "tests.test_orders.OrderTests.test_filter", "status": "PASS"},
    {"id": "tests.test_orders.OrderTests.test_paging", "status": "FAIL"}
  ]
}
```

`id` is a non-empty string (≤512 chars, no control characters, unique within
the report). `status` is `PASS`, `FAIL` or `SKIP`. An empty report, duplicate
IDs or malformed JSON is `UNKNOWN` / `TEST_REPORT_INVALID`. Mixing logs into
stdout is not supported; write diagnostics to stderr or to the report path.

### JUnit XML

For `report: "junit"` the command must write XML to the `{report}` path (or
`SINAN_TEST_REPORT`). `testcase` elements are read from any nesting level:

- `id` is `classname.name` when `classname` is present, otherwise `name`.
- A child `<failure>` or `<error>` is `FAIL`; `<skipped>` is `SKIP`; otherwise
  `PASS`.
- `<!DOCTYPE>` / `<!ENTITY>` declarations, malformed XML, empty suites and
  duplicate IDs are rejected as `TEST_REPORT_INVALID`.

The process exit code must agree with the report: a report containing `FAIL`
requires a non-zero exit, and a report without `FAIL` requires exit `0`.
Otherwise the snapshot is `UNKNOWN` / `TEST_EXIT_CONFLICT`.

## Assertion kinds

Add one of these assertions to an operator pack. Check it with
`uv run python -m node.assertion_pack --check pack.json`.

```json
{
  "assertionId": "AC-FIX",
  "kind": "tests_fixed",
  "expected": ["tests.test_calc.CalcTests.test_add"],
  "parameters": {"suite": "unit", "scopePaths": ["src/"]}
}
```

```json
{
  "assertionId": "AC-KEEP",
  "kind": "tests_preserve",
  "expected": [
    "tests.test_calc.CalcTests.test_identity",
    "tests.test_calc.CalcTests.test_negative"
  ],
  "parameters": {"suite": "unit", "scopePaths": ["src/"]}
}
```

| kind | W0 requirement | W1 requirement | PASS when |
| --- | --- | --- | --- |
| `tests_pass` | not run | all expected cases `PASS` | candidate passes every expected case |
| `tests_fixed` | every expected case `FAIL` | every expected case `PASS` | W0 fails the target cases and W1 passes them |
| `tests_preserve` | every expected case `PASS` | every expected case `PASS` | historical cases pass before and after |

Parameters are required for all three kinds:

- `suite`: registered suite name.
- `scopePaths`: non-empty repo-relative prefixes used by simple mode to decide
  whether the acceptance check matches the plan's allow paths. The runner does
  not change execution based on this field.

`expected` is a non-empty unique list of test case IDs (`≤512`). Cases not
listed are still executed and included in report counts, but they do not
determine the assertion result; add another assertion if they matter.

For `tests_preserve`, an operator can add
`"includeAllBaselinePassing": true` to record "keep every case that passes at
W0". The explicit `expected` list may then be empty or a subset; the effective
expected set is the union of the explicit IDs and all `PASS` cases observed in
the W0 run (still bounded to 512). If W0 reports no passing case the assertion
is `UNKNOWN` (`NO_BASELINE_PASSING_CASES`), and if any explicit expected case
failed at W0 the normal `BASELINE_NOT_ESTABLISHED` rule applies. The flag is
rejected (`INVALID_TEST_PARAMETERS`) for `tests_pass` / `tests_fixed`.

A missing expected case in W1 is `FAIL`. If W1 passes but the baseline
expectation is not established (for example `tests_fixed` was already passing
at W0, or a `tests_preserve` case failed at W0), the result is `UNKNOWN` with
`BASELINE_NOT_ESTABLISHED` rather than a misleading PASS.

## Execution and evidence

For each required snapshot the verifier:

1. Verifies that the baseline source still matches the workspace baseline
   manifest (`BASELINE_SOURCE_CHANGED` is `UNKNOWN` if it drifted).
2. Copies the baseline source or candidate workspace into an isolated
   temporary directory (never runs tests in the workspace). `.git`, VCS data,
   `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`,
   `.agentconsistency`, `.venv` and `node_modules` are not copied. Use an
   absolute interpreter path or dependencies outside the snapshot.
3. Overwrites `testPaths` in the copy with the trusted test source (baseline
   source, or `testSourceDir`). The overlay digest is recorded as
   `testSourceDigest`.
4. Runs the suite with a minimal environment (`PATH`, a temporary `HOME` /
   `TMPDIR`, locale, `SINAN_TEST_REPORT`), a bounded timeout and redirected
   output.
5. Parses cases and records expected-case statuses, counts, exit code, report
   digest and source digest in the assertion `actual` value. It also records
   an `actual.evidence` object with the runner command, report format, cwd,
   timeout, `testPaths`, and the full `observedCases` map for baseline and
   candidate (all cases from the report, not only the expected subset).

The normal evidence bundle includes both W0 and W1 observations for
`tests_fixed` / `tests_preserve`, and the existing approval/E2 flow is
unchanged. The candidate workspace is not modified by test execution. The
evidence-bundle API projection is intentionally bounded to 500 characters per
assertion field and marks truncated fields with `truncatedFields`; the raw
bundle record retains the complete `actual.evidence` payload.

## Limits and remaining gaps

- **Operator-configured suites only.** There is no Web upload for test files,
  no per-task runner command, and no discovery of a framework without an
  adapter. A project must provide a JSON or JUnit report (or a small wrapper
  script) through the trusted config.
- **Trusted local code execution.** The node account and test code are trusted
  at the same level; network access and filesystem access are not sandboxed by
  this feature. Run the node on a dedicated host/account for untrusted
  projects.
- **Expected case selection.** `tests_preserve` supports
  `includeAllBaselinePassing` to preserve every W0-passing case without a
  hand-written list; `tests_pass` and `tests_fixed` still require explicit
  case IDs. New tests in a candidate are not trusted unless they are part of
  the baseline or `testSourceDir`.
- **Test source is overlaid, not merged.** Tests added only in the candidate
  under `testPaths` are discarded. Tests outside `testPaths` are not
  protected; configure the runner command to discover only the trusted test
  directories.
- **No ACCEPTANCE_V1 integration yet.** The optional independent-verifier mode
  still runs its registered pilot probes. This feature extends the default
  assertion-pack workflow; it does not change `ACCEPTANCE_V1` contracts or
  its `PRESERVE`/`BUGFIX` checks.
- **Reporting, not coverage.** A passing suite proves only the cases and
  expected sets recorded in the bundle. It does not prove untested historical
  behavior or code coverage.
