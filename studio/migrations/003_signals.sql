CREATE TABLE IF NOT EXISTS chat_observations (
 message_id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id),
 grant_version TEXT NOT NULL, at_ms BIGINT NOT NULL, author_hash TEXT NOT NULL, text_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_chat_source_time ON chat_observations(source_id,at_ms);
CREATE TABLE IF NOT EXISTS window_alignment (
 job_id TEXT PRIMARY KEY REFERENCES jobs(id), start_utc_ms BIGINT NOT NULL, duration_ms BIGINT NOT NULL
);
