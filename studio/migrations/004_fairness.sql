CREATE TABLE IF NOT EXISTS source_dispatch (
 source_id TEXT PRIMARY KEY REFERENCES sources(id), last_claim_ms BIGINT NOT NULL
);
