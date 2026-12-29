# Authoring assertion packs

Operators bind JSON packs to a node with `--assertion-pack PATH`. Repeat the
option to load multiple packs. Each rule becomes an `AssertionSpec` that the
verifier checks against a frozen workspace. Static kinds read that workspace;
the three test kinds run an operator-registered local suite against isolated
W0 and W1 copies (see [Local test runners](test-runners.md)). Review expected
values, file paths, test commands and test files before installing packs.
Tasks cannot upload a pack or give themselves additional permissions.

## Quick start

```bash
# from the repository root; validate the nine T42 packs
uv run python -m node.assertion_pack --check quality/fixtures/t42/acceptance/*.json

# machine-readable report (stable for scripts)
uv run python -m node.assertion_pack --check quality/fixtures/t42/acceptance/*.json --json

# list the supported kinds and their required/optional fields
uv run python -m node.assertion_pack --list-kinds
uv run python -m node.assertion_pack --list-kinds --json
```

Exit codes: `0` all checked packs valid; `1` invalid/unreadable pack(s) (or
invalid JSON); `2` argparse usage error. `--check` validates every path given
and reports all errors (it does not stop at the first bad pack). The command
only reads pack files and writes nothing; it does not evaluate assertions and
does not touch a workspace or coordinator.

A minimal custom pack:

```json
{
  "acceptanceId": "AC-MYCHANGE",
  "title": "My change acceptance",
  "description": "Checks the target-produced evidence and protected files.",
  "assertions": [
    {
      "assertionId": "AC-MYCHANGE",
      "kind": "file_exists",
      "path": "src/feature.py"
    },
    {
      "assertionId": "AC-MYCHANGE-CONTENT",
      "kind": "file_contains",
      "path": "src/feature.py",
      "expected": "feature_flag = True"
    },
    {
      "assertionId": "AC-MYCHANGE-SCOPE",
      "kind": "path_scope",
      "expected": ["src/", "docs/"]
    },
    {
      "assertionId": "AC-MYCHANGE-PROTECTED",
      "kind": "no_path_changes",
      "expected": ["config/production.yaml"]
    },
    {
      "assertionId": "AC-MYCHANGE-OBSERVED",
      "kind": "json_equals",
      "path": "evidence/observation.json",
      "parameters": {"pointer": "/expected/featureEnabled"},
      "expected": true
    }
  ]
}
```

`acceptanceId`, `title` and `description` are optional metadata. A pack with
only `{"assertions": [...]}` is valid. **All** top-level and assertion fields
are strict; unknown fields are errors (see §3).

## Strict pack schema

A pack is one UTF-8 JSON object. Top-level fields allowed:

| field | required | type | meaning |
| --- | --- | --- | --- |
| `assertions` | yes | non-empty array of objects | the assertions to evaluate; order is preserved |
| `acceptanceId` | no | safe id (`ACxx`, etc.) | optional authoring metadata; if given, an assertion with that exact `assertionId` is recommended (a warning is emitted otherwise) |
| `title` | no | string | authoring metadata; not evaluated |
| `description` | no | string | authoring metadata; not evaluated |

Unknown top-level fields are rejected. `assertions` must be a non-empty array;
an empty array or non-object entries are rejected. Each assertion is an object
with only these possible fields: `assertionId`, `kind`, `path`, `expected`,
`parameters`. Unknown assertion fields are rejected.

- **`assertionId`** (required, all kinds): string starting with a letter,
  digit or `_`, then letters/digits/`.`, `_`, `:`, `-`, at most 128 chars
  (`AC01`, `AC01-CROSS-TASK-CURSOR`, `AC-MYCHANGE-SCOPE`). IDs must be unique
  within a pack **and** across all packs passed to one `--check` invocation
  (the runner concatenates repeated `--assertion-pack` files, so duplicate IDs
  are an authoring error). Legacy goals without pinned membership require
  exact goal IDs. T42 uses `AC01`…`AC09` as primary IDs and `ACxx-*` for
  sub-assertions. The validator cannot see the goal. It warns when
  a declared `acceptanceId` has no exact matching assertion ID.
- **`kind`** (required, all kinds): one of the 16 kinds below. Unknown kinds
  are rejected with the supported list.
- **`path`**: required for file/`json_equals`/`material_citations`/`markdown_sections` kinds; **not allowed** for
  `path_scope`, `no_path_changes`, `manifest_digest`, `workspace_rev` and the
  three test kinds.
  It must be a repo-relative POSIX path: non-empty, no leading `/`, no
  backslash or Windows drive (`C:/…`), no NUL/control chars, no empty, `.` or
  `..` segments, no leading/trailing whitespace, ≤1024 chars. The verifier
  joins it under the frozen workspace; the validator rejects unsafe paths
  before a pack is bound. Symlinks in the workspace are separately refused by
  the verifier snapshot.
- **`expected`**: required for all kinds except the four fixed-result kinds
  (`file_exists`, `file_absent`, `file_not_modified`, `material_citations`). For those the
  verifier hardcodes the expected result (`true`, `false`, `true`, `true`), so
  supplying `expected` is rejected to avoid a false sense of configuration.
- **`parameters`**: optional for `json_equals` (only `pointer` is allowed;
  a JSON Pointer string — `""` or `"/"` for the document root, otherwise starts
  with `/`, e.g. `/expected/value`; ≤512 chars; no control characters).
  For `path_scope`, an optional boolean `requireChange` rejects an empty diff
  when true. Parameters are required for the three test kinds with `suite` (registered runner name) and
  `scopePaths` (non-empty repo-relative path prefixes used by simple mode to
  match the plan's allowed paths). Other parameter keys are rejected.
- **JSON syntax:** strict RFC-style JSON; invalid UTF-8, non-finite numbers
  (`NaN`, `Infinity`), duplicate object keys and trailing garbage are rejected
  with file/line/column (syntax) or file/field (schema) context.

### Supported kinds (aligned with `DeterministicVerifier`)

`--list-kinds` is the machine-readable source for required/optional fields.
All kinds require `assertionId` and `kind`.

| kind | path | expected | parameters | verifier semantics |
| --- | --- | --- | --- | --- |
| `file_sha256` | required | required `sha256:<64 lowercase hex>` | no | current file exists and SHA-256 equals expected |
| `file_exists` | required | **omit** (fixed true) | no | path exists in the frozen workspace snapshot |
| `file_absent` | required | **omit** (fixed false) | no | path does not exist |
| `file_contains` | required | required non-empty string (≤100 000 chars) | no | current UTF-8 file text contains expected text |
| `file_not_contains` | required | required non-empty string (≤100 000 chars) | no | current UTF-8 file text does not contain expected text |
| `file_not_modified` | required | **omit** (fixed true) | no | path is not in the changed set vs baseline |
| `path_scope` | **not allowed** | required non-empty array of safe path **prefixes** | optional `{requireChange}` | every changed path starts with an allowed literal prefix. `web/` matches `web/…`. Plain `web` also matches `webfoo`. New code starters require a nonempty diff |
| `no_path_changes` | **not allowed** | required non-empty array of safe relative paths | no | protect exact files and all descendants of directories ending in `/` |
| `manifest_digest` | **not allowed** | required `sha256:<64 lowercase hex>` | no | current workspace manifest digest equals expected |
| `workspace_rev` | **not allowed** | required revision token such as `W0`/`W1` | no | current workspace revision equals expected |
| `json_equals` | required | required (any JSON value, including `null`) | optional `{pointer}` | parse target-produced JSON file; value at pointer equals expected; missing assertion path → UNKNOWN, missing target file → FAIL, missing pointer value → FAIL, unreadable/invalid JSON → UNKNOWN |
| `tests_pass` | **not allowed** | required non-empty unique array of test case IDs (`≤512`) | required `{suite, scopePaths}` | run the registered suite on W1; PASS when every expected case is `PASS` |
| `tests_fixed` | **not allowed** | required non-empty unique array of test case IDs (`≤512`) | required `{suite, scopePaths}` | run W0 and W1; PASS when expected cases fail on W0 and pass on W1 |
| `tests_preserve` | **not allowed** | required non-empty unique array of test case IDs (`≤512`) | required `{suite, scopePaths}` | run W0 and W1; PASS when expected cases pass on both sides |
| `material_citations` | required | **omit** (fixed true) | no | file cites every `material:` ref in the task Goal `sourceRefs`, with no unknown `material:` IDs |
| `markdown_sections` | required | required non-empty unique array of section keywords (`1..64`; `\|` separates language alternatives) | no | every expected keyword appears in at least one Markdown heading (`#`..`######`; case-insensitive substring) |

Notes that follow directly from the evaluator:

- `file_exists`/`file_absent`/`file_not_modified` fixed results are not
  configurable; `expected` must be omitted.
- Both lists require safe, nonempty entries. In `no_path_changes`, `tests/`
  covers `tests/unit/tree.py` and leaves `tests-other/` alone.
- `file_contains`/`file_not_contains` stringify nothing in the validator: the
  expected value must already be a non-empty string.
- `json_equals` is the only kind that reads a target-produced evidence file
  (`evidence/t42-observation.json` for T42) via a JSON pointer. The verifier
  does not generate observation values or run the target UI; missing evidence
  is the author/target's setup problem.
- `workspace_rev`/`manifest_digest` values must match the actual frozen
  workspace state (inspect `workspace manager`/snapshot output); do not copy a
  sample digest blindly.
- Test kinds execute only suites configured with the node's `--test-runners`
  file. Without it they evaluate `UNKNOWN` (`TEST_RUNNER_NOT_CONFIGURED`).
  Expected cases are explicit; a missing W1 case fails. If W1 passes but the
  W0 requirement is not established, the result is `UNKNOWN`
  (`BASELINE_NOT_ESTABLISHED`). Test files are overlaid from the baseline
  source (or `testSourceDir`) before both runs, so candidate edits to tests do
  not change the outcome. See [Local test runners](test-runners.md) for the
  config, report formats, limits and remaining gaps.
- `material_citations` compares the literal `material:<16 hex>` IDs in the
  file with the IDs the node receives in the current task Goal `sourceRefs`.
  Missing expected IDs and extra/unknown IDs both fail; a task with no material
  source refs passes only if the file contains no fabricated material IDs.
  Section locators and full snapshot immutability are not checked; see
  [Materials and citations](materials.md).
- `markdown_sections` reads Markdown ATX headings only; a keyword that appears
  only in body text does not satisfy the check. Keywords are substring matches
  after whitespace normalization and lowercasing; `结论|Conclusion` accepts
  either language. Heading level/numbering is not enforced. See
  [ANALYSIS_DOC delivery](analysis-doc.md).

### Error contract

Invalid packs exit nonzero (`1`) and are never silently accepted:

```
ERROR /path/to/pack.json: assertions[0].kind: unsupported kind 'magic'; supported kinds: ...
ERROR /path/to/pack.json:1:18: invalid JSON: Expecting value
ERROR /path/to/pack.json: assertions[0].path: must not contain '..' path segments
ERROR /path/to/pack.json: assertions[0].expected: must be a 'sha256:<64 lowercase hex>' digest ...
```

`--json` returns an object with `ok` (bool), `checked`, `packs[]` (`path`,
`ok`, `assertions`, `acceptanceId`, `errors`, `warnings`), `errors[]` and
`warnings[]`; every issue includes `path` and `message` plus `field` or
`line`/`column` where applicable. Warnings (for example `acceptanceId` with no
exact primary assertion ID) do not change `ok` or exit code. `--check` with
several paths validates all of them and reports per-pack status.

## Binding a pack to a node run (operator-owned)

Packs are **deployment/operator configuration**, not task input and not
writable by a task, reviewer, browser or model. The existing binding is:

```bash
# node host / runner (existing flag; repeat for multiple packs)
uv run python -m node.runner ... \
  --source /path/to/clean/source \
  --assertion-pack quality/fixtures/t42/acceptance/ac01-access.json \
  --assertion-pack quality/fixtures/t42/acceptance/ac02-order.json \
  --test-runners /path/to/test-runners.json \
  ...
```

The node runner loads each pack via `load_assertion_pack`, evaluates the
combined `AssertionSpec` list against the frozen workspace in
`NodeRuntime.verify_and_submit_bundle`. For new goals using this workflow,
workers report `assertionIds` inside their heartbeat catalog. The coordinator
stores each selected group's concrete members with the goal version in
`required_checks_json` (migration 028). Public node listings omit this list.
The verifier must report all pinned members independently. A group name
alone cannot cover missing children. Duplicate result IDs are rejected.
A new heartbeat cannot shrink an existing goal. A revised goal cannot
silently drop members of a retained group. Versioned acceptance contracts
continue to use their own verifier and authorization policy.

Older goals with no snapshot still use exact references. For older workers
the coordinator recognizes the fixed code and analysis starter groups.
Other older catalogs keep exact references until their workers are updated.
Missing checks make the bundle ineligible (`missingAssertionIds`).
For a pinned three-member code starter, migration 029 also saves the
reviewed [requirement plan](test-runners.md#requirement-driven-checks)
on the goal version. The worker binds it to the test member in memory.
The pack cannot supply its own examples, result statuses or command.
A missing or inconsistent independent report cannot satisfy this member
even if the summary says all three checks passed. Older goals keep their
existing membership. Versioned contracts and team approval policy are unchanged.

For T42 the nine packs
(`AC01`–`AC09`, 33 assertions) cover the goal's nine acceptance refs; AC08 is a
file-level subset (route-level `platform_app.py#GET` and
`datastore:business-rows` still need target-specific assertions — see the T42
README). The runner's `--assertion-pack`/`--source` path remains the only
binding; there is no task API, Web upload, pack marketplace or per-task
assertion editor.

Operator trust boundary: validate the pack with this CLI, review its expected
values and anchors, then bind it in deployment configuration. The validator
is a quality aid, **not** a trust/signature boundary; do not let task authors
silently replace an approval team's bound packs. The node's existing
permissions, write guard, verifier and E2 approval requirements are unchanged;
a pack can only make static checks stricter/looser within the operator's
existing verifier contract, never grant permissions, alter approval choice or
skip E2.

`--test-runners` is optional and only needed when a pack uses `tests_pass`,
`tests_fixed` or `tests_preserve`. It points to a trusted node-local JSON file
that registers suite commands, report formats, timeouts and test source paths.
Test files come from the baseline source or an operator-provided local
directory; candidate edits to those test paths are overwritten before both
runs. The runner executes trusted local test code under the node account and
does not sandbox network/filesystem access. See
[Local test runners](test-runners.md).

## Limits

- **Static kinds plus registered local tests.** The original kinds read frozen
  workspace files or target-produced JSON. The three `tests_*` kinds execute
  only an operator-registered local suite in temporary W0/W1 copies; they
  cannot run browsers, fetch URLs, call models or accept a task-supplied
  command. Test code itself runs with the node account's permissions and is
  not sandboxed.
- **No upload/API/Web/CLI install:** packs are operator files bound with
  `--assertion-pack`; no task/Web upload, no remote URL fetch, no new
  endpoint/schema. Test runner definitions are operator files bound with
  `--test-runners`; test files are not uploaded through the Web UI.
- **No signature/version/provenance:** pack hashes/manifests are not signed,
  no pack schema version field or signing chain; this kit does not add one.
  `acceptanceId`/`title`/`description` are optional metadata only.
- **No target evidence generation:** T42's `evidence/t42-observation.json`
  (and other `json_equals` files) must be produced by the target/operator; the
  verifier only compares observed values to expectations; T42 route-level
  and datastore-binding require separate checks (see the [T42 example](../examples/t42-target/README.md)).
- **No runtime enforcement of validator strictness:** `load_assertion_pack`
  still loads packs without this CLI's full strict checks and unknown kinds
  still evaluate `UNKNOWN`. Run
  `node.assertion_pack --check` before binding; this is an authoring gate,
  not a sandbox/authorization layer.
- **No pack-level isolation beyond existing verifier behavior:** `file_*`
  paths are validated repo-relative and the verifier reads only the frozen
  workspace copy; do not put secrets into pack metadata or generated
  evidence, and apply the same review to custom packs as to test code.
