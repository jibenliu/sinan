CREATE TABLE IF NOT EXISTS run_events (
    event_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    epoch INTEGER NOT NULL,
    goal_version TEXT NOT NULL,
    stream_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL,
    effect TEXT,
    content_digest TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    received_at TEXT NOT NULL,
    late INTEGER NOT NULL DEFAULT 0,
    UNIQUE(run_id, epoch, stream_id, seq)
);

CREATE INDEX IF NOT EXISTS idx_run_events_stream
    ON run_events(run_id, epoch, stream_id, seq);

CREATE TABLE IF NOT EXISTS evidence_bundles (
    bundle_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    workspace_rev TEXT NOT NULL,
    goal_version TEXT NOT NULL,
    plan_ref TEXT NOT NULL,
    bundle_ref TEXT NOT NULL,
    artifact_ref TEXT NOT NULL,
    assertion_results_json TEXT NOT NULL,
    unresolved_effects_json TEXT NOT NULL,
    acceptance_eligible INTEGER NOT NULL,
    digest TEXT NOT NULL,
    created_at TEXT NOT NULL
);
