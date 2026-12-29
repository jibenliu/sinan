CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    creator TEXT NOT NULL,
    client_task_id TEXT NOT NULL,
    goal_version TEXT NOT NULL,
    phase TEXT NOT NULL,
    rev INTEGER NOT NULL CHECK (rev >= 1),
    current_run_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (project_id, creator, client_task_id)
);

CREATE TABLE IF NOT EXISTS goal_versions (
    task_id TEXT NOT NULL,
    version TEXT NOT NULL,
    parent_version TEXT,
    instruction_ref TEXT NOT NULL,
    allow_json TEXT NOT NULL,
    deny_json TEXT NOT NULL,
    acceptance_refs_json TEXT NOT NULL,
    source_refs_json TEXT NOT NULL,
    digest TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (task_id, version),
    FOREIGN KEY (task_id) REFERENCES tasks(task_id)
);

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    goal_version TEXT NOT NULL,
    plan_ref TEXT,
    node_id TEXT NOT NULL,
    epoch INTEGER NOT NULL CHECK (epoch >= 0),
    native_ref TEXT,
    state TEXT NOT NULL,
    base_ref TEXT,
    candidate_ref TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (task_id, epoch),
    FOREIGN KEY (task_id) REFERENCES tasks(task_id)
);

CREATE TABLE IF NOT EXISTS commands (
    command_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    run_id TEXT,
    epoch INTEGER,
    kind TEXT NOT NULL,
    expected_phase TEXT,
    target_node_id TEXT,
    capability_ref TEXT,
    harness TEXT,
    mode TEXT,
    sop_ref TEXT,
    payload_digest TEXT NOT NULL,
    status TEXT NOT NULL,
    native_receipt_json TEXT,
    claimed_by TEXT,
    claimed_at TEXT,
    consumed_at TEXT,
    consumption_valid_until TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id),
    FOREIGN KEY (run_id) REFERENCES runs(run_id)
);

CREATE TABLE IF NOT EXISTS leases (
    task_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    epoch INTEGER NOT NULL,
    holder TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_ack TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id)
);

CREATE TABLE IF NOT EXISTS approvals (
    approval_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    decision_ref TEXT,
    task_rev INTEGER NOT NULL,
    approval_rev INTEGER NOT NULL,
    state TEXT NOT NULL,
    bound_digest TEXT NOT NULL,
    bound_facts_json TEXT NOT NULL,
    choices_json TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    actor TEXT,
    choice TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id),
    FOREIGN KEY (run_id) REFERENCES runs(run_id)
);

CREATE TABLE IF NOT EXISTS outbox (
    outbox_id INTEGER PRIMARY KEY AUTOINCREMENT,
    aggregate_type TEXT NOT NULL,
    aggregate_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING',
    created_at TEXT NOT NULL,
    published_at TEXT
);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    scope TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    response_json TEXT,
    resource_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (scope, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_tasks_project_creator
    ON tasks(project_id, creator);
CREATE INDEX IF NOT EXISTS idx_commands_task
    ON commands(task_id);
CREATE INDEX IF NOT EXISTS idx_commands_target_node
    ON commands(target_node_id, status);
CREATE INDEX IF NOT EXISTS idx_approvals_task
    ON approvals(task_id);
CREATE INDEX IF NOT EXISTS idx_outbox_status
    ON outbox(status, outbox_id);
