ALTER TABLE evidence_bundles
    ADD COLUMN missing_assertions_json TEXT NOT NULL DEFAULT '[]';
