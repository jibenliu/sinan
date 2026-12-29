# ANALYSIS_DOC delivery: technical analysis as Markdown

Simple mode has an explicit **technical analysis only** delivery type. It is
for tasks whose only output is an analysis document; source code, tests and
configuration must not be modified.

The behaviour is driven by the versioned `analysis-doc@v1` DeliveryProfile in
[contracts/delivery_profiles/v1.json](../contracts/delivery_profiles/v1.json);
see [Versioned delivery profiles](delivery-profiles.md) for the field schema,
project overrides and the shared CheckRegistry. The fixed i18n directive and
`docs/analysis.md` remain as a safe fallback if the web profile endpoint is
unavailable.

## What the wizard changes

When **只做技术方案分析（写 Markdown）** is selected:

1. **Output path** (`#wizardSimpleAnalysisPath`): the default comes from the
   profile's `defaultOutputPath` (`docs/analysis.md`). It must match the
   profile's anchored `outputPattern` — a repo-relative `.md` path with at
   least one directory (for example `docs/analysis.md` or
   `reports/design/analysis.md`). Invalid paths block the draft with
   `wizardSimpleAnalysisPathInvalid`.
2. **Goal write boundary**: `applyDelivery` replaces the Goal with a single
   ALLOW clause for that exact file: `objectRef: "path:<output>"` (no trailing
   slash = one exact file), empty deny, and no pre-selected acceptance refs.
   Its `sourceRef` is the profile provenance token
   `delivery-profile:analysis-doc@v1` (the legacy
   `requirement#analysis-doc-profile` suffix is no longer written; see legacy
   compatibility in [delivery-profiles.md](delivery-profiles.md)). The guard
   evidence records `writableFiles: ["<output>"]`; other paths are denied by
   normal host policy.
3. **Instruction**: the user's original requirement is kept, followed by the
   profile's localized `instructionTemplate` rendered with `{path}` and
   `{sections}`:
   - required Markdown section coverage from `requiredSections`:
     `结论/Conclusion`, `目标/Scope`, `设计/Design`, `测试/Test`,
     `历史/History`, `风险/Risk`, `参考/Reference`;
   - the localized `citationPolicy` sentence: cite every provided material ID
     and do not invent IDs.
   Optional reference-material excerpts are appended within the profile's
   `materialPolicy` limits (`promptBudgetChars` 7400, `instructionMaxChars`
   8000, `excerptMaxChars` 500, `appendixLimitChars` 7400).
4. **Materials**: resolved material IDs/digests/sources are persisted in Goal
   `sourceRefs`; excerpts are added to the instruction within `materialPolicy`
   (`maxMaterials` 8). See [materials.md](materials.md).
5. **Acceptance**. Simple mode selects checks from the chosen online worker.
   The output file must have existence, citation and Markdown section checks
   plus a scope check covering the file. Any additional profile defaults must
   also match. A valid filename alone does not suffice. For example, the demo
   pack cannot verify `docs/plan.md` even though its directory guard covers it.
   Restore `docs/analysis.md` or register matching checks and refresh the worker.
   The browser blocks partial selections and workers with untyped catalogs.
   The coordinator rechecks the four base kinds on catalog-backed task creation.
   Legacy API clients targeting workers without a catalog retain the prior path.

## Demo acceptance template

The demo pack ([ac01.json](../examples/demo/ac01.json)) includes four checks
for the analysis profile. They correspond to the kinds listed in the profile's
`defaultAcceptanceChecks` and are selected automatically because their paths
match `docs/analysis.md` / `docs/`:

| check | kind | what it proves |
| --- | --- | --- |
| `AC03` | `file_exists` | `docs/analysis.md` exists in W1 |
| `AC04` | `path_scope` | every changed path is under `docs/` |
| `AC05` | `material_citations` | every Goal `material:` ref is cited and no unknown `material:` ID appears |
| `AC06` | `markdown_sections` | Markdown headings cover the required section keywords |

`AC05` and `AC06` are operator-pack assertions; a project can use its own
pack with different expected keywords or checks. `profile.defaultAcceptanceChecks`
is metadata validated against the CheckRegistry (`node/core/application/check_registry.py`)
and does not generate assertions itself. `markdown_sections` accepts
`|`-separated language alternatives in each expected entry, so the demo works
with Chinese or English headings:

```json
{
  "assertionId": "AC06",
  "kind": "markdown_sections",
  "path": "docs/analysis.md",
  "expected": [
    "结论|Conclusion",
    "目标|Scope",
    "设计|Design",
    "测试|Test",
    "历史|History",
    "风险|Risk",
    "参考|Reference"
  ]
}
```

The check only reads ATX headings (`#`..`######`), matches case-insensitively
after whitespace normalization, and fails when a keyword occurs only in body
text. Heading numbering and level are not enforced.

## Suggested document structure

The directive asks for heading coverage, not a fixed template; a typical
document contains:

```markdown
# <analysis title>

## 结论/Conclusion
## 目标与范围/Scope
## 设计/Design
## 测试/Tests
## 历史与兼容/History
## 风险/Risks
## 参考资料/References
```

The generated document is reviewed by a human. The automatic checks prove
existence, write scope, material-ID citation and heading coverage; they do not
prove technical correctness or that each claim is supported by the cited
excerpt. After the task is accepted, the node runner mirrors the generated
Markdown to `--output-dir` (demo default `.artifacts/output/<task-id>/docs/analysis.md`,
with `latest`/`latest.json`); see [accepted outputs](outputs.md). Profiles
created by the Host for an analysis draft also set
`outputPolicy.applyToSource: true`, so the accepted `docs/analysis.md` is
applied to the project directory as well. A local edit made after the task
started makes that apply fail closed.

## Limits

- **Profile scope.** The wizard supplies the directive. The coordinator
  checks selected base kinds against a worker's catalog on analysis creation.
  It cannot prove the content or enforce a natural-language instruction.
- **Markdown only.** The profile's `outputPattern` requires a repo-relative
  `.md` path with at least one directory; other documentation formats are not
  handled by this profile.
- **Keyword-level template.** The section check is a heading-keyword match, not
  a schema for section content, length, ordering, numbering or tables.
- **File-level citations.** `material_citations` checks literal material IDs;
  it does not verify that a specific paragraph cites a specific excerpt, nor
  does it store full immutable snapshots. See
  [materials.md](materials.md#limits-and-remaining-gaps).
- **Profile-driven template, no UI editor.** The directive, default path,
  sections, citation policy and material limits live in the versioned shared
  contract (with optional node-local project profile overrides); there is no
  per-project template upload or UI editor. If the web endpoint cannot load the
  profile, the fixed i18n directive and `docs/analysis.md` fallback apply.
- **Excerpt budget.** Materials and directive share the profile's
  `promptBudgetChars`/`instructionMaxChars` budget (7400/8000 by default); long
  materials are truncated in the instruction even though their IDs/digests
  remain in `sourceRefs`.
- **Excluded source is not analyzed.** An analysis profile may set
  `workspace.exclude` and `workspace.symlinkPolicy`. The unconfigured-project
  draft uses both: common dependency/build/cache directory names are not
  copied, and symlinks are skipped. Excluded files cannot be read, cited or
  modified by the task. This keeps large historical repositories usable
  without deleting local artifacts; use a custom profile if the analysis needs
  additional source. `docs/analysis.md` does not need to exist before the
  task; the task creates it in the isolated copy. See
  [Starting with a document draft](projects.md#starting-with-a-document-draft).
