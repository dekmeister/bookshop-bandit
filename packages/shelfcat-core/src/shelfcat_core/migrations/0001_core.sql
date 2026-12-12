-- M1: instance identity, bibliographic and holdings tables, tags, event log.
-- visibility columns are NULL when the row has no override (table default from policy.toml).

CREATE TABLE instance (
    id TEXT PRIMARY KEY,
    slug TEXT NOT NULL,
    display_name TEXT NOT NULL,
    created TEXT NOT NULL,
    schema_version INTEGER NOT NULL,
    singleton INTEGER NOT NULL DEFAULT 1 UNIQUE CHECK (singleton = 1)
);

CREATE TABLE series (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    normalised_name TEXT NOT NULL,
    ol_series_key TEXT UNIQUE,
    visibility TEXT CHECK (visibility IN ('public', 'private')),
    created TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE INDEX series_norm ON series(normalised_name);

CREATE TABLE works (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    subtitle TEXT,
    first_published_year INTEGER,
    language TEXT,
    ol_work_key TEXT UNIQUE,
    wikidata_qid TEXT,
    series_id TEXT REFERENCES series(id),
    series_index TEXT,
    match_key TEXT,
    visibility TEXT CHECK (visibility IN ('public', 'private')),
    created TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE INDEX works_match_key ON works(match_key);

CREATE TABLE authors (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    sort_name TEXT NOT NULL,
    normalised_name TEXT NOT NULL,
    ol_author_key TEXT UNIQUE,
    wikidata_qid TEXT UNIQUE,
    aliases TEXT NOT NULL DEFAULT '[]',
    visibility TEXT CHECK (visibility IN ('public', 'private')),
    created TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE INDEX authors_norm ON authors(normalised_name);

CREATE TABLE work_authors (
    work_id TEXT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
    author_id TEXT NOT NULL REFERENCES authors(id),
    role TEXT NOT NULL DEFAULT 'author'
        CHECK (role IN ('author', 'editor', 'translator', 'illustrator')),
    position INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (work_id, author_id, role)
);
CREATE INDEX work_authors_author ON work_authors(author_id);

CREATE TABLE publishers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    normalised_name TEXT NOT NULL,
    parent_id TEXT REFERENCES publishers(id),
    aliases TEXT NOT NULL DEFAULT '[]',
    wikidata_qid TEXT UNIQUE,
    visibility TEXT CHECK (visibility IN ('public', 'private')),
    created TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE INDEX publishers_norm ON publishers(normalised_name);

CREATE TABLE editions (
    id TEXT PRIMARY KEY,
    work_id TEXT NOT NULL REFERENCES works(id),
    isbn13 TEXT UNIQUE,
    isbn10 TEXT,
    year INTEGER,
    format TEXT,
    pages INTEGER,
    language TEXT,
    cover_url TEXT,
    provider_ids TEXT NOT NULL DEFAULT '{}',
    visibility TEXT CHECK (visibility IN ('public', 'private')),
    created TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE INDEX editions_work ON editions(work_id);

CREATE TABLE edition_publishers (
    edition_id TEXT NOT NULL REFERENCES editions(id) ON DELETE CASCADE,
    publisher_id TEXT NOT NULL REFERENCES publishers(id),
    role TEXT NOT NULL DEFAULT 'publisher' CHECK (role IN ('publisher', 'imprint')),
    PRIMARY KEY (edition_id, publisher_id, role)
);

CREATE TABLE locations (
    id TEXT PRIMARY KEY,
    parent_id TEXT REFERENCES locations(id),
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('site', 'room', 'case', 'shelf')),
    aliases TEXT NOT NULL DEFAULT '[]',
    visibility TEXT CHECK (visibility IN ('public', 'private')),
    created TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE INDEX locations_parent ON locations(parent_id);

CREATE TABLE copies (
    id TEXT PRIMARY KEY,
    edition_id TEXT NOT NULL REFERENCES editions(id),
    location_id TEXT REFERENCES locations(id),
    shelf_position TEXT,
    condition TEXT,
    acquired TEXT,
    notes TEXT,
    status TEXT NOT NULL DEFAULT 'present'
        CHECK (status IN ('present', 'missing', 'removed', 'transferred')),
    last_seen TEXT,
    visibility TEXT CHECK (visibility IN ('public', 'private')),
    created TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE INDEX copies_edition ON copies(edition_id);
CREATE INDEX copies_location ON copies(location_id);

CREATE TABLE tag_groups (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    applies_to TEXT NOT NULL CHECK (applies_to IN ('work', 'edition', 'copy')),
    cardinality TEXT NOT NULL DEFAULT 'many' CHECK (cardinality IN ('one', 'many')),
    vocabulary TEXT NOT NULL DEFAULT 'open' CHECK (vocabulary IN ('open', 'closed')),
    visibility TEXT NOT NULL DEFAULT 'private' CHECK (visibility IN ('public', 'private')),
    created TEXT NOT NULL
);

CREATE TABLE tags (
    id TEXT PRIMARY KEY,
    group_id TEXT NOT NULL REFERENCES tag_groups(id) ON DELETE CASCADE,
    value TEXT NOT NULL,
    aliases TEXT NOT NULL DEFAULT '[]',
    UNIQUE (group_id, value)
);

CREATE TABLE entity_tags (
    entity TEXT NOT NULL CHECK (entity IN ('work', 'edition', 'copy')),
    entity_id TEXT NOT NULL,
    tag_id TEXT NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (entity, entity_id, tag_id)
);
CREATE INDEX entity_tags_entity ON entity_tags(entity_id);

CREATE TABLE field_provenance (
    entity TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    field TEXT NOT NULL,
    source TEXT NOT NULL,
    recorded TEXT NOT NULL,
    PRIMARY KEY (entity, entity_id, field)
);

CREATE TABLE api_cache (
    provider TEXT NOT NULL,
    key TEXT NOT NULL,
    status INTEGER NOT NULL,
    response TEXT,
    fetched TEXT NOT NULL,
    PRIMARY KEY (provider, key)
);

CREATE TABLE events (
    id TEXT PRIMARY KEY,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    source TEXT NOT NULL,
    action TEXT NOT NULL,
    entity TEXT,
    entity_id TEXT,
    data TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX events_entity ON events(entity_id);

CREATE TRIGGER events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;

CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
