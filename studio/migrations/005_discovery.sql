CREATE TABLE discovery_assets (
 id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id), source_id TEXT NOT NULL REFERENCES sources(id),
 grant_version TEXT NOT NULL, epoch TEXT NOT NULL, offset_ms BIGINT NOT NULL, digest TEXT NOT NULL, duration_ms BIGINT NOT NULL,
 UNIQUE(source_id,grant_version,epoch,offset_ms,digest)
);
CREATE TABLE discovery_windows (
 asset_id TEXT NOT NULL REFERENCES discovery_assets(id), start_ms BIGINT NOT NULL, end_ms BIGINT NOT NULL,
 features TEXT NOT NULL, created BIGINT NOT NULL, PRIMARY KEY(asset_id,start_ms)
);
CREATE TABLE discovery_candidates (
 id TEXT PRIMARY KEY, asset_id TEXT NOT NULL REFERENCES discovery_assets(id), job_id TEXT NOT NULL REFERENCES jobs(id),
 window_ms BIGINT NOT NULL, peak_ms BIGINT NOT NULL, category TEXT NOT NULL, status TEXT NOT NULL, fingerprint TEXT NOT NULL,
 score REAL NOT NULL, data TEXT NOT NULL, reviewed TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
 created BIGINT NOT NULL, UNIQUE(asset_id,window_ms,peak_ms,category,fingerprint)
);
CREATE INDEX ix_discovery_peers ON discovery_candidates(fingerprint,category);
CREATE TABLE discovery_marks (
 id TEXT PRIMARY KEY, asset_id TEXT NOT NULL REFERENCES discovery_assets(id), peak_ms BIGINT NOT NULL,
 category TEXT NOT NULL, observation TEXT NOT NULL, disposition TEXT NOT NULL, created BIGINT NOT NULL,
 draft_id TEXT REFERENCES jobs(id)
);
CREATE TABLE discovery_backfill (
 job_id TEXT PRIMARY KEY REFERENCES jobs(id), state TEXT NOT NULL, lease TEXT NOT NULL,
 until_ts BIGINT NOT NULL, attempts INTEGER NOT NULL, error TEXT NOT NULL
);
CREATE TABLE render_history (
 job_id TEXT NOT NULL REFERENCES jobs(id), revision INTEGER NOT NULL, folder TEXT NOT NULL, result TEXT NOT NULL,
 created BIGINT NOT NULL, PRIMARY KEY(job_id,revision)
);
INSERT INTO render_history SELECT id,version,result_dir,result,updated FROM jobs WHERE result_dir<>'' AND result<>'{}';
CREATE TABLE xai_usage (
 id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id), candidate_id TEXT NOT NULL REFERENCES discovery_candidates(id),
 month TEXT NOT NULL, ts BIGINT NOT NULL, reserved_ticks BIGINT NOT NULL, actual_ticks BIGINT, model TEXT NOT NULL,
 state TEXT NOT NULL, receipt TEXT NOT NULL, UNIQUE(candidate_id,model)
);

