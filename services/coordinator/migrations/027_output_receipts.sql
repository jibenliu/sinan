-- Terminal, node-reported mirror metadata. Older and unreported tasks stay NULL.
ALTER TABLE tasks ADD COLUMN output_receipt_json TEXT;
