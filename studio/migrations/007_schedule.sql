CREATE TABLE schedule_preferences (
 platform TEXT PRIMARY KEY, timezone TEXT NOT NULL, start_hour INTEGER NOT NULL,
 end_hour INTEGER NOT NULL, minimum_gap INTEGER NOT NULL, version INTEGER NOT NULL
);
CREATE TABLE schedule_benchmarks (
 id TEXT PRIMARY KEY, bundle_sha256 TEXT NOT NULL UNIQUE, release_sha256 TEXT NOT NULL,
 reviewer_sha256 TEXT NOT NULL, details TEXT NOT NULL, created BIGINT NOT NULL
);
CREATE TABLE schedule_policies (
 id TEXT PRIMARY KEY, platform TEXT NOT NULL, account_id TEXT NOT NULL,
 visibility TEXT NOT NULL, source_grants TEXT NOT NULL, benchmark_id TEXT NOT NULL REFERENCES schedule_benchmarks(id),
 proof_intent_id TEXT NOT NULL REFERENCES intents(id), created BIGINT NOT NULL,
 expires BIGINT NOT NULL, active INTEGER NOT NULL, owner_note TEXT NOT NULL
);
CREATE UNIQUE INDEX ix_one_guarded_policy ON schedule_policies(platform) WHERE active=1;
CREATE TABLE schedule_holds (
 intent_id TEXT PRIMARY KEY REFERENCES intents(id), platform TEXT NOT NULL, account_id TEXT NOT NULL,
 fingerprint TEXT NOT NULL, category TEXT NOT NULL, source_id TEXT NOT NULL, slot BIGINT NOT NULL
);
CREATE UNIQUE INDEX ix_slot_fingerprint ON schedule_holds(platform,account_id,fingerprint);
CREATE INDEX ix_slot_calendar ON schedule_holds(platform,account_id,slot);
