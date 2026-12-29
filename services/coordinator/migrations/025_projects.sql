-- First-class registered projects.
--
-- A project registration binds one locally-owned project directory on one
-- Host to one worker node identity. The coordinator never stores the
-- directory path: Hosts keep the canonical local path and only publish a
-- display label, an opaque source fingerprint and bounded metadata.
--
-- project_id is allocated once and is never reused. Removing a Host binding
-- sets removed_at (tombstone) instead of deleting the row so historical
-- tasks and audit evidence keep a stable project identity. A project is
-- owned by one Host/worker at a time; replicas are a separate future
-- feature rather than an implicit second binding.
CREATE TABLE IF NOT EXISTS projects (
    project_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('git', 'folder')),
    source_label TEXT NOT NULL,
    source_fingerprint TEXT NOT NULL,
    host_id TEXT NOT NULL,
    host_label TEXT NOT NULL,
    worker_node_id TEXT NOT NULL,
    git_remote_identity TEXT,
    profile_summary_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    removed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_projects_host
    ON projects(host_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_projects_active_worker
    ON projects(worker_node_id)
    WHERE removed_at IS NULL;
