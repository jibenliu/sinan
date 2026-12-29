-- NULL preserves goals created before the worker advertised check membership.
ALTER TABLE goal_versions ADD COLUMN required_checks_json TEXT;
