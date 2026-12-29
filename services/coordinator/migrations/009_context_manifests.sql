CREATE TABLE IF NOT EXISTS context_manifests (
    manifest_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    command_id TEXT,
    goal_version TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    p0_digest TEXT NOT NULL,
    manifest_digest TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs(run_id),
    FOREIGN KEY (task_id) REFERENCES tasks(task_id)
);

CREATE INDEX IF NOT EXISTS idx_context_manifests_task
    ON context_manifests(task_id, run_id);
CREATE INDEX IF NOT EXISTS idx_context_manifests_run
    ON context_manifests(run_id);
