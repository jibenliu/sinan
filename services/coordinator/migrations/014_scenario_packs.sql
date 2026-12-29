ALTER TABLE tasks ADD COLUMN scenario_pack_id TEXT;
ALTER TABLE tasks ADD COLUMN scenario_pack_version TEXT;
ALTER TABLE tasks ADD COLUMN scenario_pack_name TEXT;
ALTER TABLE tasks ADD COLUMN scenario_pack_risk_level TEXT;
ALTER TABLE tasks ADD COLUMN scenario_pack_template_digest TEXT;

CREATE INDEX IF NOT EXISTS idx_tasks_scenario_pack
    ON tasks(scenario_pack_id, scenario_pack_version);
