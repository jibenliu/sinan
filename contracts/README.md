# Sinan shared contracts

These schemas define the messages exchanged by the coordinator, clients and nodes.

## Contents

- `events/v1/envelope.schema.json` — event envelope; `streamId + seq` is
  source-local ordering and must not be confused with task/goal/epoch.
- `events/v1/action.schema.json` — tool-call/action record; result status and
  actual effect are separate.
- `evidence/v1/bundle.schema.json` — frozen evidence bundle and assertion
  results.
- `context/v1/manifest.schema.json` — context assembly manifest; P0 terms must
  be present (`p0Digest`).
- `policy/v1/goal.schema.json` — source-preserving goal clauses and permission
  boundaries.
- `policy/v1/workflow.schema.json` — versioned SOP graph.
- `api/v1/openapi.yaml` — coordinator endpoint inventory (P/Q/D/E/A operations
  plus PR1–PR4 project registry/Host binding operations).
- `harness/v1/` — capability manifest schema loaded by the node.
- `sop/v1/` — workflow definitions loaded by the coordinator and the schema used by contract tests.
- [`acceptance/v1/`](acceptance/v1/README.md) — offline examples for a
  confirmed goal and independently versioned verification methods. Replay with
  `uv run --frozen python -m quality.contracts.acceptance`. The examples are
  offline and add no HTTP operations.

The v1 schemas reject unknown properties. A new field requires a deliberate
schema version bump, not an implicit shape change.

## T42 test data

The [golden files](../quality/fixtures/t42/goldens/) cover the 32-step sequence,
message examples, workflow, timeline order and conflict cases. The
[assertion packs](../quality/fixtures/t42/acceptance/) cover AC01–AC09.
AC08 checks workspace scope. The other eight use observations from the
[T42 example](../examples/t42-target/).

## Validate

From the repository root:

```bash
uv sync
uv run python -m unittest quality.contracts.test_contracts
```

The tests validate the T42 fixtures against their schemas, check that all 32
sequence steps are mapped, and check the OpenAPI operation inventory and
idempotency/conflict coverage.
