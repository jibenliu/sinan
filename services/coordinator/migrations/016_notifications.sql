CREATE TABLE IF NOT EXISTS notification_deliveries (
    delivery_id TEXT PRIMARY KEY,
    outbox_id INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    task_id TEXT,
    approval_id TEXT,
    target_key TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'RETRY', 'SENT', 'FAILED')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at TEXT,
    last_status INTEGER,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    sent_at TEXT,
    UNIQUE (outbox_id, target_key)
);

CREATE INDEX IF NOT EXISTS idx_notification_deliveries_due
    ON notification_deliveries(status, next_attempt_at);

CREATE INDEX IF NOT EXISTS idx_notification_deliveries_outbox
    ON notification_deliveries(outbox_id);

CREATE TABLE IF NOT EXISTS notification_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
