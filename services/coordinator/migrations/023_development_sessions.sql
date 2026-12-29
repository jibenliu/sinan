-- Coordinator-side DevelopmentSession registry and task associations.
-- Session ids are globally unique across projects so a request naming a
-- session that belongs to another project can be rejected explicitly instead
-- of silently creating a second session with the same id.
CREATE TABLE IF NOT EXISTS development_sessions (
    session_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    branch TEXT,
    state TEXT NOT NULL CHECK (state IN ('ACTIVE', 'NEEDS_SYNC', 'CLOSED')),
    base_ref TEXT,
    base_commit TEXT,
    head_commit TEXT,
    node_id TEXT,
    active_task_id TEXT,
    last_task_id TEXT,
    last_task_state TEXT,
    creator TEXT,
    task_count INTEGER NOT NULL DEFAULT 0 CHECK (task_count >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_development_sessions_project
    ON development_sessions(project_id, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_development_sessions_node
    ON development_sessions(project_id, node_id);

-- One row per task associated with a session. `state` records the latest
-- node-reported task-session outcome (PENDING until the node finalizes);
-- the live task phase is read from `tasks` when projecting the session.
CREATE TABLE IF NOT EXISTS development_session_tasks (
    session_id TEXT NOT NULL
        REFERENCES development_sessions(session_id),
    task_id TEXT NOT NULL
        REFERENCES tasks(task_id),
    project_id TEXT NOT NULL,
    node_id TEXT,
    run_id TEXT,
    branch TEXT,
    state TEXT NOT NULL,
    base_ref TEXT,
    base_commit TEXT,
    head_commit TEXT,
    creator TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (session_id, task_id)
);

CREATE INDEX IF NOT EXISTS idx_development_session_tasks_task
    ON development_session_tasks(task_id);
