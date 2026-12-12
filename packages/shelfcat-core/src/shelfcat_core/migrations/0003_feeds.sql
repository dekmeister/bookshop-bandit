-- M5: feed receipts, reports people can answer.

CREATE TABLE feed_receipts (
    feed TEXT NOT NULL,
    message_id TEXT NOT NULL,
    received TEXT NOT NULL,
    status TEXT NOT NULL
        CHECK (status IN ('processing', 'processed', 'failed', 'quarantined', 'unrouted')),
    sender TEXT,
    subject TEXT,
    ingest_item_ids TEXT NOT NULL DEFAULT '[]',
    task_ids TEXT NOT NULL DEFAULT '[]',
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    acked INTEGER NOT NULL DEFAULT 0,
    updated TEXT NOT NULL,
    PRIMARY KEY (feed, message_id)
);

CREATE TABLE reports (
    id TEXT PRIMARY KEY,
    channel TEXT NOT NULL,
    sent TEXT,
    in_reply_to TEXT,
    thread_ref TEXT,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    data TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX reports_thread ON reports(thread_ref);

CREATE TABLE report_items (
    report_id TEXT NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    number INTEGER NOT NULL,
    entity TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    question TEXT,
    PRIMARY KEY (report_id, number)
);
