CREATE TABLE IF NOT EXISTS takeover_requests (
    takeover_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    from_run_id TEXT NOT NULL,
    from_epoch INTEGER NOT NULL,
    from_goal_version TEXT NOT NULL,
    source_node_id TEXT NOT NULL,
    target_node_id TEXT NOT NULL,
    state TEXT NOT NULL,
    export_command_id TEXT,
    start_command_id TEXT,
    to_run_id TEXT,
    bundle_digest TEXT,
    bundle_size INTEGER,
    error TEXT,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id),
    FOREIGN KEY (from_run_id) REFERENCES runs(run_id),
    FOREIGN KEY (to_run_id) REFERENCES runs(run_id)
);

CREATE INDEX IF NOT EXISTS idx_takeover_requests_task
    ON takeover_requests(task_id, created_at);
CREATE INDEX IF NOT EXISTS idx_takeover_requests_state
    ON takeover_requests(state);

CREATE TABLE IF NOT EXISTS takeover_bundles (
    takeover_id TEXT PRIMARY KEY,
    format TEXT NOT NULL,
    digest TEXT NOT NULL,
    size INTEGER NOT NULL,
    archive BLOB,
    created_at TEXT NOT NULL,
    cleared_at TEXT,
    FOREIGN KEY (takeover_id) REFERENCES takeover_requests(takeover_id)
);

ALTER TABLE commands ADD COLUMN takeover_id TEXT;
ALTER TABLE tasks ADD COLUMN latest_takeover_id TEXT;

CREATE INDEX IF NOT EXISTS idx_commands_takeover
    ON commands(takeover_id);
