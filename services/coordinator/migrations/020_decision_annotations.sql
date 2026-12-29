-- Stage 15A (5B v0): structured reviewer annotations attached to an A3
-- decision. JSON array of normalized annotation objects (canonical JSON);
-- rows written before migration 020 read as [] via the column default.
ALTER TABLE approval_decisions
    ADD COLUMN annotations_json TEXT NOT NULL DEFAULT '[]';
