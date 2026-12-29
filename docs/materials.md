# Materials, Goal source references and citation checks

Simple mode can attach up to eight public URLs and repository-local files as
reference material for a task draft. This page describes what is resolved,
what is persisted with the task, how citations are checked, and what is still
not supported.

## Resolve materials

Before asking an agent to draft a plan, the wizard sends links and local
paths to [`POST /api/v1/materials/resolve`](../clients/web/server/local_routes.py).
A request for two files in the selected project and a public URL looks like this.

```json
{
  "projectId": "Notes",
  "links": ["https://example.com/spec"],
  "paths": ["docs/spec.md", "tests/test_refund.py"]
}
```

### How the Web server chooses a project

With a local Host bridge, requests containing file paths require the selected
`projectId`. The Web server looks up that project's registered `sourcePath`
through the authenticated Host Admin `GET /v1/projects/{projectId}` endpoint
on every request. For example, `README.md` resolves inside the Notes project
above. The browser cannot supply a root directory. The response keeps the
relative path as `source`.

- Use `Content-Type: application/json` and the Web server's own origin. The
  [bridge](../clients/web/host_bridge.py) requires a loopback client unless
  `AC_WEB_HOST_BRIDGE_ALLOW_REMOTE_CLIENT=1`. Only a loopback Host can supply
  paths for the Web server to open, even when remote Host management is enabled.
- In `trusted-header` mode, enable both `AC_WEB_MATERIALS=1` and
  `AC_WEB_HOST_BRIDGE_ALLOW_TRUSTED=1`. The authenticating proxy must inject
  an identity and a project claim covering the selected ID. Missing identity
  returns 401, malformed claims return 400, and missing or unrelated project
  claims return 403.
- In standalone `dev` mode without a Host bridge, configure a single root via
  `AC_WEB_MATERIALS_REPO_ROOT` or `materials_repo_root=` on the Web server.
  This fixed root applies to all standalone requests. A configured bridge
  always takes precedence, including when it is disabled or unreachable.
  There is no implicit Sinan repository root.
- Requests containing only URLs can omit `projectId` and skip Host lookup.
  In a mixed request the server checks project access before fetching URLs
  or writing snapshots.

Missing or invalid project IDs return 422 for Host-backed paths. A removed
project returns 404. An unavailable directory or changed root symlink returns
409. An unavailable bridge or missing standalone root returns 503. These
errors stop the whole request.

### Material results

The [resolver](../clients/web/materials.py) accepts up to eight items in total
and returns `{materials, errors}`. Here is an example of a resolved URL.

```json
{
  "id": "material:25ddf2c883e0d195",
  "kind": "url",
  "source": "https://example.com/",
  "title": "Example Domain",
  "digest": "sha256:25ddf2c883e0d195...",
  "chars": 156,
  "excerpt": "This domain is for use in documentation examples..."
}
```

- `id` is `material:` plus the first 16 hex characters of the SHA-256 digest of
  the raw source bytes.
- `digest` covers the raw bytes; `chars` covers the extracted text; `excerpt`
  is at most 1200 characters and `title` at most 160 characters.
- URL sources: `http(s)` only, no URL credentials, resolved DNS must not be
  loopback/private/link-local/multicast/reserved/unspecified, the final URL
  after redirects is rechecked, timeout 10 s, body at most 512 KiB. HTML is
  reduced to title + text (script/style removed); accepted content is text,
  HTML, JSON or XML. Binary content (NUL bytes) is rejected.
- Repository-path sources: repo-relative POSIX paths only; absolute paths,
  `..`, backslashes, control characters, escapes outside the repository and
  binary/large files are rejected. Symlinks are resolved before the repository
  containment check.
- A missing file or a path that escapes the selected root produces a per-item
  error. Any per-item error blocks drafting and appears in
  `#wizardSimpleMaterialsStatus`. The endpoint writes only to the optional
  snapshot store described below.
- The resolver is enabled by default in `dev` identity mode and disabled in
  `trusted-header` mode unless `AC_WEB_MATERIALS=1`.

## What reaches the task

When the user generates a draft and starts the task in simple mode:

1. Material excerpts are passed to the goal-draft prompt inside an explicit
   untrusted `<<<REFERENCE_MATERIALS` block (≤900 characters per excerpt,
   ≤4000 total).
2. For code-change delivery, the material appendix is added to the goal
   instruction text (bounded to 8000 characters).
3. For technical-analysis delivery, the requirement is rewritten to the user's
   original requirement + the analysis-only directive + material appendix.
4. `applyDelivery` adds a Goal `sourceRefs` entry per resolved material:

   ```json
   {"ref": "material:25ddf2c883e0d195",
    "locator": "sha256:25ddf2c883e0d195... https://example.com/"}
   ```

   Existing requirement source refs are kept and duplicates are not added.
   `locator` is truncated to the Goal reference limit (256 characters).
5. The Goal (`instructionRef`, `allow`, `sourceRefs`) is frozen with the task.
   The node's P0 context includes `Source refs: ...` alongside the instruction,
   so the executing agent receives the persisted material IDs, digests and
   sources.

**This is not a full immutable snapshot store.** The task keeps the bounded
text excerpt inside the instruction and the ID/digest/source in Goal
`sourceRefs`. The raw source file or response body is not stored as a separate
content-addressed object, is not re-fetched or hash-checked at verification
time, and is not exposed to the independent `ACCEPTANCE_V1` verifier.

## Immutable snapshot store (optional, local)

`node/materials.py` provides a content-addressed `MaterialStore` for hosts
that want to retain the full snapshot rather than only an excerpt:

- `MaterialStore(root).put(raw=..., text=..., locator=..., kind=..., title=...,
  media_type=..., role=...)` stores one bounded JSON file
  `<root>/<material-id-hex>.json` containing the raw bytes (base64), extracted
  text, excerpt, digest, source locator, title and role.
- IDs use the same `material:<digest[:16]>` convention as the web resolver,
  and the digest is the SHA-256 of the raw bytes, so a resolved material and a
  stored snapshot refer to the same content.
- Roles are `spec`, `reference`, `test-data` and `counterexample`; the default
  is `reference`. A `MaterialRef(id, digest, locator, role, title)` serializes
  to the existing Goal `sourceRefs` shape (`{ref, locator}`); the locator
  begins with the full digest so a later verifier can recompute and compare it.
- `MaterialStore.get(...)` re-hashes the stored raw bytes on every read and
  refuses a file whose content, id or excerpt no longer matches. Tampering is
  therefore detected rather than silently accepted.
- `verify_goal_materials(goal, store)` checks every `material:` sourceRef in a
  Goal; it reports missing snapshots, malformed locators and digest mismatches.

The store performs no network fetching and writes only when `put` is called
with an explicit store directory. Operator CLI:

```bash
uv run python -m node.materials --store .artifacts/materials --list
uv run python -m node.materials --store .artifacts/materials --show material:0123456789abcdef
uv run python -m node.materials --store .artifacts/materials --verify
uv run python -m node.materials --store .artifacts/materials --verify-goal goal.json
```

The simple-mode web resolver writes snapshots only when the web server is
started with an explicit store directory: set `AC_WEB_MATERIAL_STORE=DIR` (or
pass `materials_store_dir=` to `WebClientServer`). Resolved items then include
`role` and `stored: true`; a store failure is reported as a per-item
`STORE_FAILED` error, and an explicitly configured but unavailable store makes
`POST /api/v1/materials/resolve` return `503 MATERIALS_STORE_UNAVAILABLE`.
Without the setting nothing is written, preserving the dev-only no-write
default. The task's existing sourceRefs are compatible with
`resolve_source_ref` and `python -m node.materials --verify-goal`.

## Citation checks

The `material_citations` assertion kind closes the reference loop for generated
or current files:

```json
{
  "assertionId": "AC05",
  "kind": "material_citations",
  "path": "docs/analysis.md"
}
```

At verification time the node extracts `material:` refs from the current task
Goal `sourceRefs` and reads the named file:

- every Goal material ID must appear literally in the file;
- any additional `material:<16 hex>` ID in the file is reported as `unknown`
  and fails;
- a missing file fails;
- if the task has no material source refs, the check passes only when the file
  contains no fabricated material IDs.

The assertion `actual` value records `materialRefs`, `cited`, `missing` and
`unknown`. IDs are checked as literal reference tokens, not against section
anchors or quote ranges. `docs/assertion-packs.md` documents the strict pack
schema; [test-runners.md](test-runners.md) covers local test files.

The demo pack includes `AC05 material_citations docs/analysis.md` and
`AC06 markdown_sections docs/analysis.md`. In technical-analysis delivery the
simple wizard auto-selects `AC03` (file exists), `AC04` (changes stay in
`docs/`), `AC05` (cites the task's materials) and `AC06` (required Markdown
sections); see [ANALYSIS_DOC delivery](analysis-doc.md).

## Limits and remaining gaps

- **Bounded excerpt by default; snapshot store is opt-in.** The web flow still
  sends only an excerpt plus ID/digest/source in the instruction and Goal
  `sourceRefs` unless `AC_WEB_MATERIAL_STORE` is configured; the local
  `MaterialStore` can then persist raw bytes and text for digest verification.
  `material_citations` still checks IDs, not snapshot existence, and the node
  runner does not yet require or re-verify a material store before a turn.
- **Citation granularity is file-level.** The check verifies material IDs
  appear in the file, not that a specific claim is supported by a specific
  excerpt, section or page.
- **Roles are declared but not yet enforced in the task flow.** The snapshot
  store/ref supports `spec`, `reference`, `test-data` and `counterexample`
  roles, but the Goal schema currently only persists `{ref, locator}` and
  there is no precedence or conflict-question handling yet.
- **Remote fetch is a dev helper.** Public-address filtering, URL validation,
  size/time limits and redirect rechecks are implemented, but there is no
  operator domain allowlist, authenticated fetch, DNS pinning, or production
  egress policy. Keep it off in `trusted-header` deployments unless the host
  has appropriate network controls.
- **No upload and no test-file channel.** Users choose repo paths or public
  URLs; there is no browser upload. Local test *execution* uses the separate
  operator-configured [local test runner](test-runners.md), not material
  excerpts.
- **Not bound to ACCEPTANCE_V1.** Its criteria/sourceRefs/probes still use the
  fixed pilot catalog; material citations are checked in the default assertion
  pack workflow.
