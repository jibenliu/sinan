ALTER TABLE commands ADD COLUMN takeover_from_run_id TEXT;

CREATE INDEX IF NOT EXISTS idx_commands_takeover_from_run
    ON commands(takeover_from_run_id);
