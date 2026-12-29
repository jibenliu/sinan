# Local test runners and W0/W1 test assertions

The default verification path can run an operator-registered local test suite
twice — once on the baseline source copy (W0) and once on the candidate
workspace copy (W1) — and record per-case evidence in the normal evidence
bundle. This adds **local test files and existing tests** to acceptance without
turning task input into executable commands.

The manual runner is opt-in. A node loads the operator configuration with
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
- A manually configured command runs with the permissions of the node account.
  Use a dedicated low-privilege node account and review the test source.

## Restricted starter tests on macOS

For a trusted project with explicit approval to run tests, the local host can
use `node.starter_tests.starter_command(engine)` to configure a fixed JSON
suite with `cwd: "."` and `testPaths: ["tests/"]`. A nested suite instead
uses a module directory such as `apps/orders` and repo-relative paths
such as `apps/orders/tests/`. The restricted test process runs at that
module root. A single nested suite cannot read siblings. The host can recheck the
local executable and adapter files listed by `starter_runtime_files(engine)`.
Both functions accept only these engine names.

| Engine | Files under `tests/`, including subdirectories | Runtime |
| --- | --- | --- |
| `unittest` | Importable `test*.py` modules with `unittest` cases | Isolated Python with site initialization and bytecode writes disabled |
| `pytest` | `test_*.py` and `*_test.py` | Trusted installation in the Host interpreter prefix. Fixed collection with project settings, conftest and plugin autoload disabled |
| `node-test` | `*.test.js`, `*.test.cjs`, `*.test.mjs` | Built-in `node:test` with in-process isolation and per-case events, tested with Node 22.23.3 |

The pytest adapter was exercised with Python 3.15 and pytest 9.2.0. Its
installation must include `_pytest`, `py.py`, `pluggy`, `packaging`, `iniconfig`
and `pygments` in the same unlinked site-packages directory. Older Python
versions may require additional dependencies. Unsupported installations
leave the other engines available. The project cannot install dependencies.

Python and CommonJS can import local code from the project root and `src/`.
Use relative imports for ES modules. Node is selected from
`/opt/homebrew/bin/node`, `/usr/local/bin/node` or `/usr/bin/node`.
The launcher never installs packages or invokes package scripts.

The launcher requires the temporary snapshot and separate run directory
provided by `TestSuiteRunner`. It rejects links and special files. A
default-deny `/usr/bin/sandbox-exec` profile allows the test process to
read the snapshot, the fixed adapter and runtime files. It denies network
access, child processes, writes to the project and access to personal files
outside the snapshot. The test environment omits user settings. Reads of
common private paths such as `.env*`, `.npmrc`, `.netrc`, `.ssh/` and
VCS directories are blocked inside the copy. Other files can contain
secrets. Review the project and remove sensitive material before approval.
Tests run in the same process as their framework and can affect its results.

The launcher discards test output and emits stable SHA-256 case IDs,
statuses and optional categories from a fixed vocabulary. Assertion failures are `FAIL`. Skips, Python expected failures,
Node tests marked `todo` and skipped Node groups are `SKIP`. Each matching file must
yield cases. Empty files, missing dependencies, incomplete reports and
unsupported runtime features cannot establish a passing baseline. Missing
platform support or executables disable the adapter. There is no fallback
to unrestricted execution. The normal suite timeout still applies.

The [Host setup](projects.md#starting-with-code-checks) uses
`TestSuiteRunner.probe` to collect a complete passing baseline. It writes
the observed case IDs into a single `tests_preserve` assertion. The suite
records `pinnedTestSourceDigest` as `sha256:` plus 64 lowercase hexadecimal
digits. Each run compares this value with the overlay digest of the relative
test paths and their contents before launching the suite. Changed tests
produce `TEST_SOURCE_CHANGED`. With the same trusted test sources, a strict
superset discovered identically on both snapshots is included for this run.
Every additional case must pass. See `actual.evidence.additionalBaselineCases`.
A missing confirmed ID, asymmetric collection or a skipped case makes the
result inconclusive. A reported failure of a required candidate case remains
a failure even when the observed sets differ. The saved minimum never shrinks.

Only a copy failure before launch triggers one automatic retry in a fresh
directory. The snapshot records `retriedAfter`. Test commands are never
automatically replayed after launch. See [rechecking](projects.md#rechecking-a-saved-change)
for explicit recovery after a runner problem.
A pinned suite requires explicit IDs and disallows `includeAllBaselinePassing`.
Both snapshots must pass all named cases. The 30-second timeout applies
separately to each run. Pinning a manually supplied command does not give
that command the starter sandbox.

## Host-registered adapters

A trusted operator can provide a [registry](../examples/code-adapters/README.md)
for projects using other frameworks. The Host binds the executable bytes to
`pinnedAdapterDigest` and checks ownership, mode and digest before launch.
A mismatch produces `ADAPTER_CHANGED`. External interpreters, imported modules
and system tools remain operator responsibilities. The adapter runs with
the Host user's privileges, even though its working directory is a copy.
Use the same stable case identifiers across snapshots.

## Requirement-driven checks

The [planner](../node/core/domain/requirement_plan.py) runs locally in the Web
preview, the coordinator and the worker. The restricted launchers classify
names before hashing. During initial validation, operator JSON reports may
attach a list of known `topics` to a case. Otherwise the probe classifies
readable JSON or JUnit IDs. `caseTopics` in the local suite maps approved case
IDs to categories. The heartbeat exposes counts for normal, empty, boundary,
invalid, permission, concurrency, duplicate, recovery and compatibility
scenarios. A case can have several categories. Counts are hints, never an
estimate of coverage. A newly discovered case has no name-based attribution
until reviewed.

Only a pinned three-member code starter publishes `requirementChecks`.
Its fingerprint includes the suite, module, checks, approved case IDs,
adapter information and test source digest. The wizard records the preview
digest in a goal source reference. At creation or revision the coordinator
recomputes the plan from the worker catalog and instruction, excluding the
standard untrusted attachment appendix. Direct clients without a preview
receipt also get a recomputed plan. An inconsistent receipt or lost required
descriptor fails admission. Revising a goal to require fewer examples
needs a fresh receipt. Migration 029 stores the public summary and
the descriptor needed for another review on the goal
version. Older goals keep their previous semantics.

### Optional example protocol

An operator adapter can opt in with `exampleFunction`, an ASCII identifier
of up to 48 letters, digits and underscores, starting with a letter or
underscore. This is a fixed routing label. The executable always runs with
its registered command. Both test source and executable must be pinned.
An optional `exampleIntegerRange` declares inclusive lower and upper safe
integer bounds for this input. Out-of-range samples are rejected before
task creation. See the [Go and Ruby examples](../examples/code-adapters/README.md).

Each complete input line can be a call such as `quote({"items":[4,6]}) -> {"total":10}`
or `Input null, expected "empty"`. Chinese input and expected labels, arrows,
and optional list prefixes are supported. Only a matching registered handler
can receive inputs. Unmatched names appear as manual checks. Duplicate inputs,
duplicate object keys, expressions, out-of-range values and invalid named
examples require correction. Inputs and outputs are JSON data. Each plan
accepts at most 16 distinct inputs in 32 KiB. Each value allows four container
levels, 32 members per container, strings up to 512 characters without control
characters, finite floats and integers within the exact JavaScript integer
range. The comparator distinguishes booleans, integers and floats, orders
arrays and compares objects independently of key order.

1. In each separate snapshot run, read the file named by `SINAN_EXAMPLE_INPUT`.
   It contains only numbered inputs, for example
   `{"examples":[{"id":1,"input":{"items":[4,6]}}]}`.
   These variables are absent during the baseline setup probe and in tasks
   with no runnable examples. Never interpolate data into a command or script.
2. Write a fresh file at `SINAN_EXAMPLE_OUTPUT` containing
   `{"observations":[{"id":1,"actual":{"total":10}}]}`. Include exactly one
   observation per input, in the original order, with no extra fields.
   Preserve the separate test report and its normal exit code. Invalid or
   unavailable measurements must not be guessed.
3. The verifier checks both files, including the original input bytes, file
   types, size (64 KiB per file), IDs and value types. The exchange does not
   pass expected results to the test process. The original goal is visible
   to the coding tool. The operator and adapter remain trusted.
4. Regression tests must still pass before and after. A complete original
   example mismatch is allowed. A candidate mismatch fails the test member.
   Missing observations are inconclusive and cannot mask a failing regression.
   A retry uses the same approved candidate, goal and checks.
5. The independent report carries the plan digest, ordered before/after
   verdicts and candidate pass counts for related tests. The coordinator
   checks the digest, source, count and verdicts even if the worker reports
   an overall pass. Task detail projects the latest evidence for this run
   and goal version. No expanded examples or execution commands are added to
   the summary.

No arbitrary repository functions are called from requirement text.
Built-in frameworks currently supply regression evidence and topic hints.
Use a registered operator adapter for new executable examples. Colocated
test trees and projects that require a shared build step need a reviewed profile.

## Joint module checks

A Host-generated primary suite can bind up to three additional suites in the
same repository. The outer scope and protected-test checks still apply.
The runner evaluates the pinned primary and all selected consumers on
separate baseline and candidate snapshots. Each uses its own working directory,
timeout, expected IDs and original tests. A case with the same name in two
modules must pass twice. Only the primary receives example inputs.

- `jointSuites` lists each peer suite, source root and approved cases in order.
  Nested groups, duplicate peers, overlapping roots and unpinned peers are
  rejected. `readSources` grants built-in tests read access to the other
  selected source roots in the private snapshot. Their own source, tests
  and package metadata remain readable. No peer write grant is added.
  Registered primary adapters still have the operator's local permissions.
- At setup or refresh the scanner reads at most 32 KiB per source file,
  256 KiB per selected root and 64 KiB for the adjacent package manifest.
  Import-like statements and package dependencies produce a graph of
  indexes in `moduleDependencies`. The preview marks named modules, direct
  dependencies and transitive consumers. Ambiguous short names are ignored.
  Dynamic imports or aliases may be missed. Hints never exclude a selected
  suite and do not constitute coverage.
- The plan fingerprint binds every suite and graph edge. Its top-level
  `caseCount` and topic hints describe the primary. The UI sums counts from
  `checks.modules`. The verifier reports ordered per-module verdicts and
  changed file counts. A failure takes precedence over missing evidence.
  Missing, repeated, stale or out-of-order results cannot authorize delivery,
  even if the parent reports success. No automatic retry can change that
  plan. [Refresh the project](projects.md#refreshing-a-registered-code-project)
  to update the baseline for future work.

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
`SINAN_TEST_REPORT`). The root must be `testsuite` or `testsuites`. Nested suites
are supported to a depth of 32. Put `testcase` directly under a `testsuite`.
Declared counts for tests, failures, errors and skips must match the results.
Unknown outcomes, disabled cases at suite level, inconsistent counts or
suite-level errors invalidate the report. Case statuses such as `notrun`
count as skipped.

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

For unpinned suites, `expected` is normally a non-empty unique list of test case IDs (`≤512`). Cases not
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

For unpinned suites a missing expected case in W1 is `FAIL`. If W1 passes but the baseline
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
   an `actual.evidence` object with the runner command (pinned suites record
   the test digest in its place to keep local paths private), report format, cwd,
   timeout, `testPaths`, and the full `observedCases` map for baseline and
   candidate (all cases from the report, not only the expected subset).

The normal evidence bundle includes both W0 and W1 observations for
`tests_fixed` / `tests_preserve`, and the existing approval/E2 flow is
unchanged. The candidate workspace is not modified by test execution. The
evidence-bundle API projection is intentionally bounded to 500 characters per
assertion field and marks truncated fields with `truncatedFields`; the raw
bundle record retains the complete `actual.evidence` payload.

## Limits and remaining gaps

- **Fixed or operator-configured suites only.** There is no Web upload for
  test files or per-task runner command. Other frameworks need an operator
  configuration that produces a JSON or JUnit report.
- **Trusted local code execution.** The restrictions above apply only to
  the three built-in starter engines. General operator commands retain the node
  account's filesystem and network access.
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
