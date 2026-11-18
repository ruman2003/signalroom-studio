"""Run the production SQL workflow in an isolated scratch PostgreSQL schema."""

from concurrent.futures import ThreadPoolExecutor
import json
import tempfile
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine
from studio import store as db
from studio import worker, server
from studio.contracts import Review, SourceAction


def run():
    if db.engine.dialect.name != "postgresql":
        raise ValueError("Set DATABASE_URL for a disposable PostgreSQL test instance")
    original = db.engine
    schema = "drill_" + uuid4().hex
    with original.begin() as c:
        c.exec_driver_sql("CREATE SCHEMA " + schema)
    initial_data = db.DATA
    scoped = create_engine(original.url, connect_args={"options": "-csearch_path=" + schema})
    try:
        with tempfile.TemporaryDirectory() as temp:
            db.DATA, db.engine = Path(temp), scoped
            db.initialize()
            db.initialize()
            jid = db.demo()
            with ThreadPoolExecutor(max_workers=3) as pool:
                claims = list(pool.map(lambda _: db.claim(), range(3)))
            assert sum(j is not None for j in claims) == 1
            # Simulate an interrupted render process and reclaim its expired lease.
            with db.transaction() as c:
                db.execute(c, "UPDATE jobs SET leased_until=0 WHERE id=:id", id=jid)
            assert worker.render_once()
            with db.engine.connect() as c:
                job = db.one(c, "SELECT * FROM jobs WHERE id=:id", id=jid)
            assert job["state"] == "REVIEW" and job["attempts"] == 2
            res = json.loads(job["result"])
            assert db.digest_file(server.media_path(job, "video")) == res["evidence"]["output_sha256"]
            decision = server.review(
                jid,
                Review(
                    action="approve", version=job["version"], reason="Synthetic integration test on fixture."
                ),
            )
            assert decision["state"] == "APPROVED" and db.demo() == jid
            server.change_source("night-run", SourceAction(action="revoke"))
            with db.engine.connect() as c:
                assert not db.allowed(db.grant(c, "night-run"))
                version = db.one(c, "SELECT version() AS v")["v"].split(",")[0]
            return {
                "engine": version,
                "migrations_applied_twice": True,
                "simultaneous_claims": 3,
                "successful_claims": 1,
                "recovered_attempt": 2,
                "source_revocation_enforced": True,
                "output_sha256": res["evidence"]["output_sha256"],
                "duration_ms": res["duration_ms"],
            }
    finally:
        scoped.dispose()
        db.engine, db.DATA = original, initial_data
        with original.begin() as c:
            c.exec_driver_sql("DROP SCHEMA " + schema + " CASCADE")


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
