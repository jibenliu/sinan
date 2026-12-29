-- Mutable node-reported source-apply state. The mirror receipt stays write-once.
ALTER TABLE tasks ADD COLUMN output_apply_json TEXT;
