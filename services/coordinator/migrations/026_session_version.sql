-- Omitted on legacy tasks and new sessions. Full immutable selection for local revalidation.
ALTER TABLE tasks ADD COLUMN expected_session_version_json TEXT;
