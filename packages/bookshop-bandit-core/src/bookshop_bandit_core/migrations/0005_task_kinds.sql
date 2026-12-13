-- Task kinds are registered in code (tasks.KINDS), not fixed in a CHECK constraint, so a new
-- kind (read_tile) or a plugin's kind needs no table rebuild. SQLite cannot drop a CHECK in
-- place, so the table is rebuilt; nothing references llm_tasks by foreign key.

CREATE TABLE llm_tasks_new (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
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
INSERT INTO llm_tasks_new SELECT id, kind, status, input, output, provider, lease_until, attempts,
    error, dedupe_key, created, completed FROM llm_tasks;
DROP TABLE llm_tasks;
ALTER TABLE llm_tasks_new RENAME TO llm_tasks;
CREATE INDEX llm_tasks_status ON llm_tasks(status, kind);
