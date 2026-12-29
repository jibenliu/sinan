CREATE TABLE IF NOT EXISTS sop_versions (
    sop_id TEXT NOT NULL,
    version TEXT NOT NULL,
    sop_ref TEXT NOT NULL UNIQUE,
    schema_version TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    workflow_json TEXT NOT NULL,
    workflow_digest TEXT NOT NULL,
    published_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    PRIMARY KEY (sop_id, version)
);

CREATE TABLE IF NOT EXISTS plans (
    plan_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    goal_version TEXT NOT NULL,
    sop_id TEXT NOT NULL,
    sop_version TEXT NOT NULL,
    sop_ref TEXT NOT NULL,
    plan_version INTEGER NOT NULL CHECK (plan_version >= 1),
    plan_ref TEXT NOT NULL,
    workflow_digest TEXT NOT NULL,
    goal_digest TEXT NOT NULL,
    step_graph_json TEXT NOT NULL,
    budget_json TEXT NOT NULL,
    plan_digest TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    UNIQUE (task_id, goal_version)
);

CREATE INDEX IF NOT EXISTS idx_plans_task
    ON plans(task_id);

CREATE INDEX IF NOT EXISTS idx_plans_sop
    ON plans(sop_id, sop_version);
