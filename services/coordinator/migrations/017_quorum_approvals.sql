ALTER TABLE tasks ADD COLUMN required_approvals INTEGER NOT NULL DEFAULT 1;
ALTER TABLE approvals ADD COLUMN required_approvals INTEGER NOT NULL DEFAULT 1;

CREATE TABLE IF NOT EXISTS approval_decisions (
    decision_id TEXT PRIMARY KEY,
    approval_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    decision_seq INTEGER NOT NULL CHECK (decision_seq >= 1),
    actor TEXT NOT NULL,
    choice TEXT NOT NULL,
    reason TEXT,
    task_rev INTEGER NOT NULL,
    approval_rev INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (approval_id, decision_seq),
    UNIQUE (approval_id, actor)
);

CREATE INDEX IF NOT EXISTS idx_approval_decisions_approval
    ON approval_decisions(approval_id, decision_seq);

CREATE INDEX IF NOT EXISTS idx_approval_decisions_task
    ON approval_decisions(task_id);
