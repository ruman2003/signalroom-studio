import json
import sqlite3
from contextlib import closing
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import Field

from . import store as db
from .contracts import Form
from .discovery import CATEGORIES, create_excerpt, current_grant, queue_backfill

router = APIRouter(prefix="/api/discovery-index")
eligible = """JOIN sources s ON s.id=a.source_id AND s.grant_version=a.grant_version AND s.revoked=0 AND s.grant_until>:ts"""


class Mark(Form):
    asset_id: str
    peak_ms: int = Field(ge=0)
    category: str
    observation: str = Field(min_length=4, max_length=360)


class Verdict(Form):
    decision: Literal["CONFIRMED", "DISMISSED", "UNCERTAIN"]
    note: str = Field(min_length=5, max_length=500)


def retained(c, aid):
    a = db.one(c, "SELECT * FROM discovery_assets WHERE id=:id", id=aid)
    if not a:
        raise HTTPException(404, "Indexed footage was not found.")
    j = db.one(c, "SELECT * FROM jobs WHERE id=:j", j=a["job_id"])
    current_grant(c, j, True)
    return a, j


def capture_summary():
    ledger = db.DATA / "capture/ledger.sqlite3"
    if not ledger.is_file():
        return []
    with closing(
        sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True, timeout=2)
    ) as c:
        c.row_factory = sqlite3.Row
        return [
            dict(x)
            for x in c.execute("""SELECT source AS source_id, MIN(received) AS first_received,
              MAX(received) AS last_received,COUNT(DISTINCT epoch) AS epochs,SUM(end_ms-start_ms) AS captured_ms,
              SUM(nbytes) AS received_bytes,SUM(CASE WHEN removed IS NULL THEN nbytes ELSE 0 END) AS ring_bytes,
              SUM(CASE WHEN delivered=0 THEN 1 ELSE 0 END) AS undelivered,
              (SELECT COUNT(*) FROM incident i WHERE i.source=g.source AND i.code='CAPTURE_DISCONTINUITY') AS gaps
              FROM segment g GROUP BY source""")
        ]


@router.get("")
def dashboard(
    source_id: str = "",
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    t = db.now()
    with db.engine.connect() as c:
        coverage = db.rows(
            c,
            """SELECT a.source_id,s.name,SUM(a.duration_ms) AS retained_ms,
          SUM(COALESCE(w.ms,0)) AS indexed_ms,COUNT(*) AS assets,SUM(COALESCE(w.n,0)) AS windows
          FROM discovery_assets a """
            + eligible
            + """ LEFT JOIN
          (SELECT asset_id,SUM(end_ms-start_ms) ms,COUNT(*) n FROM discovery_windows GROUP BY asset_id) w ON w.asset_id=a.id
          GROUP BY a.source_id,s.name ORDER BY s.name""",
            ts=t,
        )
        assets = db.rows(
            c,
            """SELECT a.*,j.title, w.start_utc_ms AS estimated_start_utc_ms FROM discovery_assets a """
            + eligible
            + """ JOIN jobs j ON j.id=a.job_id LEFT JOIN window_alignment w ON w.job_id=j.id
            WHERE (:sid='' OR a.source_id=:sid) ORDER BY j.created DESC,a.id LIMIT :n OFFSET :off""",
            ts=t,
            sid=source_id,
            n=limit,
            off=offset,
        )
        events = db.rows(
            c,
            """SELECT d.id,d.asset_id,d.job_id,d.peak_ms,d.category,d.status,d.reviewed,d.score,d.data,d.fingerprint,
                a.source_id,a.epoch,a.offset_ms,s.name,
                (SELECT COUNT(DISTINCT peer.source_id) FROM discovery_candidates p JOIN discovery_assets peer ON peer.id=p.asset_id
                  JOIN sources ps ON ps.id=peer.source_id AND ps.grant_version=peer.grant_version
                  WHERE p.category=d.category AND p.fingerprint=d.fingerprint AND ps.revoked=0 AND ps.grant_until>:ts
                  AND p.reviewed<>'DISMISSED') AS monitored_sources_in_cluster
                FROM discovery_candidates d JOIN discovery_assets a ON d.asset_id=a.id """
            + eligible
            + """ WHERE (:sid='' OR a.source_id=:sid) ORDER BY d.created DESC,d.score DESC,d.id LIMIT :n OFFSET :off""",
            ts=t,
            sid=source_id,
            n=limit,
            off=offset,
        )
        for event in events:
            event["evidence"] = json.loads(event.pop("data"))
        marks = db.rows(
            c,
            """SELECT m.*,a.job_id,a.source_id FROM discovery_marks m JOIN discovery_assets a ON a.id=m.asset_id """
            + eligible
            + " ORDER BY m.created DESC LIMIT 100",
            ts=t,
        )
        pending = db.rows(
            c,
            """SELECT j.id,j.title,b.state,b.error FROM jobs j JOIN sources s ON s.id=j.source_id
                LEFT JOIN discovery_backfill b ON b.job_id=j.id WHERE s.revoked=0 AND s.grant_until>:ts
                AND s.grant_version=j.grant_version AND NOT EXISTS(SELECT 1 FROM discovery_assets a WHERE
                a.source_id=j.source_id AND a.epoch=j.epoch AND a.offset_ms=j.offset_ms AND a.digest=j.digest AND
                (SELECT COALESCE(SUM(w.end_ms-w.start_ms),0) FROM discovery_windows w WHERE w.asset_id=a.id)=a.duration_ms)
                ORDER BY j.created DESC LIMIT 50""",
            ts=t,
        )
        permitted = {
            r["id"]
            for r in db.rows(
                c, "SELECT id FROM sources WHERE revoked=0 AND grant_until>:ts", ts=t
            )
        }
        transitions = db.rows(
            c,
            """SELECT tr.source_id,tr.state,tr.effective_ms,tr.notified_ms FROM stream_transitions tr
                       JOIN sources s ON s.id=tr.source_id AND s.grant_version=tr.grant_version AND s.revoked=0
                       AND s.grant_until>:ts ORDER BY tr.effective_ms DESC LIMIT 100""",
            ts=t,
        )
    return {
        "coverage": coverage,
        "assets": assets,
        "events": events,
        "marks": marks,
        "pending": pending,
        "capture": [r for r in capture_summary() if r["source_id"] in permitted],
        "transitions": transitions,
        "categories": CATEGORIES,
    }


@router.get("/assets/{aid}")
def asset_detail(aid: str, offset: int = Query(0, ge=0)):
    with db.transaction() as c:
        a, j = retained(c, aid)
        items = db.rows(
            c,
            "SELECT * FROM discovery_windows WHERE asset_id=:a ORDER BY start_ms LIMIT 100 OFFSET :off",
            a=aid,
            off=offset,
        )
    for row in items:
        row["features"] = json.loads(row["features"])
    return {
        "asset": a,
        "windows": items,
        "original_available": (db.DATA / "assets" / j["asset"]).is_file(),
    }


@router.post("/marks")
def mark(body: Mark):
    if body.category not in CATEGORIES:
        raise ValueError("Unknown event category.")
    with db.transaction() as c:
        a, j = retained(c, body.asset_id)
        if body.peak_ms >= a["duration_ms"]:
            raise ValueError("Mark falls outside the source time range.")
        found = db.one(
            c,
            """SELECT id FROM discovery_candidates WHERE asset_id=:a AND category=:k
                      AND peak_ms BETWEEN :lo AND :hi AND reviewed<>'DISMISSED' LIMIT 1""",
            a=a["id"],
            k=body.category,
            lo=body.peak_ms - 2000,
            hi=body.peak_ms + 2000,
        )
        mid = db.uid()
        db.execute(
            c,
            "INSERT INTO discovery_marks VALUES (:id,:a,:p,:k,:txt,:s,:ts,NULL)",
            id=mid,
            a=a["id"],
            p=body.peak_ms,
            k=body.category,
            txt=body.observation,
            s="MATCHED" if found else "MISSED",
            ts=db.now(),
        )
        db.audit(
            c,
            "Discovery mark",
            j["id"],
            body.category + " at " + str(body.peak_ms) + " ms",
        )
    return {"id": mid, "matched": bool(found)}


@router.post("/marks/{mid}/draft")
def recover_mark(mid: str):
    with db.transaction() as c:
        m = db.one(c, "SELECT * FROM discovery_marks WHERE id=:id", id=mid)
        if not m:
            raise HTTPException(404, "Mark not found.")
        a, j = retained(c, m["asset_id"])
        if not (db.DATA / "assets" / j["asset"]).is_file():
            raise ValueError(
                "Original is unavailable; recover the retained source first."
            )
        peak = m["peak_ms"]
        jid = create_excerpt(
            c,
            a,
            max(0, peak - 12000),
            min(a["duration_ms"], peak + 8000),
            peak,
            f"manual/{a['id']}/{peak}",
            j["title"] + " · marked moment",
        )
        db.execute(
            c, "UPDATE discovery_marks SET draft_id=:j WHERE id=:id", j=jid, id=mid
        )
    return {"id": jid}


@router.post("/candidates/{cid}")
def adjudicate(cid: str, body: Verdict):
    with db.transaction() as c:
        row = db.one(c, "SELECT * FROM discovery_candidates WHERE id=:id", id=cid)
        if not row:
            raise HTTPException(404, "Candidate not found.")
        _, job = retained(c, row["asset_id"])
        db.execute(
            c,
            "UPDATE discovery_candidates SET reviewed=:s,note=:note WHERE id=:id",
            s=body.decision,
            note=body.note,
            id=cid,
        )
        db.audit(
            c, "Candidate " + body.decision.lower(), job["id"], cid + " " + body.note
        )
    return {"id": cid, "decision": body.decision}


@router.post("/candidates/{cid}/draft")
def draft(cid: str):
    with db.transaction() as c:
        r = db.one(c, "SELECT * FROM discovery_candidates WHERE id=:id", id=cid)
        if not r or r["reviewed"] == "DISMISSED":
            raise ValueError("Selected candidate unavailable.")
        a, j = retained(c, r["asset_id"])
        e = json.loads(r["data"])
        if not (db.DATA / "assets" / j["asset"]).is_file():
            raise ValueError("Source bytes unavailable.")
        jid = create_excerpt(
            c,
            a,
            e["start_ms"],
            e["end_ms"],
            e["peak_ms"],
            "discovery/" + cid,
            j["title"] + " · discovery",
        )
    return {"id": jid}


@router.post("/backfill/{jid}")
def backfill(jid: str):
    queue_backfill(jid)
    return {"state": "QUEUED"}


@router.get("/jobs/{jid}/revisions")
def revisions(jid: str):
    with db.engine.connect() as c:
        j = db.one(c, "SELECT * FROM jobs WHERE id=:id", id=jid)
        if not j:
            raise HTTPException(404, "Unknown job")
        current_grant(c, j)
        return db.rows(
            c,
            "SELECT revision,created FROM render_history WHERE job_id=:id ORDER BY revision DESC",
            id=jid,
        )


@router.get("/jobs/{jid}/revisions/{revision}/{kind}")
def revision_file(
    jid: str, revision: int, kind: Literal["video", "poster", "captions", "evidence"]
):
    from fastapi.responses import FileResponse
    from pathlib import Path

    with db.engine.connect() as c:
        j = db.one(c, "SELECT * FROM jobs WHERE id=:id", id=jid)
        if not j:
            raise HTTPException(404, "Unknown job")
        current_grant(c, j)
        row = db.one(
            c,
            "SELECT folder,result FROM render_history WHERE job_id=:id AND revision=:v",
            id=jid,
            v=revision,
        )
    if not row or Path(row["folder"]).name != row["folder"]:
        raise HTTPException(404, "Unknown revision")
    r = json.loads(row["result"])
    name = {"captions": "captions.srt", "evidence": "evidence.json"}.get(
        kind, r.get(kind)
    )
    if not name or Path(name).name != name:
        raise HTTPException(404, "Missing artifact")
    path = db.DATA / "renders" / jid / row["folder"] / name
    if not path.is_file():
        raise HTTPException(404, "Missing artifact")
    return FileResponse(path, headers={"Cache-Control": "private, no-store"})
