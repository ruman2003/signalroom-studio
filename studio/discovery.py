"""Source-relative coverage and append-only detector evidence. Every completed window includes negative results."""

import hashlib
import json

from . import store as db
from .editor_io import probe

WINDOW_MS = 20000
CATEGORIES = (
    "world_detail",
    "novel_mechanic",
    "physics_surprise",
    "NPC_behavior",
    "police_or_tracker_mechanic",
    "in_game_recognition",
    "map_graphics_environment",
    "glitch_or_bug",
    "secret_or_unusual_interaction",
    "first_time_discovery",
    "launch_reaction",
    "stunt_or_clutch",
    "creator_emotion",
)


def current_grant(c, job, lock=False):
    source = db.grant(c, job["source_id"], lock=lock)
    if not db.allowed(source) or source["grant_version"] != job["grant_version"]:
        raise ValueError("The source grant has expired or changed.")
    return source


def asset_key(job):
    values = [
        job[k] for k in ("source_id", "grant_version", "epoch", "offset_ms", "digest")
    ]
    return hashlib.sha256(
        json.dumps(values, separators=(",", ":")).encode()
    ).hexdigest()


def windows(length):
    for start in range(0, length, WINDOW_MS):
        yield start, min(start + WINDOW_MS, length)


def index_asset(job, path, *, cues=(), chat=(), fence=None):
    from .world_analysis import index_features

    aid = asset_key(job)
    with db.engine.connect() as c:
        current_grant(c, job)
        asset = db.one(c, "SELECT duration_ms FROM discovery_assets WHERE id=:a", a=aid)
    length = asset["duration_ms"] if asset else probe(path).duration_ms
    with db.transaction() as c:
        current_grant(c, job, True)
        if fence:
            fence(c)
        db.execute(
            c,
            """INSERT INTO discovery_assets VALUES (:a,:j,:s,:v,:e,:o,:d,:l)
                   ON CONFLICT(id) DO NOTHING""",
            a=aid,
            j=job["id"],
            s=job["source_id"],
            v=job["grant_version"],
            e=job["epoch"],
            o=job["offset_ms"],
            d=job["digest"],
            l=length,
        )
        indexed = {
            r["start_ms"]
            for r in db.rows(
                c, "SELECT start_ms FROM discovery_windows WHERE asset_id=:a", a=aid
            )
        }
    for start, end in windows(length):
        if start in indexed:
            continue
        with db.engine.connect() as c:
            current_grant(c, job)
            if fence:
                fence(c)
        scan = index_features(
            path,
            start,
            end,
            cues=[x for x in cues if x["start_ms"] < end and x["end_ms"] > start],
            chat=[x for x in chat if start <= x["source_ms"] < end],
        )
        with db.transaction() as c:
            current_grant(c, job, True)
            if fence:
                fence(c)
            inserted = db.execute(
                c,
                """INSERT INTO discovery_windows VALUES (:a,:s,:e,:f,:t)
                       ON CONFLICT(asset_id,start_ms) DO NOTHING""",
                a=aid,
                s=start,
                e=end,
                f=json.dumps(scan["features"], allow_nan=False),
                t=db.now(),
            ).rowcount
            if inserted:
                for candidate in scan["candidates"]:
                    peak = candidate["peak_ms"]
                    if (
                        not start <= peak < end
                        or candidate["category"] not in CATEGORIES
                    ):
                        raise ValueError(
                            "Invalid discovery evidence coordinates or category"
                        )
                    db.execute(
                        c,
                        """INSERT INTO discovery_candidates (id,asset_id,job_id,window_ms,peak_ms,
                         category,status,fingerprint,score,data,created) VALUES
                         (:id,:a,:j,:w,:p,:k,:s,:f,:rank,:data,:t) ON CONFLICT DO NOTHING""",
                        id=db.uid(),
                        a=aid,
                        j=job["id"],
                        w=start,
                        p=peak,
                        k=candidate["category"],
                        s=candidate["status"],
                        f=candidate["fingerprint"],
                        rank=candidate.get("rank_score", 0),
                        data=json.dumps(candidate, allow_nan=False),
                        t=db.now(),
                    )
    return aid


def select_event(aid, options):
    params = {
        "a": aid,
        "start": options.get("start_ms") or 0,
        "end": options.get("end_ms") or 2**55,
    }
    if options.get("markers_ms"):
        params["start"] = max(params["start"], min(options["markers_ms"]) - 450)
        params["end"] = min(params["end"], max(options["markers_ms"]) + 451)
    with db.engine.connect() as c:
        r = db.one(
            c,
            """SELECT * FROM discovery_candidates WHERE asset_id=:a AND peak_ms>=:start AND peak_ms<:end
                  AND reviewed<>'DISMISSED' AND status<>'NOT_SHOWN' ORDER BY score DESC,peak_ms,id LIMIT 1""",
            **params,
        )
    return r


def create_excerpt(c, asset, start, end, peak, key, label):
    parent = db.one(c, "SELECT * FROM jobs WHERE id=:j", j=asset["job_id"])
    current_grant(c, parent, True)
    jid = db.uid()
    db.execute(
        c,
        """INSERT INTO jobs VALUES (:id,:sid,:title,:asset,:digest,:epoch,:offset,
              :key,'QUEUED',:ts,:ts,1,0,'',0,'{}','',:opts,'',:v) ON CONFLICT(dedupe) DO NOTHING""",
        id=jid,
        sid=parent["source_id"],
        title=label[:120],
        asset=parent["asset"],
        digest=parent["digest"],
        epoch=parent["epoch"],
        offset=parent["offset_ms"],
        key=key,
        ts=db.now(),
        opts=json.dumps({"start_ms": start, "end_ms": end, "markers_ms": [peak]}),
        v=parent["grant_version"],
    )
    return db.one(c, "SELECT id FROM jobs WHERE dedupe=:key", key=key)["id"]


def queue_backfill(jid):
    with db.transaction() as c:
        job = db.one(c, "SELECT * FROM jobs WHERE id=:j", j=jid)
        if not job:
            raise ValueError("Unknown source job.")
        current_grant(c, job, True)
        db.execute(
            c,
            """INSERT INTO discovery_backfill VALUES (:j,'QUEUED','',0,0,'')
                  ON CONFLICT(job_id) DO UPDATE SET state='QUEUED',lease='',until_ts=0,attempts=0,error=''
                  WHERE discovery_backfill.state IN ('FAILED','COMPLETE')""",
            j=jid,
        )


def backfill_once():
    from .worker import log

    with db.transaction() as c:
        suffix = (
            " FOR UPDATE SKIP LOCKED" if db.engine.dialect.name == "postgresql" else ""
        )
        db.execute(
            c,
            "UPDATE discovery_backfill SET state='FAILED',error='Lease retry limit' WHERE state='WORKING' AND until_ts<:t AND attempts>=3",
            t=db.now(),
        )
        task = db.one(
            c,
            """SELECT * FROM discovery_backfill WHERE state='QUEUED' OR
                  (state='WORKING' AND until_ts<:t AND attempts<3) ORDER BY attempts,job_id LIMIT 1"""
            + suffix,
            t=db.now(),
        )
        if not task:
            return False
        job = db.one(c, "SELECT * FROM jobs WHERE id=:j", j=task["job_id"])
        lease = db.uid()
        db.execute(
            c,
            "UPDATE discovery_backfill SET state='WORKING',lease=:l,until_ts=:u,attempts=attempts+1 WHERE job_id=:j",
            l=lease,
            u=db.now() + 900,
            j=job["id"],
        )

    def fence(c):
        if not db.execute(
            c,
            "UPDATE discovery_backfill SET until_ts=:u WHERE job_id=:j AND lease=:l AND until_ts>:t",
            u=db.now() + 900,
            t=db.now(),
            j=job["id"],
            l=lease,
        ).rowcount:
            raise ValueError("Backfill lease changed.")

    try:
        with db.engine.connect() as c:
            current_grant(c, job)
        path = db.DATA / "assets" / job["asset"]
        if not path.is_file() or db.digest_file(path) != job["digest"]:
            raise ValueError("Retained source bytes unavailable or changed.")
        options = json.loads(job["options"])
        cues = options.get("caption_cues", [])
        if not cues:
            import os

            if os.getenv("ASR_MODEL_PATH"):
                from .speech import captions

                cues = captions(path)
        from .chat import signals_for

        index_asset(job, path, cues=cues, chat=signals_for(job), fence=fence)
        state, reason = "COMPLETE", ""
    except Exception as exc:
        log.warning("Index recovery stopped for %s (%s)", job["id"], type(exc).__name__)
        state, reason = (
            "FAILED",
            str(exc)[:160] if isinstance(exc, ValueError) else type(exc).__name__,
        )
    with db.transaction() as c:
        db.execute(
            c,
            "UPDATE discovery_backfill SET state=:s,error=:e,lease='',until_ts=0 WHERE job_id=:j AND lease=:l",
            s=state,
            e=reason,
            j=job["id"],
            l=lease,
        )
    return True
