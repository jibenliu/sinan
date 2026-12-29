# Evidence artifacts: bounded projection + content-addressed retrieval

The coordinator separates **evidence display** from **evidence content**:

- `Q10` (`GET /v1/tasks/{taskId}/evidence-bundles`) remains a bounded,
  read-only summary projection. Its assertion text fields and list lengths
  stay bounded and explicitly mark truncation.
- `Q13` (`GET /v1/tasks/{taskId}/evidence-artifacts/{contentRef}`) returns the
  complete, immutable evidence artifact referenced by Q10. Content is
  addressed by the SHA-256 of its canonical JSON bytes, so consumers can
  fetch, cache and verify the exact bytes that were submitted with E2.

Adding full retrieval as a separate content-addressed contract keeps the list
endpoint small and safe while allowing large assertion payloads, future
evidence kinds and a future filesystem/object-store backend to grow without
changing Q10.

## Q10 additive content metadata

Q10 keeps its existing fields, 500-character bounds and truncation flags. It
adds the same small metadata block to every bundle and every assertion:

| field | meaning |
| --- | --- |
| `contentRef` | 64 lowercase hex SHA-256 of the canonical JSON bytes |
| `contentDigest` | `sha256:<contentRef>` |
| `contentSizeBytes` | exact byte length of the canonical JSON content |
| `contentKind` | `evidence.assertion` or `evidence.bundle` (open string; future kinds may be added) |
| `contentMediaType` | media type of the content; currently `application/json` |

The bounded `expected`/`actual`/`source`/`evidenceRef`/`verifierVersion`
strings and their `truncatedFields` remain unchanged. `contentRef` always
points at the **full** artifact, even when the Q10 display field was cut.

## Q13 request and response

```http
GET /v1/tasks/task_9827/evidence-artifacts/<64-hex-contentRef>
```

- Task-scoped: the caller must have the same read access as Q10 (creator,
  project claims/device, authorized approver, or assigned node-marked caller).
  A `contentRef` that belongs to another task is `404`.
- `GET` only, exact path, no query parameters, no percent-encoded segments.
  Malformed refs (`^[0-9a-f]{64}$`) are `400`; missing/foreign refs `404`;
  other methods `405`; read size limits `413`.
- `200` returns the raw canonical JSON bytes with:
  - `Content-Type: application/json; charset=utf-8`
  - `Content-Length`
  - `ETag: "sha256:<contentRef>"`
  - `X-Content-Digest: sha256:<contentRef>`
  - `X-Content-Kind: evidence.assertion | evidence.bundle`
  - `Cache-Control: no-store` (content is task-scoped and auth-protected)
- `If-None-Match` matching the artifact `ETag` (or `*`) returns `304` with the
  same `ETag`/`X-Content-Digest`/`X-Content-Kind`/`Cache-Control` headers and
  an empty body; a different validator returns the normal `200` artifact.
- The endpoint performs read-only SELECTs; it never mutates evidence.
- The web evidence panel keeps its bounded inline Q10 view and adds
  **Open full JSON** / **Open bundle JSON** links
  (`[data-assertion-content-ref]` / `[data-bundle-content-ref]`) that open
  Q13 in a new tab; the trusted proxy and Caddy allow only the exact 64-hex
  GET route and forward the integrity headers. The panel does not render the
  full JSON inline.

### Content kinds

- **`evidence.assertion`** — the exact assertion record submitted in E2
  (including full `expected`, `actual`, `evidenceRef`, `inputsDigest`,
  `status`, `source` and any additional submitted fields).
- **`evidence.bundle`** — the canonical bundle manifest:
  `schemaVersion`, `kind:"evidence.bundle"`, `bundleId`, `taskId`, `runId`,
  `goalVersion`, `planRef`, `workspaceRev`, `bundleRef`, `artifactRef`,
  `acceptanceEligible`, `digest`, `createdAt`, full `assertionResults`,
  `unresolvedEffects`, `missingAssertionIds`.

No workspace files, raw artifact archives, previews or instruction text beyond
the submitted evidence record are exposed. The OpenAPI schemas
`EvidenceAssertionContent` and `EvidenceBundleContent` define the two bodies;
`contentKind`/`contentMediaType` are the extension points for future content
types.

## Storage architecture

```text
E2 submitBundle ──► evidence_bundles row (legacy-compatible, Q10 source)
        │
        └──► EvidenceContentStore.put_json ──► evidence_contents (content-addressed)
                    │
                    └──► evidence_content_refs (bundle/task/role/index -> contentRef)

Q10 ──► bounded projection + content metadata (stored refs, or computed for legacy rows)
Q13 ──► task-scoped contentRef lookup ──► content store or legacy row reconstruction
```

- `services/coordinator/evidence_content.py` defines the `EvidenceContentStore`
  port and the `SqliteEvidenceContentStore` implementation. SQLite is the
  current backend; the port lets a filesystem or object-store backend replace
  it without changing Q10/Q13 or clients.
- Migration `024_evidence_contents.sql` adds:
  - `evidence_contents(content_ref PK, content_digest UNIQUE, content_kind,
    media_type, size_bytes, content_json, created_at)`
  - `evidence_content_refs(bundle_id, task_id, content_role,
    assertion_index, assertion_id, content_ref, created_at)` with indexes for
    task-scoped authorization and bundle lookups.
- E2 writes the bundle row, the bundle manifest artifact, every assertion
  artifact and their references in **one transaction**. Content is
  content-addressed, so identical payloads are stored once and idempotent E2
  replay never duplicates rows. Digest and size are re-verified on read;
  tampering raises `EVIDENCE_CONTENT_CORRUPT` (`500`).
- Limits: assertion artifacts 8 MiB, bundle manifests 32 MiB; oversized
  submissions fail closed with `413 EVIDENCE_CONTENT_TOO_LARGE`.
- **Migration phase:** the bundle row keeps its full
  `assertion_results_json` for backward compatibility and Q10. The content
  store is already canonical for Q13 detail reads. A later migration can
  shrink the row to a bounded summary while Q10 reads metadata from
  `evidence_content_refs`; Q10/Q13 contracts and clients do not change.

### Legacy compatibility

Bundles created before migration 024 keep their full
`evidence_bundles.assertion_results_json` row. Q10 computes deterministic
`contentRef` metadata for them on the fly. Q13 reconstructs the same bundle
manifest/assertion content from the stored row (bounded to the newest 100
bundles of the task) using SELECTs only, so old tasks remain readable without
a backfill. Q13 never writes the reconstructed artifacts back.

## Why this shape

- **Q10 remains safe for lists:** bounded fields/lists, no unbounded payloads
  in the projection; existing truncation flags and clients keep working.
- **Full evidence is an immutable resource:** content addressing gives
  integrity, deduplication, caching keys and a future migration path to an
  external artifact store.
- **One authorization model:** task-scoped refs make Q13 reuse Q10's access
  checks; a digest from another task cannot be probed.
- **Extensible kinds, not Q10 surgery:** new evidence kinds can be added as
  content artifacts with their own `contentKind`/schema; Q10 need only expose
  their metadata and a content ref.

## Tests

- `services/coordinator/tests/test_evidence_content.py`: store put/get/dedup,
  digest tamper detection, size limits, E2 content/ref writes, Q10 content
  metadata, Q13 full assertion/bundle retrieval, integrity headers, raw HTTP
  response, auth/foreign-task isolation, legacy fallback, idempotent replay.
- `services/coordinator/tests/test_sop_stage2.py`: Q10 bounded fields and
  truncation flags still hold alongside the additive content metadata.
- `quality/contracts/test_contracts.py`: Q10/Q13 OpenAPI inventory, schemas,
  headers and no-query/GET-only constraints.
- `deploy/tests/test_assets.py`, `clients/web/tests/web_cases/evidence.py`:
  web/Caddy read-allowlist parity for the exact 64-hex Q13 path.
