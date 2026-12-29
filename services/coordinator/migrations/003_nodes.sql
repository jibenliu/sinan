CREATE TABLE IF NOT EXISTS nodes (
    node_id TEXT PRIMARY KEY,
    project_id TEXT,
    harness TEXT,
    capability_ref TEXT,
    capabilities_json TEXT NOT NULL DEFAULT '[]',
    device_version TEXT,
    last_seen TEXT NOT NULL,
    last_cursor TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
