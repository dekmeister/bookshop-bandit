-- A region's four corners (tl, tr, br, bl) in photo pixels, as JSON. They were only in the
-- prep manifest; a person can now correct them, so the catalogue keeps them.
ALTER TABLE photo_regions ADD COLUMN quad TEXT;
