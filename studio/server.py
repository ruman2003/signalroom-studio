"""Owner console and media API. Use python -m studio for the loopback pilot."""

import hashlib
import hmac
import json
import os
import secrets
import tempfile
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from . import store as db
from .contracts import CaptureSettings, ImportURL, Login, Publish, Review, Source, SourceAction

PRODUCTION = os.getenv("APP_ENV", "development") == "production"
SECRET = os.getenv("DASHBOARD_TOKEN") or secrets.token_urlsafe(40)
LOCAL = {"127.0.0.1", "::1", "localhost"}
ATTEMPTS = deque(maxlen=30)
STATIC = db.ROOT / "studio/static"


@asynccontextmanager
async def lifespan(app):
    if PRODUCTION and len(os.getenv("DASHBOARD_TOKEN", "")) < 32:
        raise RuntimeError("Production requires a dashboard token of at least 32 characters")
    db.initialize()
    yield


app = FastAPI(title="Signalroom", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def fail(message, status=400):
    raise HTTPException(status, message)


def session(expiry):
    sig = hmac.new(SECRET.encode(), str(expiry).encode(), hashlib.sha256).hexdigest()
    return str(expiry) + "." + sig


def valid(cookie):
    try:
        ts = int(cookie.split(".")[0])
        return db.now() < ts <= db.now() + 43200 and hmac.compare_digest(session(ts), cookie)
    except (ValueError, TypeError, AttributeError):
        return False


def local(request):
    return bool(
        not PRODUCTION
        and request.client
        and request.client.host in LOCAL
        and request.url.hostname in LOCAL
        and not request.headers.get("x-forwarded-for")
    )


@app.middleware("http")
async def security(request, call_next):
    path = request.url.path
    if not PRODUCTION and request.url.hostname not in LOCAL:
        return JSONResponse({"detail": "Use the loopback studio address."}, status_code=403)
    if path == "/api/upload":
        length = request.headers.get("content-length", "")
        if not length.isdigit() or int(length) > (int(os.getenv("MAX_UPLOAD_MB", "500")) + 1) * 1024**2:
            return JSONResponse({"detail": "Upload size unavailable or above limit."}, status_code=413)
    if request.method not in {"GET", "HEAD", "OPTIONS"} and path != "/hooks/twitch":
        origin = request.headers.get("origin")
        if request.headers.get("x-studio-action") != "owner" or (
            origin and urlsplit(origin).netloc != request.headers.get("host")
        ):
            return JSONResponse({"detail": "Invalid request origin."}, status_code=403)
    if (
        path.startswith("/api/")
        and path != "/api/session"
        and not valid(request.cookies.get("studio_session"))
    ):
        return JSONResponse({"detail": "Sign in to the studio."}, status_code=401)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    if path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(ValueError)
async def invalid(request, exc):
    return JSONResponse({"detail": str(exc)[:300]}, status_code=422)


@app.post("/api/session")
def login(request: Request, body: Login):
    if not (body.token == "loopback" and local(request)):
        if len(ATTEMPTS) >= 10 and ATTEMPTS[-10] > time.monotonic() - 60:
            fail("Too many attempts. Try again in one minute.", 429)
        if not hmac.compare_digest(body.token.encode(), SECRET.encode()):
            ATTEMPTS.append(time.monotonic())
            fail("Enter the owner access token.", 401)
    response = JSONResponse({"ok": True})
    response.set_cookie(
        "studio_session",
        session(db.now() + 43200),
        httponly=True,
        secure=PRODUCTION,
        samesite="strict",
        max_age=43200,
    )
    return response


@app.get("/api/session")
def session_status(request: Request):
    return {"signed_in": valid(request.cookies.get("studio_session")), "local": local(request)}


@app.get("/healthz")
def health():
    with db.engine.connect() as c:
        db.one(c, "SELECT 1 AS healthy")
    return {"status": "up"}


@app.post("/hooks/twitch")
async def twitch_event(request: Request):
    from .chat import receive

    payload = bytearray()
    async for chunk in request.stream():
        if len(payload) + len(chunk) > 65536:
            fail("Notification too large", 413)
        payload.extend(chunk)
    try:
        challenge = receive(request.headers, bytes(payload))
    except PermissionError:
        fail("Notification authorization failed", 403)
    except (KeyError, ValueError, TypeError):
        fail("Invalid notification")
    return PlainTextResponse(challenge) if challenge is not None else Response(status_code=204)


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")

ROLES = [
    "Source & rights",
    "Event scout",
    "Context analyst",
    "Story editor",
    "Spatial editor",
    "Editorial supervisor",
    "Copy & hooks",
    "YouTube publisher",
    "Instagram publisher",
    "Workflow controller",
    "Cloud operations",
    "Storage lifecycle",
    "Analytics collector",
    "Audience experiments",
    "Policy coordinator",
]


def source_summary(s):
    return {
        **{
            k: s[k]
            for k in (
                "id",
                "name",
                "game",
                "kind",
                "grant_until",
                "active",
                "revoked",
                "priority",
                "rights_note",
            )
        },
        "permitted": db.allowed(s),
        "destinations": json.loads(s["destinations"]),
    }


def job_summary(j):
    res = json.loads(j["result"])
    return {
        **{
            k: j[k]
            for k in (
                "id",
                "source_id",
                "title",
                "state",
                "created",
                "updated",
                "version",
                "attempts",
                "reason",
                "epoch",
                "offset_ms",
            )
        },
        **{k: res.get(k) for k in ("duration_ms", "start_ms", "end_ms", "hard_qc_passed")},
        "has_video": bool(res.get("video")),
        "has_poster": bool(res.get("poster")),
    }


@app.get("/api/overview")
def overview():
    with db.engine.connect() as c:
        settings = db.capture_settings(c)
        jobs = db.rows(c, "SELECT * FROM jobs ORDER BY created DESC,id DESC LIMIT 200")
        sources = db.rows(c, "SELECT * FROM sources ORDER BY created DESC,id")
        runtime = db.rows(c, "SELECT * FROM runtime")
        events = db.rows(c, "SELECT * FROM events ORDER BY ts DESC,id DESC LIMIT 60")
        intents = db.rows(
            c,
            "SELECT id,job_id,platform,state,account_id,created,next_run,payload FROM intents ORDER BY created DESC LIMIT 100",
        )
        for intent in intents:
            private = json.loads(intent.pop("payload"))
            intent.update(
                {k: private.get(k) for k in ("reason", "remote_id", "visibility", "container_id", "proof")}
            )
        obs = db.rows(c, "SELECT intent_id,ts,data FROM observations ORDER BY ts DESC LIMIT 50")
        counts = {
            r["state"]: r["n"] for r in db.rows(c, "SELECT state,COUNT(*) AS n FROM jobs GROUP BY state")
        }
    return {
        "jobs": list(map(job_summary, jobs)),
        "sources": list(map(source_summary, sources)),
        "counts": counts,
        "runtime": {r["id"]: {"ts": r["ts"], "value": json.loads(r["value"])} for r in runtime},
        "activity": events,
        "intents": intents,
        "metrics": [{**r, "data": json.loads(r["data"])} for r in obs],
        "mode": os.getenv("APPROVAL_MODE", "DRAFT_ONLY"),
        "roles": ROLES,
        "now": db.now(),
        "capacity": settings["slots"],
        "capture_settings": settings,
        "destinations": {
            p: bool(os.getenv(p.upper() + "_ACCESS_TOKEN") or os.getenv(p.upper() + "_OAUTH_FILE"))
            for p in ("youtube", "instagram")
        },
        "local": not PRODUCTION,
    }


@app.post("/api/sources", status_code=201)
def new_source(body: Source):
    if body.grant_until <= db.now():
        fail("Permission must have a future expiry.")
    locator = body.locator
    if body.kind in ("live", "url") and not (body.kind == "live" and locator == "spool"):
        from .capture_net import validate_url

        validate_url(locator)
    sid = db.uid()
    with db.transaction() as c:
        db.register(
            c,
            body.name,
            body.kind,
            body.game,
            "spool://" + sid if locator == "spool" else locator,
            body.rights_note,
            body.grant_until,
            body.destinations,
            source_id=sid,
        )
    return {"id": sid}


@app.get("/api/specialists/{role}")
def specialist(role: str):
    from .inspection import inspect_role

    return inspect_role(role)


@app.post("/api/sources/{sid}")
def change_source(sid: str, body: SourceAction):
    with db.transaction() as c:
        if db.engine.dialect.name == "postgresql":
            c.exec_driver_sql("SELECT pg_advisory_xact_lock(487220)")
        s = db.grant(c, sid, lock=True)
        if not s:
            fail("Unknown source", 404)
        if body.action == "start":
            if s["kind"] != "live" or not db.allowed(s):
                fail("An active live-capture grant is required.", 409)
            n = db.one(
                c,
                "SELECT COUNT(*) AS n FROM sources WHERE kind='live' AND active=1 AND revoked=0 AND grant_until>:ts",
                ts=db.now(),
            )["n"]
            if not s["active"] and n >= db.capture_settings(c)["slots"]:
                fail("Configured live-source capacity reached.", 409)
            db.execute(c, "UPDATE sources SET active=1 WHERE id=:id", id=sid)
        elif body.action == "pause":
            db.execute(c, "UPDATE sources SET active=0 WHERE id=:id", id=sid)
        elif body.action == "revoke":
            db.execute(
                c, "UPDATE sources SET revoked=1,active=0,grant_version=:v WHERE id=:id", v=db.uid(), id=sid
            )
        else:
            db.execute(
                c, "UPDATE sources SET priority=:p WHERE id=:id", p=1 if s["priority"] == 2 else 2, id=sid
            )
        db.audit(c, "Source " + body.action, sid, s["name"])
    return {"ok": True}


@app.get("/api/discovery")
def discover(game_id: str = ""):
    from .capture_discovery import discover_streams

    return discover_streams(game_id=game_id or None)


@app.post("/api/settings/capture")
def set_capture_settings(body: CaptureSettings):
    with db.transaction() as c:
        if body.slots > db.capture_settings(c)["ceiling"]:
            fail("The host configuration limits concurrent sources.", 409)
        db.execute(
            c,
            """INSERT INTO runtime VALUES ('capture_settings',:ts,:v) ON CONFLICT(id)
                     DO UPDATE SET ts=excluded.ts,value=excluded.value""",
            ts=db.now(),
            v=body.model_dump_json(),
        )
        db.audit(
            c, "Capture settings updated", "studio", f"{body.slots} slots, {body.buffer_minutes} minute ring"
        )
    return {"ok": True}


@app.post("/api/demo")
def demo():
    return {"id": db.demo()}


@app.post("/api/upload")
def upload(
    source_id: str = Form(...),
    title: str = Form(..., min_length=1, max_length=120),
    file: UploadFile = File(...),
):
    with db.engine.connect() as c:
        src = db.grant(c, source_id)
    if not db.allowed(src) or src["kind"] != "upload":
        fail("Choose a permitted upload source.", 403)
    limit = int(os.getenv("MAX_UPLOAD_MB", "500")) * 1024**2
    with tempfile.NamedTemporaryFile(dir=db.DATA, delete=False) as temp:
        path = Path(temp.name)
    try:
        size = 0
        with path.open("wb") as out:
            while chunk := file.file.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    fail("Upload exceeds the configured size limit.", 413)
                out.write(chunk)
        with path.open("rb") as f:
            header = f.read(16)
        if not (header[4:8] == b"ftyp" or header.startswith(bytes.fromhex("1a45dfa3"))):
            fail("Upload an MP4, MOV, WebM or Matroska video.", 415)
        return {"id": db.import_file(path, source_id, title, expected_grant=src["grant_version"])}
    finally:
        path.unlink(missing_ok=True)
        file.file.close()


@app.post("/api/import-url")
def import_url(body: ImportURL):
    from .capture import download_url

    with db.engine.connect() as c:
        src = db.grant(c, body.source_id)
    if not db.allowed(src) or src["kind"] != "url":
        fail("Authorized video URL required.", 403)
    path = db.DATA / (db.uid() + ".mp4")
    try:
        download_url(src["locator"], path)
        return {"id": db.import_file(path, src["id"], body.title, expected_grant=src["grant_version"])}
    finally:
        path.unlink(missing_ok=True)


def get_job(c, jid, lock=False):
    suffix = " FOR UPDATE" if lock and db.engine.dialect.name == "postgresql" else ""
    j = db.one(c, "SELECT * FROM jobs WHERE id=:id" + suffix, id=jid)
    if not j:
        fail("Clip not found.", 404)
    return j


@app.get("/api/jobs/{jid}")
def detail(jid: str):
    with db.engine.connect() as c:
        j = get_job(c, jid)
        return {
            **job_summary(j),
            "result": json.loads(j["result"]),
            "source": source_summary(db.grant(c, j["source_id"])),
            "digest": j["digest"],
            "options": json.loads(j["options"]),
        }


def media_path(j, kind):
    r = json.loads(j["result"])
    if kind == "source":
        return db.DATA / "assets" / j["asset"]
    name = "captions.srt" if kind == "captions" and r.get("video") else r.get(kind, "")
    if kind not in {"video", "poster", "captions"} or not name or Path(name).name != name:
        fail("Media unavailable.", 404)
    return db.DATA / "renders" / j["id"] / j["result_dir"] / name


@app.get("/api/jobs/{jid}/media/{kind}")
def media(jid: str, kind: str):
    with db.engine.connect() as c:
        j = get_job(c, jid)
        if not db.allowed(db.grant(c, j["source_id"])):
            fail("Source permission expired or revoked.", 403)
    path = media_path(j, kind)
    if not path.is_file():
        fail("Media unavailable.", 404)
    return FileResponse(
        path, media_type={"poster": "image/jpeg", "captions": "application/x-subrip"}.get(kind, "video/mp4")
    )


@app.post("/api/jobs/{jid}/review")
def review(jid: str, body: Review):
    with db.transaction() as c:
        j = get_job(c, jid, lock=True)
        source = db.grant(c, j["source_id"])
        if not db.allowed(source) or source["grant_version"] != j["grant_version"]:
            fail("Source permission expired or revoked.", 403)
        if j["version"] != body.version or j["state"] in {"QUEUED", "PROCESSING"}:
            fail("The clip has changed. Refresh the review.", 409)
        if db.one(c, "SELECT id FROM intents WHERE job_id=:id", id=jid):
            fail("This revision already has a publication intent.", 409)
        result = json.loads(j["result"])
        opts = json.loads(j["options"])
        if body.action == "approve":
            if j["state"] != "REVIEW" or not result.get("hard_qc_passed") or len(body.reason) < 3:
                fail("Technical QC and an owner review note are required.", 409)
            state = "APPROVED"
        elif body.action == "reject":
            if not body.reason:
                fail("Record the review defect.")
            state = "REJECTED"
        else:
            if body.end_ms is not None and body.start_ms is not None and body.end_ms <= body.start_ms:
                fail("End must follow start.")
            opts.update(
                body.model_dump(
                    include={"start_ms", "end_ms", "layout", "caption_cues", "burn_captions", "slow_motion"},
                    exclude_none=True,
                )
            )
            state = "QUEUED"
        db.execute(
            c,
            """UPDATE jobs SET state=:state,version=version+1,title=:title,options=:opts,
                    reason=:reason,updated=:ts,attempts=0 WHERE id=:id""",
            state=state,
            id=jid,
            title=body.title if body.action == "regenerate" and body.title else j["title"],
            opts=json.dumps(opts),
            reason=body.reason,
            ts=db.now(),
        )
        db.audit(c, "Owner " + body.action, jid, body.reason or j["title"])
    return {"state": state}


@app.post("/api/jobs/{jid}/publish")
def publish(jid: str, body: Publish):
    from .worker import publish_gate

    with db.transaction() as c:
        j = get_job(c, jid, lock=True)
        acct = os.getenv("YOUTUBE_CHANNEL_ID" if body.platform == "youtube" else "INSTAGRAM_ACCOUNT_ID", "")
        if not acct:
            fail("NEEDS_AUTH · Configure the destination account.", 409)
        if body.platform == "instagram" and body.visibility != "public":
            fail("Instagram requires explicit public visibility.", 409)
        existing = db.one(
            c,
            "SELECT id,state FROM intents WHERE job_id=:id AND platform=:p AND account_id=:a",
            id=jid,
            p=body.platform,
            a=acct,
        )
        if existing:
            return existing
        iid = db.uid()
        p = {
            "intent_id": iid,
            "platform": body.platform,
            "account_id": acct,
            "visibility": body.visibility,
            "review_version": body.version,
            "state": "READY",
            "event_id": jid,
        }
        if not publish_gate(c, {"job_id": jid}, p):
            fail("Publication is blocked by approval, source rights, visibility, or draft mode.", 409)
        path = media_path(j, "video")
        digest = db.digest_file(path)
        approved = json.loads(j["result"])
        if not hmac.compare_digest(digest, approved.get("evidence", {}).get("output_sha256", "")):
            fail("Approved render hash mismatch.", 409)
        prior = db.one(
            c,
            """SELECT id FROM publication_artifacts WHERE digest=:digest AND platform=:platform
                       AND account_id=:acct""",
            digest=digest,
            platform=body.platform,
            acct=acct,
        )
        if prior:
            fail("This reviewed artifact already has a destination intent.", 409)
        copy = approved.get("evidence", {}).get("copy", {})
        caption = " ".join([copy.get("caption") or j["title"], *copy.get("hashtags", [])]).strip()
        p.update(media_path=str(path), media_sha256=digest, title=j["title"], caption=caption)
        if body.platform == "instagram":
            p["media_url"] = os.getenv("INSTAGRAM_MEDIA_ORIGIN", "").rstrip("/") + "/" + digest + ".mp4"
        db.execute(
            c,
            "INSERT INTO intents VALUES (:id,:jid,:platform,:account,'READY',:payload,'',0,:next,:ts)",
            id=iid,
            jid=jid,
            platform=body.platform,
            account=acct,
            payload=json.dumps(p),
            next=max(body.schedule_at, db.now()),
            ts=db.now(),
        )
        db.execute(
            c,
            "INSERT INTO publication_artifacts VALUES (:digest,:platform,:acct,:id)",
            digest=digest,
            platform=body.platform,
            acct=acct,
            id=iid,
        )
        db.audit(c, "Publication queued", jid, body.platform + " · " + body.visibility)
        return {"id": iid, "state": "READY"}


@app.post("/api/publishing/pause")
def stop_publishing():
    db.heartbeat("publish_switch", False)
    with db.transaction() as c:
        db.audit(c, "Publishing paused", "studio", "Owner kill switch")
    return {"paused": True}


@app.post("/api/publishing/resume")
def resume_publishing():
    db.heartbeat("publish_switch", True)
    with db.transaction() as c:
        db.audit(c, "Publishing resumed", "studio", "Owner reopened the publication gate")
    return {"paused": False}


@app.post("/api/publishing/{iid}/retry")
def retry_publishing(iid: str):
    with db.transaction() as c:
        suffix = " FOR UPDATE" if db.engine.dialect.name == "postgresql" else ""
        row = db.one(c, "SELECT * FROM intents WHERE id=:id" + suffix, id=iid)
        if not row:
            fail("Intent not found.", 404)
        p = json.loads(row["payload"])
        if row["leased_until"] > db.now() or row["state"] not in {"NEEDS_AUTH", "BLOCKED", "RECONCILE"}:
            fail("This intent cannot be retried in its current state.", 409)
        if row["state"] == "RECONCILE" and not (p.get("remote_id") or p.get("session_url")):
            fail(
                "No remote receipt or resumable session is available. Keep this intent parked for manual reconciliation.",
                409,
            )
        p.update(state="PENDING", reason="owner_retry", polls=0)
        db.execute(
            c,
            "UPDATE intents SET state='PENDING',next_run=:t,payload=:p WHERE id=:id",
            t=db.now(),
            p=json.dumps(p),
            id=iid,
        )
        db.audit(c, "Publication retry", row["job_id"], row["platform"])
        return {"state": "PENDING"}


@app.api_route("/delivery/{digest}.mp4", methods=["GET", "HEAD"])
def delivery(digest: str, intent: str, expiry: int, sig: str):
    from .distribution_origin import authorized
    from .worker import publish_gate

    if not PRODUCTION or not authorized(intent, digest, expiry, sig):
        fail("Delivery unavailable.", 404)
    with db.engine.connect() as c:
        row = db.one(c, "SELECT * FROM intents WHERE id=:id AND platform='instagram'", id=intent)
        if not row or row["state"] not in {"READY", "PENDING", "IN_FLIGHT"}:
            fail("Delivery unavailable.", 404)
        p = json.loads(row["payload"])
        if p.get("media_sha256") != digest or not publish_gate(c, row, p):
            fail("Delivery unavailable.", 404)
        path = media_path(get_job(c, row["job_id"]), "video")
    if not path.is_file() or db.digest_file(path) != digest:
        fail("Delivery unavailable.", 404)
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "private, no-store"})
