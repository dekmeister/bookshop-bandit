-- A work or edition someone has edited by hand. Until then, one with an ISBN (its own or its
-- work's) is managed by it: its details come from the book providers and `edit` refuses to
-- change them without --unlock.
ALTER TABLE works ADD COLUMN manual INTEGER NOT NULL DEFAULT 0;
ALTER TABLE editions ADD COLUMN manual INTEGER NOT NULL DEFAULT 0;
