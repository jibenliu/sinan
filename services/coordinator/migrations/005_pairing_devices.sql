CREATE TABLE IF NOT EXISTS pairings (
    pairing_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    desktop_identity TEXT NOT NULL,
    ticket TEXT NOT NULL UNIQUE,
    expires_at TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS devices (
    device_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    owner TEXT NOT NULL,
    status TEXT NOT NULL,
    binding_rev INTEGER NOT NULL,
    scope_json TEXT NOT NULL,
    desktop_identity TEXT,
    pairing_id TEXT,
    revoked_reason TEXT,
    revoked_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
