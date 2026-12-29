CREATE TABLE IF NOT EXISTS run_handoffs (
    handoff_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    from_run_id TEXT NOT NULL,
    from_epoch INTEGER NOT NULL,
    from_goal_version TEXT NOT NULL,
    to_run_id TEXT NOT NULL UNIQUE,
    to_epoch INTEGER NOT NULL,
    to_goal_version TEXT NOT NULL,
    prior_workspace_rev TEXT,
    prior_bundle_id TEXT,
    assertion_summary_json TEXT NOT NULL,
    prior_approvals_json TEXT NOT NULL,
    prior_manifest_count INTEGER NOT NULL,
    prior_manifest_digests_json TEXT NOT NULL,
    from_instruction_ref TEXT,
    to_instruction_ref TEXT,
    unresolved_effects_json TEXT NOT NULL,
    handoff_digest TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id),
    FOREIGN KEY (from_run_id) REFERENCES runs(run_id),
    FOREIGN KEY (to_run_id) REFERENCES runs(run_id)
);

CREATE INDEX IF NOT EXISTS idx_run_handoffs_task
    ON run_handoffs(task_id, created_at);
CREATE INDEX IF NOT EXISTS idx_run_handoffs_from_run
    ON run_handoffs(from_run_id);
