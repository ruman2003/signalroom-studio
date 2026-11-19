"""Discover live and completed broadcasts from official metadata and queue explicitly licensed originals."""

import os
import re

import httpx
from fastapi import APIRouter, HTTPException

from . import store as db
from .capture import download_url
from .contracts import Form

router = APIRouter(prefix="/api/youtube-watch")
VIDEO = re.compile(r"[A-Za-z0-9_-]{11}")
KINDS = ("live", "completed")


def request(resource, params):
    response = httpx.get(
        "https://www.googleapis.com/youtube/v3/" + resource,
        params=params,
        headers={"X-Goog-Api-Key": os.environ["YOUTUBE_DATA_API_KEY"]},
        timeout=15,
        follow_redirects=False,
    )
    response.raise_for_status()
    return response.json()


def scan_once(transport=request):
    if not os.getenv("YOUTUBE_DATA_API_KEY"):
        return False
    with db.transaction() as c:
        for kind in KINDS:
            db.execute(
                c,
                "INSERT INTO youtube_scans VALUES (:k,'',0,'WAITING','') ON CONFLICT DO NOTHING",
                k=kind,
            )
        suffix = (
            " FOR UPDATE SKIP LOCKED" if db.engine.dialect.name == "postgresql" else ""
        )
        scan = db.one(
            c,
            "SELECT * FROM youtube_scans WHERE next_poll<=:t ORDER BY next_poll,kind LIMIT 1"
            + suffix,
            t=db.now(),
        )
        if not scan:
            return False
        lease = db.uid()
        kind = scan["kind"]
        db.execute(
            c,
            "UPDATE youtube_scans SET lease=:l,next_poll=:t WHERE kind=:k",
            l=lease,
            t=db.now() + 120,
            k=kind,
        )
    interval = max(900, int(os.getenv("YOUTUBE_SCAN_INTERVAL_SECONDS", "3600")))
    params = {
        "part": "snippet",
        "type": "video",
        "eventType": kind,
        "q": os.getenv("YOUTUBE_DISCOVERY_QUERY", "GTA VI|GTA 6"),
        "maxResults": 50,
        "order": "date" if kind == "completed" else "viewCount",
    }
    if scan["token"]:
        params["pageToken"] = scan["token"]
    token = scan["token"]
    items = []
    try:
        page = transport("search", params)
        ids = [
            x["id"]["videoId"]
            for x in page["items"]
            if VIDEO.fullmatch(x.get("id", {}).get("videoId", ""))
        ]
        records = (
            transport(
                "videos",
                {
                    "part": "snippet,liveStreamingDetails,statistics",
                    "id": ",".join(ids),
                },
            )["items"]
            if ids
            else []
        )
        for item in records:
            video = item["id"]
            live = item.get("liveStreamingDetails", {})
            if video not in ids or not live.get("actualStartTime"):
                continue
            snippet = item["snippet"]
            items.append(
                dict(
                    v=video,
                    channel=snippet["channelId"],
                    creator=snippet["channelTitle"][:160],
                    title=snippet["title"][:240],
                    start=live["actualStartTime"],
                    end=live.get("actualEndTime", ""),
                    views=int(item.get("statistics", {}).get("viewCount", 0)),
                    t=db.now(),
                    chat=live.get("activeLiveChatId", ""),
                )
            )
        token = page.get("nextPageToken", "") if kind == "completed" else ""
        status = "OK"
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        code = getattr(getattr(exc, "response", None), "status_code", None)
        status = f"HTTP_{code}" if code else "PROVIDER_UNAVAILABLE"
        if code == 400:
            token = ""
        if code in (401, 403, 429):
            interval = max(interval, 21600)
        items = []
    with db.transaction() as c:
        if not db.execute(
            c,
            "UPDATE youtube_scans SET lease='',status=:s,token=:p,next_poll=:t WHERE kind=:k AND lease=:l",
            s=status,
            p=token,
            t=db.now() + interval,
            k=kind,
            l=lease,
        ).rowcount:
            return True
        for item in items:
            db.execute(
                c,
                """INSERT INTO youtube_catalog VALUES (:v,:channel,:creator,:title,:start,:end,:views,:t)
               ON CONFLICT(video_id) DO UPDATE SET creator=excluded.creator,title=excluded.title,ended=excluded.ended,
               views=excluded.views,updated=excluded.updated""",
                **item,
            )
            if item["chat"] and not item["end"]:
                db.execute(
                    c,
                    "INSERT INTO youtube_chats VALUES (:v,:chat,'',0,'WAITING','') ON CONFLICT DO NOTHING",
                    v=item["v"],
                    chat=item["chat"],
                )
        db.execute(
            c,
            "DELETE FROM youtube_chats WHERE video_id IN (SELECT video_id FROM youtube_catalog WHERE updated<:old OR ended<>'')",
            old=db.now() - 86400,
        )
        db.execute(
            c,
            "DELETE FROM youtube_catalog WHERE updated<:old AND NOT EXISTS(SELECT 1 FROM archive_links WHERE video_id=youtube_catalog.video_id)",
            old=db.now() - 28 * 86400,
        )
    return True


@router.get("")
def catalog():
    import json

    radar_path = db.DATA / "youtube-radar.json"
    with db.engine.connect() as c:
        return {
            "radar": json.loads(radar_path.read_text(encoding="utf-8"))
            if radar_path.exists()
            else None,
            "configured": bool(os.getenv("YOUTUBE_DATA_API_KEY")),
            "scans": db.rows(
                c, "SELECT kind,status,next_poll FROM youtube_scans ORDER BY kind"
            ),
            "videos": db.rows(
                c,
                """SELECT y.*,a.state,a.job_id,a.reason FROM youtube_catalog y LEFT JOIN archive_links a
                        ON a.video_id=y.video_id ORDER BY ended DESC,started DESC LIMIT 200""",
            ),
            "sources": db.rows(
                c,
                "SELECT id,name FROM sources WHERE kind='url' AND revoked=0 AND grant_until>:t ORDER BY name",
                t=db.now(),
            ),
        }


class ArchivePermission(Form):
    source_id: str
    confirmed_original: bool


@router.post("/{video}/archive")
def authorize(video: str, body: ArchivePermission):
    with db.transaction() as c:
        item = db.one(c, "SELECT * FROM youtube_catalog WHERE video_id=:v", v=video)
        if not item or not item["ended"]:
            raise HTTPException(409, "A confirmed completed broadcast is required.")
        source = db.grant(c, body.source_id, lock=True)
        if (
            not body.confirmed_original
            or not db.allowed(source)
            or source["kind"] != "url"
        ):
            raise HTTPException(
                403, "Select the permitted original recording for this exact broadcast."
            )
        db.execute(
            c,
            """INSERT INTO archive_links VALUES (:v,:s,:g,NULL,'QUEUED','',0,0,'') ON CONFLICT(video_id)
           DO UPDATE SET source_id=excluded.source_id,grant_version=excluded.grant_version,state='QUEUED',attempts=0,
           lease='',until_ts=0,reason='' WHERE archive_links.state='FAILED'""",
            v=video,
            s=source["id"],
            g=source["grant_version"],
        )
        db.audit(c, "Licensed archive selected", video, source["id"])
    return {"video_id": video}


def archive_once(fetch=download_url):
    with db.transaction() as c:
        suffix = (
            " FOR UPDATE SKIP LOCKED" if db.engine.dialect.name == "postgresql" else ""
        )
        item = db.one(
            c,
            """SELECT a.*,y.title FROM archive_links a JOIN youtube_catalog y ON y.video_id=a.video_id
                   WHERE state IN ('QUEUED','WORKING') AND until_ts<:t ORDER BY attempts,
                   COALESCE((SELECT score FROM youtube_priorities p WHERE p.video_id=a.video_id),0) DESC,
                   a.video_id LIMIT 1"""
            + suffix,
            t=db.now(),
        )
        if not item:
            return False
        lease = db.uid()
        db.execute(
            c,
            "UPDATE archive_links SET state='WORKING',lease=:l,until_ts=:t,attempts=attempts+1 WHERE video_id=:v",
            l=lease,
            t=db.now()
            + max(1800, int(os.getenv("MEDIA_FETCH_TIMEOUT_SECONDS", "300")) + 600),
            v=item["video_id"],
        )
        src = db.grant(c, item["source_id"])
    path = db.DATA / (lease + ".mp4")
    job = None
    try:
        if not db.allowed(src) or src["grant_version"] != item["grant_version"]:
            raise ValueError("Source grant changed")
        if item["attempts"] >= 3:
            raise ValueError("Archive retry limit")
        fetch(src["locator"].replace("{video_id}", item["video_id"]), path)
        job = import_archive(path, item)
        state, reason = "INDEX_QUEUED", ""
    except (OSError, ValueError, RuntimeError) as exc:
        state, reason = "FAILED", type(exc).__name__
    finally:
        path.unlink(missing_ok=True)
    with db.transaction() as c:
        db.execute(
            c,
            "UPDATE archive_links SET job_id=:j,state=:s,reason=:r,lease='',until_ts=0 WHERE video_id=:v AND lease=:l",
            j=job,
            s=state,
            r=reason,
            v=item["video_id"],
            l=lease,
        )
    return True


def import_archive(path, item, segment_seconds=1800):
    """Queue one source-backed job per part of a long authorized recording."""
    import csv
    import tempfile
    from pathlib import Path
    from .capture_net import probe_file
    from .editor_io import ffmpeg, local, execute

    def ingest(part, offset):
        return db.import_file(
            part,
            item["source_id"],
            item["title"][:120],
            epoch="youtube-" + item["video_id"],
            offset_ms=offset,
            expected_grant=item["grant_version"],
        )

    if float(probe_file(path)["format"]["duration"]) <= segment_seconds:
        return ingest(path, 0)
    with tempfile.TemporaryDirectory(dir=db.DATA, prefix="archive-parts-") as temp:
        root = Path(temp)
        execute(
            ffmpeg(
                *local(path),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                "-c",
                "copy",
                "-f",
                "segment",
                "-avoid_negative_ts",
                "disabled",
                "-segment_time",
                str(segment_seconds),
                "-reset_timestamps",
                "1",
                "-segment_list",
                "parts.csv",
                "-segment_list_type",
                "csv",
                "part-%06d.mp4",
            ),
            cwd=root,
            timeout=3600,
        )
        first = None
        with (root / "parts.csv").open(newline="") as manifest:
            for name, start, end in csv.reader(manifest):
                if not re.fullmatch(r"part-\d{6}\.mp4", name) or float(end) <= float(
                    start
                ):
                    raise ValueError("Invalid archive segment manifest")
                jid = ingest(root / name, round(float(start) * 1000))
                first = first or jid
        if not first:
            raise ValueError("Archive has no decodable segments")
        return first
