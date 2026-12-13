-- M4: staging queue, LLM task queue, photos and regions.

CREATE TABLE ingest_items (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_ref TEXT,
    raw TEXT NOT NULL DEFAULT '{}',
    candidates TEXT NOT NULL DEFAULT '[]',
    confidence REAL,
    flags TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'needs_input', 'accepted', 'rejected')),
    resolution TEXT,
    copy_id TEXT REFERENCES copies(id),
    created TEXT NOT NULL,
    resolved TEXT
);
CREATE INDEX ingest_items_status ON ingest_items(status);
CREATE INDEX ingest_items_source_ref ON ingest_items(source, source_ref);

CREATE TABLE llm_tasks (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL
        CHECK (kind IN ('read_regions', 'parse_text', 'parse_correction', 'audit_match')),
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'claimed', 'done', 'failed')),
    input TEXT NOT NULL,
    output TEXT,
    provider TEXT,
    lease_until TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    dedupe_key TEXT UNIQUE,
    created TEXT NOT NULL,
    completed TEXT
);
CREATE INDEX llm_tasks_status ON llm_tasks(status, kind);

CREATE TABLE photos (
    id TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL UNIQUE,
    path TEXT NOT NULL,
    taken_at TEXT,
    source TEXT NOT NULL,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    location_id TEXT REFERENCES locations(id),
    prep_dir TEXT,
    created TEXT NOT NULL
);

-- idx is the region number people and agents see (spec: photo_regions.index)
CREATE TABLE photo_regions (
    id TEXT PRIMARY KEY,
    photo_id TEXT NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('spine', 'cover', 'barcode')),
    bbox TEXT NOT NULL,
    rotation INTEGER NOT NULL DEFAULT 0,
    crop_path TEXT,
    ocr_text TEXT,
    ocr_confidence REAL,
    barcode TEXT,
    ingest_item_id TEXT REFERENCES ingest_items(id),
    copy_id TEXT REFERENCES copies(id),
    UNIQUE (photo_id, idx)
);
