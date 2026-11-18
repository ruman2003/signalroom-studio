"""Transactional studio ledger. Job ownership is fenced by a new token on each claim."""

import hashlib
import json
import os
import shutil
import time
import uuid
from contextlib import contextmanager, ExitStack
from pathlib import Path

from sqlalchemy import create_engine, event, text

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.environ.get("STUDIO_DATA", ROOT / "var")).resolve()
DATA.mkdir(parents=True, exist_ok=True)
engine = create_engine(
    os.getenv("DATABASE_URL") or "sqlite:///" + (DATA / "studio.db").as_posix(), pool_pre_ping=True
)
if engine.dialect.name == "sqlite":

    @event.listens_for(engine, "connect")
    def configure_sqlite(dbapi, record):
        dbapi.execute("PRAGMA foreign_keys=ON")
        dbapi.execute("PRAGMA busy_timeout=30000")
        dbapi.execute("PRAGMA journal_mode=WAL")


def uid():
    return uuid.uuid4().hex


def now():
    return int(time.time())


def execute(conn, sql, **params):
    return conn.execute(text(sql), params)


def rows(conn, sql, **params):
    return [dict(r) for r in execute(conn, sql, **params).mappings()]


def one(conn, sql, **params):
    return next(iter(rows(conn, sql, **params)), None)


@contextmanager
def transaction():
    with engine.connect() as conn:
        if engine.dialect.name == "sqlite":
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


def initialize():
    with transaction() as c:
        if engine.dialect.name == "postgresql":
            c.exec_driver_sql("SELECT pg_advisory_xact_lock(487219)")
        c.exec_driver_sql("CREATE TABLE IF NOT EXISTS migrations (name TEXT PRIMARY KEY)")
        for path in sorted((ROOT / "studio/migrations").glob("*.sql")):
            if not one(c, "SELECT name FROM migrations WHERE name=:n", n=path.name):
                for statement in path.read_text().split(";"):
                    if statement.strip():
                        c.exec_driver_sql(statement)
                execute(c, "INSERT INTO migrations VALUES (:n)", n=path.name)


def audit(c, kind, subject, detail):
    execute(
        c,
        "INSERT INTO events VALUES (:id,:ts,:kind,:subject,:detail)",
        id=uid(),
        ts=now(),
        kind=kind,
        subject=subject,
        detail=detail[:1200],
    )


def heartbeat(name, data):
    with transaction() as c:
        execute(
            c,
            """INSERT INTO runtime VALUES (:id,:ts,:value) ON CONFLICT(id)
                   DO UPDATE SET ts=excluded.ts,value=excluded.value""",
            id=name,
            ts=now(),
            value=json.dumps(data),
        )


def grant(c, source_id, *, lock=False):
    suffix = " FOR UPDATE" if lock and engine.dialect.name == "postgresql" else ""
    return one(c, "SELECT * FROM sources WHERE id=:id" + suffix, id=source_id)


def capture_settings(c):
    ceiling = min(5, max(1, int(os.getenv("MAX_LIVE_SOURCES", "4"))))
    row = one(c, "SELECT value FROM runtime WHERE id='capture_settings'")
    config = json.loads(row["value"]) if row else {}
    return {
        "slots": min(ceiling, config.get("slots", ceiling)),
        "buffer_minutes": config.get("buffer_minutes", int(os.getenv("BUFFER_MINUTES", "15"))),
        "ceiling": ceiling,
    }


def allowed(source):
    return bool(source and not source["revoked"] and source["rights_note"] and source["grant_until"] > now())


def register(c, name, kind, game, locator, rights_note, grant_until, destinations, source_id=None):
    sid = source_id or uid()
    execute(
        c,
        """INSERT INTO sources VALUES (:id,:name,:kind,:game,:url,:note,:until,
                :targets,0,0,1,:version,:ts)""",
        id=sid,
        name=name,
        kind=kind,
        game=game,
        url=locator,
        note=rights_note,
        until=grant_until,
        targets=json.dumps(destinations),
        version=uid(),
        ts=now(),
    )
    audit(c, "Source registered", sid, name)
    return sid


def digest_file(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def import_file(path, source_id, title, *, epoch="file", offset_ms=0, expected_grant=None, alignment=None):
    digest = digest_file(path)
    key = hashlib.sha256(f"{source_id}/{epoch}/{offset_ms}/{digest}".encode()).hexdigest()
    folder = DATA / "assets"
    folder.mkdir(exist_ok=True)
    target = folder / (digest + ".mp4")
    with ExitStack() as cleanup:
        temp = None
        if not target.exists():
            temp = folder / (uid() + ".part")
            cleanup.callback(temp.unlink, missing_ok=True)
            shutil.copyfile(path, temp)
            if digest_file(temp) != digest:
                raise ValueError("Source changed during intake.")
        with transaction() as c:
            source = grant(c, source_id, lock=True)
            if not allowed(source) or (expected_grant and expected_grant != source["grant_version"]):
                raise ValueError("Source permission is missing, expired or revoked.")
            if source["kind"] == "live" and not source["active"]:
                raise ValueError("Live source is paused.")
            if temp is not None and not target.exists():
                os.replace(temp, target)
            previous = one(c, "SELECT id FROM jobs WHERE dedupe=:key", key=key)
            if previous:
                return previous["id"]
            jid = uid()
            execute(
                c,
                """INSERT INTO jobs VALUES (:id,:sid,:title,:asset,:digest,:epoch,:offset,
                    :key,'QUEUED',:ts,:ts,1,0,'',0,'{}','','{}','',:version)""",
                id=jid,
                sid=source_id,
                title=title,
                asset=target.name,
                digest=digest,
                epoch=epoch,
                offset=offset_ms,
                key=key,
                ts=now(),
                version=source["grant_version"],
            )
            audit(c, "Footage queued", jid, title)
            if alignment:
                execute(
                    c,
                    "INSERT INTO window_alignment VALUES (:id,:start,:duration)",
                    id=jid,
                    start=alignment[0],
                    duration=alignment[1],
                )
    return jid


def demo():
    path = ROOT / "fixtures/night-run.mp4"
    if not path.is_file():
        raise ValueError("Fixture is unavailable.")
    with transaction() as c:
        if not grant(c, "night-run"):
            register(
                c,
                "Night Run",
                "fixture",
                "Night Run",
                "",
                "Original procedural studio fixture. Internal review only.",
                4102444800,
                [],
                source_id="night-run",
            )
    return import_file(path, "night-run", "Night Run · Overpass lane change")


def claim():
    with transaction() as c:
        execute(
            c,
            """UPDATE jobs SET state='FAILED',reason='Worker retry limit reached',lease='',leased_until=0,
                 updated=:ts WHERE state='PROCESSING' AND leased_until<:ts AND attempts>=3""",
            ts=now(),
        )
        suffix = " FOR UPDATE OF j SKIP LOCKED" if engine.dialect.name == "postgresql" else ""
        job = one(
            c,
            """SELECT j.* FROM jobs j JOIN sources s ON s.id=j.source_id
                    LEFT JOIN source_dispatch d ON d.source_id=s.id
                    WHERE j.state='QUEUED' OR (j.state='PROCESSING' AND j.leased_until<:ts)
                    ORDER BY COALESCE(d.last_claim_ms,0),s.priority DESC,j.created,j.id LIMIT 1"""
            + suffix,
            ts=now(),
        )
        if job:
            lease = uid()
            execute(
                c,
                """UPDATE jobs SET state='PROCESSING', attempts=attempts+1,lease=:lease,
                    leased_until=:end,updated=:ts WHERE id=:id""",
                lease=lease,
                end=now() + 90,
                ts=now(),
                id=job["id"],
            )
            job.update(lease=lease, attempts=job["attempts"] + 1)
            execute(
                c,
                """INSERT INTO source_dispatch VALUES (:id,:t) ON CONFLICT(source_id)
                       DO UPDATE SET last_claim_ms=excluded.last_claim_ms""",
                id=job["source_id"],
                t=time.time_ns() // 1000000,
            )
            audit(c, "Analysis started", job["id"], f"Render attempt {job['attempts']}")
        return job


def enqueue_alternates(c, job, result):
    """Separate stable review jobs for distant moments in one authorized VOD."""
    if json.loads(job["options"]):
        return
    evidence = result["evidence"]
    length = evidence["source_probe"]["duration_ms"]
    for peak in evidence["signals"].get("ranked_peak_ms", [])[1:]:
        start, end = max(0, peak - 6500), min(length, peak + 4500)
        key = hashlib.sha256(f"{job['dedupe']}/event/{peak}".encode()).hexdigest()
        jid = uid()
        created = execute(
            c,
            """INSERT INTO jobs VALUES (:id,:sid,:title,:asset,:digest,:epoch,:offset,
              :key,'QUEUED',:ts,:ts,1,0,'',0,'{}','',:opts,'',:v) ON CONFLICT(dedupe) DO NOTHING""",
            id=jid,
            sid=job["source_id"],
            title=job["title"] + " · " + f"{peak // 60000}:{peak // 1000 % 60:02d}",
            asset=job["asset"],
            digest=job["digest"],
            epoch=job["epoch"],
            offset=job["offset_ms"],
            key=key,
            ts=now(),
            opts=json.dumps({"start_ms": start, "end_ms": end}),
            v=job["grant_version"],
        )
        if created.rowcount:
            audit(c, "Additional moment queued", jid, f"Source peak at {peak} ms · parent {job['id']}")
