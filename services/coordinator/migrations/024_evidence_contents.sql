-- Content-addressed evidence artifacts.
--
-- Q10 remains a bounded projection over evidence_bundles. Full assertion
-- payloads and a canonical bundle manifest are stored as immutable,
-- content-addressed JSON artifacts so a dedicated read contract can retrieve
-- them without widening the bounded list projection. The reference table is
-- task-scoped for authorization and bundle-scoped for deterministic lookup.
CREATE TABLE IF NOT EXISTS evidence_contents (
    content_ref TEXT PRIMARY KEY,
    content_digest TEXT NOT NULL UNIQUE,
    content_kind TEXT NOT NULL,
    media_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
    content_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence_content_refs (
    bundle_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    content_role TEXT NOT NULL,
    assertion_index INTEGER NOT NULL DEFAULT -1,
    assertion_id TEXT,
    content_ref TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (bundle_id, content_role, assertion_index)
);

CREATE INDEX IF NOT EXISTS idx_evidence_content_refs_task_ref
    ON evidence_content_refs(task_id, content_ref);

CREATE INDEX IF NOT EXISTS idx_evidence_content_refs_bundle
    ON evidence_content_refs(bundle_id);
