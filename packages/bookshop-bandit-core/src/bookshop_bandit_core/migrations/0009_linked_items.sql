-- rebuild (foreign keys off while it runs, checked before it commits: see db.migrate)
-- A staged item can be 'linked': settled as another sighting of an older open item (a reshoot
-- or a move, see reconcile.py). It follows that item: accepted onto its copy, or rejected with
-- it. SQLite cannot change a CHECK in place, so the table is rebuilt.
CREATE TABLE ingest_items_new (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_ref TEXT,
    raw TEXT NOT NULL DEFAULT '{}',
    candidates TEXT NOT NULL DEFAULT '[]',
    confidence REAL,
    flags TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'needs_input', 'accepted', 'rejected', 'linked')),
    resolution TEXT,
    copy_id TEXT REFERENCES copies(id),
    created TEXT NOT NULL,
    resolved TEXT
);
INSERT INTO ingest_items_new SELECT id, source, source_ref, raw, candidates, confidence, flags,
    status, resolution, copy_id, created, resolved FROM ingest_items;
DROP TABLE ingest_items;
ALTER TABLE ingest_items_new RENAME TO ingest_items;
CREATE INDEX ingest_items_status ON ingest_items(status);
CREATE INDEX ingest_items_source_ref ON ingest_items(source, source_ref);
CREATE INDEX ingest_items_link ON ingest_items(json_extract(resolution, '$.link.item_id'))
    WHERE status = 'linked';
