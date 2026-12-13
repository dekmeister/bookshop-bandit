-- Held mail a person has seen and dismissed: no longer listed in context or reports.

ALTER TABLE feed_receipts ADD COLUMN dismissed TEXT;
