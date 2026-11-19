CREATE TABLE stream_transitions (
 message_id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id), grant_version TEXT NOT NULL,
 state TEXT NOT NULL, notified_ms BIGINT NOT NULL, effective_ms BIGINT NOT NULL
);
CREATE INDEX ix_transition_time ON stream_transitions(source_id,grant_version,effective_ms);
CREATE TABLE youtube_catalog (
 video_id TEXT PRIMARY KEY, channel_id TEXT NOT NULL, creator TEXT NOT NULL, title TEXT NOT NULL,
 started TEXT NOT NULL, ended TEXT NOT NULL, views BIGINT NOT NULL, updated BIGINT NOT NULL
);
CREATE TABLE youtube_scans (
 kind TEXT PRIMARY KEY, token TEXT NOT NULL, next_poll BIGINT NOT NULL, status TEXT NOT NULL, lease TEXT NOT NULL
);
CREATE TABLE archive_links (
 video_id TEXT PRIMARY KEY REFERENCES youtube_catalog(video_id), source_id TEXT NOT NULL REFERENCES sources(id),
 grant_version TEXT NOT NULL, job_id TEXT, state TEXT NOT NULL, lease TEXT NOT NULL, until_ts BIGINT NOT NULL,
 attempts INTEGER NOT NULL, reason TEXT NOT NULL
);

