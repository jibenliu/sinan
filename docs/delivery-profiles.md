# Versioned delivery profiles

Delivery profiles replace the hard-coded `ANALYSIS_DOC` special case with a
versioned, data-driven contract shared by the node planner, the deterministic
check registry and the web wizard.

- **Shared data:** [contracts/delivery_profiles/v1.json](../contracts/delivery_profiles/v1.json)
- **Node loader / project overrides:** [node/delivery_profiles/__init__.py](../node/delivery_profiles/__init__.py)
- **Check registry:** [node/core/application/check_registry.py](../node/core/application/check_registry.py)
- **Planner resolution:** [node/workspace/planner.py](../node/workspace/planner.py)
- **Web route:** `GET /api/v1/delivery-profiles` in [clients/web/server/__init__.py](../clients/web/server/__init__.py)
- **Wizard rendering:** [clients/web/console/wizard/simple.js](../clients/web/console/wizard/simple.js)

The analysis delivery behaviour is described in
[ANALYSIS_DOC delivery](analysis-doc.md); material snapshots and citation checks
are covered by [materials.md](materials.md).

## Built-in profiles

| ref | deliveryType | default output | section/citation policy |
| --- | --- | --- | --- |
| `code@v1` | `code` | none | no required sections; citation policy `none` |
| `analysis-doc@v1` | `analysis` | `docs/analysis.md` | Markdown headings for the seven required sections; every provided `material:` id must be cited |

A profile reference is `id@v<version>` (`code@v1`, `analysis-doc@v1`). Lookups
accept `id`, `id@v<version>` or `id@<version>`; for example `analysis-doc`,
`analysis-doc@v1` and `analysis-doc@1` resolve to the same built-in profile.

## Profile fields

Every profile is a JSON object with exactly these fields:

| field | type | meaning |
| --- | --- | --- |
| `id` | string | lowercase identifier (`code`, `analysis-doc`); identity field, not overridable |
| `version` | string | e.g. `"1"`; identity field, not overridable; ref is `id@v<version>` |
| `deliveryType` | `code` \| `analysis` | execution delivery type sent as task `deliveryType`; identity field |
| `defaultOutputPath` | path or null | required for analysis profiles; repo-relative path (for example `docs/analysis.md`); must be null for code profiles |
| `outputPattern` | anchored regex string or null | required for analysis profiles; `^...$` regex validated in Python and compiled by the browser to validate the user-entered output path; must be null for code profiles |
| `allowedWriteScopes` | path prefixes array | default write scope; analysis profiles require a non-empty list covering `defaultOutputPath` |
| `instructionTemplate` | `{"en": "...", "zh": "..."}` | localized analysis directive; supports `{path}` and `{sections}` placeholders only; analysis profiles require non-empty text containing both placeholders |
| `requiredSections` | string array | section keywords for `markdown_sections`; entries may use `|` language alternatives (`结论\|Conclusion`); 1..64 non-empty unique items for analysis profiles |
| `citationPolicy` | object | `mode` (`none`/`required`), `materialIdPattern` (regex matching material ids), `instruction` (localized citation sentence); analysis requires `required`, code requires `none` |
| `defaultAcceptanceChecks` | string array | assertion **kinds** expected for the profile's default acceptance pack (for example `file_exists`, `path_scope`, `material_citations`, `markdown_sections`); each must be a registered CheckRegistry kind |
| `materialPolicy` | object | wizard prompt limits: `attachResolvedMaterials` (bool), `maxMaterials` (1..32), `promptBudgetChars` (128..8000, default 7400), `instructionMaxChars` (256..8000, default 8000), `excerptMaxChars` (0..4000, default 500), `appendixLimitChars` (0..8000, default 7400) |
| `legacySourceRefSuffix` | string or null | backward-compatibility token (`#analysis-doc-profile` for `analysis-doc@v1`); planner legacy detection reads this list from the registry instead of hardcoding it |

The shared contract top level is strict too: only `schemaVersion` (`"1"`) and
`profiles` (1..32 profiles with unique `id@v<version>` refs) are allowed.

### Instruction rendering

Python (`DeliveryProfile.instruction(locale, path=...)`) and the browser
(`renderDeliveryDirective`) render the same text:

1. pick `instructionTemplate[locale]` (`zh*` → `zh`, otherwise `en`);
2. replace `{path}` with the chosen output path (default `defaultOutputPath`);
3. replace `{sections}` with the `requiredSections` entries, converting `|` to
   `/` (for example `结论/Conclusion`) and joining with `、` for `zh` or `, ` for
   `en`;
4. when `citationPolicy.mode` is `required`, append the localized citation
   sentence unless the template already contains it.

## Project profile selection and overrides

A node project profile ([workspace-sessions.md](workspace-sessions.md)) can
select or override safe fields through its `deliveryProfiles` mapping:

```json
{
  "schemaVersion": "1",
  "projectId": "P7",
  "deliveryProfiles": {
    "analysis-doc": {
      "version": "1",
      "defaultOutputPath": "reports/design.md",
      "allowedWriteScopes": ["reports/"],
      "requiredSections": ["风险|Risk", "参考|Reference"],
      "instructionTemplate": {
        "en": "Write {sections} at {path}.",
        "zh": "写入 {path}，覆盖 {sections}。"
      },
      "citationPolicy": {"instruction": {"en": "Cite every supplied source."}},
      "materialPolicy": {"maxMaterials": 4}
    }
  }
}
```

- `version` optionally pins the expected built-in version; a mismatch is
  rejected. It cannot change the version.
- `enabled` (default `true`) selects the profile; `false` removes it from the
  resolved catalog. `code` cannot be disabled.
- Safe fields (`defaultOutputPath`, `outputPattern`, `allowedWriteScopes`,
  `instructionTemplate`, `requiredSections`, `citationPolicy`,
  `defaultAcceptanceChecks`, `materialPolicy`) replace or merge into the
  built-in values. `instructionTemplate`, `citationPolicy` and `materialPolicy`
  merge key-wise; partial nested overrides such as
  `{"citationPolicy": {"instruction": {"en": "..."}}}` keep the remaining
  built-in fields.
- Identity/routing fields (`id`, `version`, `deliveryType`,
  `legacySourceRefSuffix`) and unknown fields are rejected. Unsafe paths,
  unanchored/invalid regexes, an output path not matching the pattern, a path
  not covered by `allowedWriteScopes`, unknown check kinds and out-of-range
  material limits all fail closed with `DeliveryProfileError`.

Resolve the project catalog with:

```python
from node.delivery_profiles import resolve_project_delivery_profiles

catalog = resolve_project_delivery_profiles("project-profile.json")
analysis = catalog.require("analysis-doc")
```

`resolve_project_delivery_profiles` accepts a project profile path, a loaded
`ProjectProfile` object or a raw `deliveryProfiles` mapping. The project
profile itself is validated by `load_project_profile` first. Project overrides
are node-local: they are not sent to the coordinator and are not served by the
web endpoint.

## Planner resolution and legacy tasks

`node.workspace.planner.task_delivery_type(task, catalog=None)` resolves the
delivery type in this order:

1. explicit task `deliveryType` (`code` or `analysis`);
2. explicit profile id convention on the task or Goal: `deliveryProfileId`,
   `deliveryProfile` or `deliveryProfileRef` (`analysis-doc`,
   `analysis-doc@v1`, …);
3. legacy tasks whose Goal `allow[].sourceRef` ends with a
   `legacySourceRefSuffix` read from the DeliveryProfile registry;
4. otherwise `code`.

Unknown or disabled explicit profile ids are ignored and fall through. Pass
`catalog=resolve_project_delivery_profiles(...)` to let a project profile's
selection/overrides drive resolution; `node.runner --project-profile` resolves
this catalog at startup and passes it through to its workspace provider, while
default planning uses the built-in catalog.

**Legacy compatibility:** tasks created before profiles carry a Goal ALLOW
clause with `sourceRef: "requirement#analysis-doc-profile"`. The planner still
detects `analysis` because `analysis-doc@v1` declares
`legacySourceRefSuffix: "#analysis-doc-profile"` in the shared contract; no
migration is required. New tasks always send `deliveryType` explicitly and the
wizard no longer writes that magic suffix.

**New sourceRef convention:** `applyDelivery` writes
`delivery-profile:<id>@v<version>` (for example
`delivery-profile:analysis-doc@v1`) on the analysis allow clause and as the
provenance `sourceRefs` entry when no material refs exist. Material sourceRefs
are merged as before (see [materials.md](materials.md)).

## Web loading, caching and fallback

1. `GET /api/v1/delivery-profiles` is served **locally** by
   `clients/web/server/` (never proxied to the coordinator) and returns the
   shared JSON document with `Cache-Control: no-store`. Only `GET` is allowed;
   other methods get `405 METHOD_NOT_ALLOWED` with `Allow: GET`. The route is
   also present in the trusted-mode `_api_path_allowed` allowlist.
2. The browser loads the endpoint once when simple mode renders, validates and
   indexes profiles by `deliveryType`, and caches the result for the wizard
   instance.
3. The analysis output path default and validation come from
   `defaultOutputPath`/`outputPattern`; the directive and citation constraint
   come from `instructionTemplate`/`requiredSections`/`citationPolicy`; prompt
   and material limits come from `materialPolicy`.
4. If the request fails (network error, 403 from an edge allowlist, 503 when the
   catalog is missing or invalid) or the payload fails validation, the wizard
   falls back safely to `docs/analysis.md`, the existing repo-relative
   `.md` path rule, the current material limits and the fixed i18n analysis
   directive (`wizardSimpleAnalysisDirective`). Simple mode remains usable;
   `deliveryType` is still sent in `executionMeta`.
5. The node loader has an equivalent safety net: if
   `contracts/delivery_profiles/v1.json` is absent (for example an image that
   only copies `node/`), it uses an embedded copy of the same v1 data; the test
   suite asserts that copy stays identical to the shared file. If the file
   exists but is invalid, loading fails closed.

**Deployment note:** the web and node images copy `contracts/delivery_profiles/`
to `/app/contracts/delivery_profiles/`, and the Caddy `public_api_read`
allowlist exposes `GET /api/v1/delivery-profiles` so the browser can reach the
web server in trusted deployments. Keep those three deployment files in sync if
the shared contract path or route changes; the browser fallback and node
embedded copy remain as defense in depth.

## Relationship to assertion packs, CheckRegistry and ACCEPTANCE_V1

- `node/core/application/check_registry.py` is the single registry of
  deterministic assertion kinds (`file_*`, `path_scope`, `no_path_changes`,
  `manifest_digest`, `workspace_rev`, `json_equals`, `markdown_sections`,
  `material_citations`, `tests_pass`, `tests_fixed`, `tests_preserve`).
  `DeterministicVerifier` dispatches every assertion through it, preserving the
  previous status/expected/actual payloads and evidence structure. Unknown
  kinds still return `UNKNOWN` with `unsupported assertion kind: <kind>`.
- `defaultAcceptanceChecks` in a DeliveryProfile lists the assertion **kinds**
  a profile expects for its default acceptance pack; the node loader validates
  them against `CheckRegistry.supported_kinds()`. Profiles do not create
  assertions: the actual checks still come from operator assertion packs
  (`--assertion-pack`, validated by `python -m node.assertion_pack --check`; see
  [assertion-packs.md](assertion-packs.md)), and the demo pack binds concrete
  IDs such as `AC03`–`AC06` to the analysis profile.
- Local test kinds are registered in the same registry and delegate to
  `node.test_runs.TestSuiteRunner` (see [test-runners.md](test-runners.md)).
- **ACCEPTANCE_V1 probe boundary:** browser probes in
  `node/verification/probes` keep their own runner, comparator and evidence
  pipeline; they are not rewritten as deterministic kinds. The registry
  documents the adapter boundary with `probe_check_to_result(probe)`, which
  projects one `run_probes` check row onto the same
  `(status, expected, actual)` tuple so a future adapter can surface probe
  evidence through the registry. Probe evidence can also be persisted as
  target evidence and checked with `json_equals`/`file_*` assertions today.
- To add a deterministic check kind: register an evaluator in
  `check_registry.py` with metadata, keep `node/assertion_pack.py`'s `KINDS`
  metadata aligned (a test asserts they match), and cover both the registry and
  verifier behaviour in `node/tests/test_check_registry.py`.

## Extending delivery

### New profile variant for an existing delivery type

1. Add a profile object with a new `id`/`version` (and unique `id@v<version>`
   ref) to `contracts/delivery_profiles/v1.json`; keep identity/routing fields
   consistent with the `deliveryType`.
2. Ensure its `outputPattern` is anchored and its `defaultOutputPath` matches
   and is covered by `allowedWriteScopes`; supply localized templates with
   `{path}`/`{sections}` for analysis profiles.
3. Add or update tests in `node/tests/test_delivery_profiles.py` and the shared
   JSON checks in `clients/web/tests/wizard_behavior.mjs` /
   `clients/web/tests/test_goal_draft.py`.
4. To let a project select/override it, reference its `id` in the project
   profile's `deliveryProfiles` mapping; resolve the catalog with
   `resolve_project_delivery_profiles` and pass it to planner/consumer code.

### Brand-new `deliveryType`

A new profile for an existing `code`/`analysis` delivery type works without
code changes. A **new** `deliveryType` value is still an execution contract:
profiles alone do not grant it. It needs, at minimum:

1. coordinator acceptance of the new `deliveryType` in
   `services/coordinator/operations/creation.py` (currently `code`/`analysis`)
   and its workspace/session validation;
2. planner policy for the new type in `node/workspace/planner.py` and any node
   runner handling of the delivery output;
3. web wizard option labels/handling and i18n for the new type (the wizard
   currently offers code/analysis and sends `deliveryType` in `executionMeta`);
4. notification/evidence/export behaviour where the delivery type changes what
   is expected;
5. tests and docs (this file, [analysis-doc.md](analysis-doc.md),
   [workspace-sessions.md](workspace-sessions.md), [outputs.md](outputs.md)).

## Verification

```bash
uv run python -m unittest \
  node.tests.test_delivery_profiles node.tests.test_check_registry \
  node.tests.test_verifier node.tests.test_assertion_pack \
  node.tests.test_markdown_sections node.tests.test_material_citations \
  node.tests.test_test_runs node.tests.test_workspace_sessions \
  node.tests.test_project_profile
node --check clients/web/console/wizard/simple.js
node --check clients/web/console/core/i18n.js
node clients/web/tests/wizard_behavior.mjs
uv run python -m unittest clients.web.tests.test_goal_draft
```

## Limits

- The web endpoint serves the built-in shared catalog only; node-local project
  overrides are not visible to the browser unless a project-specific endpoint
  is added later.
- Validation is intentionally strict and structural; a profile cannot grant
  extra write permissions or bypass the operator assertion pack / verifier.
- `defaultAcceptanceChecks` is metadata for pack authors and validation, not an
  assertion generator.
- The browser caches the catalog per wizard instance and does not retry a failed
  load; reopening the wizard or reloading the page retries.
- No profile editor or upload exists in the web UI; changes are made in the
  versioned contract (or a node project profile) and reviewed like code.
