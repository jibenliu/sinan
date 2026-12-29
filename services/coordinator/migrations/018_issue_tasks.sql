CREATE TABLE IF NOT EXISTS issue_tasks (
    provider TEXT NOT NULL,
    repo TEXT NOT NULL,
    issue_number INTEGER NOT NULL CHECK (issue_number >= 1),
    task_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    scenario_pack_id TEXT,
    scenario_pack_version TEXT,
    issue_url TEXT NOT NULL,
    issue_title TEXT,
    issue_author TEXT,
    delivery_id TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (provider, repo, issue_number)
);

CREATE INDEX IF NOT EXISTS idx_issue_tasks_task
    ON issue_tasks(task_id);

CREATE INDEX IF NOT EXISTS idx_issue_tasks_project
    ON issue_tasks(project_id);
