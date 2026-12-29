ALTER TABLE commands ADD COLUMN instruction TEXT;

CREATE INDEX IF NOT EXISTS idx_commands_run_kind_status
    ON commands(run_id, kind, status);
