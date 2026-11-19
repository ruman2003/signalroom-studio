CREATE TABLE IF NOT EXISTS montage_events (
 id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id), source_id TEXT NOT NULL REFERENCES sources(id),
 grant_version TEXT NOT NULL, proof TEXT NOT NULL, revoked INTEGER NOT NULL DEFAULT 0, created BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_montage_event_source ON montage_events(source_id,created);
CREATE TABLE IF NOT EXISTS montages (
 id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL UNIQUE, title TEXT NOT NULL, mode TEXT NOT NULL,
 selection TEXT NOT NULL, music TEXT NOT NULL, state TEXT NOT NULL, version INTEGER NOT NULL,
 created BIGINT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, leased_until BIGINT NOT NULL DEFAULT 0,
 lease TEXT NOT NULL DEFAULT '', artifact TEXT NOT NULL DEFAULT '', evidence TEXT NOT NULL DEFAULT '{}',
 note TEXT NOT NULL DEFAULT ''
);
