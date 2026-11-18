CREATE TABLE IF NOT EXISTS publication_artifacts (
 digest TEXT NOT NULL, platform TEXT NOT NULL, account_id TEXT NOT NULL,
 id TEXT NOT NULL REFERENCES intents(id), PRIMARY KEY(digest,platform,account_id)
);
CREATE TABLE IF NOT EXISTS delivery_slots (
 intent_id TEXT PRIMARY KEY REFERENCES intents(id), platform TEXT NOT NULL,
 account_id TEXT NOT NULL, reserved_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_delivery_slots ON delivery_slots(platform,account_id,reserved_at);
CREATE TABLE IF NOT EXISTS metric_windows (
 intent_id TEXT NOT NULL REFERENCES intents(id), age_hours INTEGER NOT NULL,
 observation_id TEXT NOT NULL REFERENCES observations(id), PRIMARY KEY(intent_id,age_hours)
);
CREATE TABLE IF NOT EXISTS experiments (
 id TEXT PRIMARY KEY, definition TEXT NOT NULL, state TEXT NOT NULL, rollout TEXT NOT NULL,
 created BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS experiment_enrollments (
 study_id TEXT NOT NULL REFERENCES experiments(id), job_id TEXT NOT NULL REFERENCES jobs(id),
 labels TEXT NOT NULL, stage TEXT NOT NULL, created BIGINT NOT NULL, PRIMARY KEY(study_id,job_id)
);
CREATE TABLE IF NOT EXISTS editorial_assignments (
 job_id TEXT PRIMARY KEY REFERENCES jobs(id), study_id TEXT NOT NULL REFERENCES experiments(id),
 policy TEXT NOT NULL, layout TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS active_experiment (
 id INTEGER PRIMARY KEY, study_id TEXT NOT NULL REFERENCES experiments(id)
);
CREATE TABLE IF NOT EXISTS experiment_reports (
 id TEXT PRIMARY KEY, study_id TEXT NOT NULL REFERENCES experiments(id), data TEXT NOT NULL, ts BIGINT NOT NULL
);
