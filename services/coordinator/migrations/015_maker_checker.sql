ALTER TABLE tasks ADD COLUMN maker_checker_required INTEGER NOT NULL DEFAULT 0;

CREATE INDEX IF NOT EXISTS idx_tasks_maker_checker
    ON tasks(maker_checker_required, project_id);
