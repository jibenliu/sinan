ALTER TABLE outbox ADD COLUMN task_id TEXT;

UPDATE outbox
SET task_id = json_extract(payload_json, '$.taskId')
WHERE task_id IS NULL;

CREATE INDEX IF NOT EXISTS idx_outbox_task
    ON outbox(task_id, outbox_id);
