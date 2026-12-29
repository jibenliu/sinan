# T42 acceptance assertion packs

These packs encode T42 business acceptance checks as deterministic
`AssertionSpec` records that the node verifier can evaluate against a frozen
workspace.

## Encoded in phase 1

All nine T42 acceptance refs have an assertion package. Each package includes
an assertion whose id is exactly the acceptance ref (`AC01` … `AC09`) so E2's
required-ref coverage check can match it; sub-assertions use `ACxx-*` ids.

- `ac01-access.json` — authorized/unauthorized task visibility and
  cross-task cursor rejection.
- `ac02-order.json` — execution and audit ordering.
- `ac03-calls.json` — call/result association, orphans and pending calls.
- `ac04-filter.json` — failed events, approval-only audit projection and
  tasks without approval metadata.
- `ac05-pagination.json` — fixed-snapshot pages and refresh visibility.
- `ac06-old-data.json` — empty/unknown values and preserved relative numbers.
- `ac07-read-only.json` — unchanged data/schema and zero write requests.
- `ac08-scope.json` — file-level subset of allowed and protected paths.
- `ac09-delivery.json` — regression, narrow-screen, navigation and filter
  usability.

AC01–AC07 and AC09 consume the target's `evidence/t42-observation.json`; AC08
reads the frozen workspace directly. The observation file is a target-side
evidence artifact. The target must emit:

`expected.executionOrder`, `expected.auditOrder`, `expected.failed`,
`expected.approvalAuditOrder`, `expected.noApprovalTasks`,
`expected.authorizedTaskIds`, `expected.unauthorizedTaskIds`,
`expected.crossTaskCursorRejected`, `expected.crossTaskLeak`,
`expected.callAssociations`, `expected.orphanResultCount`,
`expected.pendingCallCount`, `expected.page1` … `expected.page4`,
`expected.snapshotWithoutNewEvent`, `expected.refreshedIncludesNewEvent`,
`expected.emptyTaskState`, `expected.unknownTimeLabel`,
`expected.unknownToolLabel`, `expected.preservesRelativeNumbers`,
`expected.readOnlyUnchanged`, `expected.writeRequestCount`,
`expected.tableSchemaUnchanged`, `expected.regressionFailures`,
`expected.narrowScreenUsable`, `expected.detailNavigationUsable` and
`expected.filterAndEmptyStateUsable`.

The verifier only compares observed values to the golden expectations; it does
not generate them or run the target UI.

The T42 goal binds `platform_app.py#GET` at route level and
`datastore:business-rows`; both need target-specific assertions that this
phase-1 pack does not claim.

## Running the target

The [T42 example](../../../../examples/t42-target/) generates observations
from the target UI and its regression suite. The node tests use a synthetic
observation to exercise the assertion packs in isolation.

## Authoring and validation

The nine packs here are validated by the strict authoring CLI (Stage 20A):

```bash
uv run python -m node.assertion_pack --check quality/fixtures/t42/acceptance/*.json
uv run python -m node.assertion_pack --list-kinds
```

The CLI checks the pack schema, supported kinds, field/parameter types,
repo-relative path safety, `sha256:` values and duplicate assertion IDs
without changing the evaluator. See the full schema and authoring guidance in
[Assertion pack guide](../../../../docs/assertion-packs.md).
`--assertion-pack` binding stays operator/deployment configuration; there is
no task/Web/API pack upload, signing or version field in v0.
