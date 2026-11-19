"""Owner-reviewed, rights-scoped chronological compilations."""

import json
import unicodedata
from datetime import datetime
from hashlib import sha256
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import Field, model_validator

from . import store as db
from .contracts import Form
from .editor_io import digest, probe
from .montage_media import render

router = APIRouter(prefix="/api/montages")
UNLOCK = {
    k: int(datetime.fromisoformat(v).timestamp() * 1000)
    for k, v in {
        "NZ_MAINLAND": "2026-11-18T11:00:00+00:00",
        "INDIA": "2026-11-18T18:30:00+00:00",
    }.items()
}
CLOCK_SOURCE = "https://support.rockstargames.com/articles/29jV3Cv2cCgvwM1XgtMO5o/grand-theft-auto-vi-regional-pre-load-and-release-times-on-playstation-5-and-xbox-series-x-or-s"


class Excerpt(Form):
    job_id: str = Field(min_length=1, max_length=80)
    role: Literal[
        "countdown", "first_gameplay", "discovery", "reaction", "footage", "soundtrack"
    ]
    credit: str = Field(min_length=1, max_length=30)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    asset_utc_ms: int = Field(ge=946684800000, le=4102444800000)
    uncertainty_ms: int = Field(ge=0, le=10000)
    region: Literal["NZ_MAINLAND", "INDIA", "OTHER"]
    clock_evidence: str = Field(min_length=8, max_length=400)
    observed: str = Field(min_length=8, max_length=500)
    rights_reference: str = Field(min_length=8, max_length=400)
    permission: Literal[
        "compilation_video", "compilation_video_and_audio", "music_sync"
    ]
    use_original_audio: bool = False

    @model_validator(mode="after")
    def scoped(self):
        if any(unicodedata.category(ch)[0] == "C" for ch in self.credit):
            raise ValueError("Invalid credit characters.")
        if (
            not 1000
            <= self.end_ms - self.start_ms
            <= (90000 if self.role == "soundtrack" else 20000)
        ):
            raise ValueError(
                "Use a 1–20 second excerpt or up to 90 seconds of licensed music."
            )
        if self.start_ms % 100 or self.end_ms % 100:
            raise ValueError("Use 100 ms edit boundaries.")
        if (self.role == "soundtrack") != (self.permission == "music_sync"):
            raise ValueError("A soundtrack needs documented synchronization rights.")
        if self.use_original_audio and self.permission != "compilation_video_and_audio":
            raise ValueError("Source audio needs separate compilation permission.")
        return self


class Compilation(Form):
    title: str = Field(min_length=1, max_length=100)
    mode: Literal["chronology", "launch_recap"] = "chronology"
    events: list[str] = Field(min_length=2, max_length=8)
    music: str = Field(default="", max_length=80)


class Decision(Form):
    action: Literal["approve", "reject", "rerender"]
    version: int = Field(ge=1)
    note: str = Field(min_length=5, max_length=600)


class AutoRecap(Form):
    title: str = Field(min_length=1, max_length=100)


def fingerprint(data):
    return sha256(
        json.dumps(
            data, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


def fail(code, text):
    raise HTTPException(status_code=code, detail=text)


def safe_asset(name):
    path = db.DATA / "assets" / name
    if path.parent != db.DATA / "assets" or not path.is_file():
        fail(409, "The source asset is unavailable.")
    return path


def event(c, eid, *, lock=False):
    e = db.one(
        c,
        """SELECT e.*, j.asset,j.digest,j.epoch,j.offset_ms FROM montage_events e
                    JOIN jobs j ON j.id=e.job_id WHERE e.id=:id"""
        + (
            " FOR UPDATE OF e"
            if lock and db.engine.dialect.name == "postgresql"
            else ""
        ),
        id=eid,
    )
    if not e:
        fail(404, "Excerpt not found.")
    src = db.grant(c, e["source_id"], lock=lock)
    if (
        e["revoked"]
        or not db.allowed(src)
        or e["grant_version"] != src["grant_version"]
    ):
        fail(403, "An excerpt permission expired, was superseded or was withdrawn.")
    e.update(
        proof=json.loads(e["proof"]),
        path=str(safe_asset(e["asset"])),
        fixture=src["kind"] == "fixture",
    )
    return e


def participants(c, m, *, lock=False):
    ids = json.loads(m["selection"])
    all_ids = sorted(set(ids + ([m["music"]] if m["music"] else [])))
    by_id = {eid: event(c, eid, lock=lock) for eid in all_ids}
    return [by_id[eid] for eid in ids], by_id.get(m["music"])


def chronology(events, mode):
    if (
        len({e["source_id"] for e in events}) < 2
        or len({e["digest"] for e in events}) < 2
    ):
        fail(422, "Select distinct recordings from at least two licensed sources.")
    roles = []
    intervals = {}
    ordered = sorted(
        events, key=lambda e: e["proof"]["asset_utc_ms"] + e["proof"]["start_ms"]
    )
    prev_end = None
    for e in ordered:
        p = e["proof"]
        if p["role"] == "soundtrack":
            fail(422, "Music cannot supply a picture excerpt.")
        roles.append(p["role"])
        asset_intervals = intervals.setdefault(e["digest"], [])
        if any(p["start_ms"] < b and p["end_ms"] > a for a, b in asset_intervals):
            fail(422, "Repeated or overlapping source footage.")
        asset_intervals.append((p["start_ms"], p["end_ms"]))
        start = p["asset_utc_ms"] + p["start_ms"]
        end = p["asset_utc_ms"] + p["end_ms"]
        if prev_end is not None and start - p["uncertainty_ms"] < prev_end:
            fail(
                422,
                "These excerpts overlap in UTC or their timing uncertainty makes the order ambiguous.",
            )
        prev_end = end + p["uncertainty_ms"]
        if mode == "launch_recap" and p["role"] in {"countdown", "first_gameplay"}:
            ref = UNLOCK.get(p["region"])
            if ref is None:
                fail(
                    422,
                    "A verified regional unlock reference is required for this launch role.",
                )
            if (p["role"] == "countdown" and prev_end > ref) or (
                p["role"] == "first_gameplay" and start - p["uncertainty_ms"] < ref
            ):
                fail(
                    422,
                    "The observed source time conflicts with its claimed regional launch phase.",
                )
    if mode == "launch_recap" and list(dict.fromkeys(roles)) != [
        "countdown",
        "first_gameplay",
        "discovery",
        "reaction",
    ]:
        fail(
            422,
            "A launch recap requires countdown, first gameplay, discovery and reaction in evidenced order.",
        )
    if mode == "launch_recap" and roles != sorted(
        roles, key=["countdown", "first_gameplay", "discovery", "reaction"].index
    ):
        fail(422, "The launch phases are out of order.")
    return ordered


def row(c, mid, *, lock=False):
    m = db.one(
        c,
        "SELECT * FROM montages WHERE id=:id"
        + (" FOR UPDATE" if lock and db.engine.dialect.name == "postgresql" else ""),
        id=mid,
    )
    if not m:
        fail(404, "Montage not found.")
    return m


@router.get("")
def catalog():
    with db.engine.connect() as c:
        events = db.rows(
            c,
            """SELECT e.id,e.job_id,e.source_id,e.proof FROM montage_events e JOIN sources s ON s.id=e.source_id
                            WHERE e.revoked=0 AND s.revoked=0 AND s.grant_until>:now AND s.grant_version=e.grant_version
                            ORDER BY e.created DESC,e.id LIMIT 250""",
            now=db.now(),
        )
        for e in events:
            e["proof"] = json.loads(e["proof"])
        assets = db.rows(
            c,
            """SELECT j.id,j.title,s.name AS source FROM jobs j JOIN sources s ON s.id=j.source_id
                     WHERE s.revoked=0 AND s.grant_until>:now AND s.grant_version=j.grant_version
                     ORDER BY j.created DESC LIMIT 250""",
            now=db.now(),
        )
        items = db.rows(
            c,
            "SELECT id,title,state,mode,version,note FROM montages ORDER BY created DESC LIMIT 100",
        )
    return {
        "assets": assets,
        "events": events,
        "items": items,
        "regional_unlock_utc_ms": UNLOCK,
        "reference": CLOCK_SOURCE,
    }


@router.post("/events")
def register(body: Excerpt):
    with db.transaction() as c:
        j = db.one(c, "SELECT * FROM jobs WHERE id=:id", id=body.job_id)
        if not j:
            fail(404, "Source job not found.")
        src = db.grant(c, j["source_id"], lock=True)
        if not db.allowed(src) or j["grant_version"] != src["grant_version"]:
            fail(403, "Source permission is unavailable.")
        path = safe_asset(j["asset"])
        info = probe(path)
        if body.end_ms > info.duration_ms or (
            body.role == "soundtrack" and not info.audio_codec
        ):
            fail(422, "Source duration or audio does not support this excerpt.")
        p = body.model_dump()
        eid = fingerprint([j["id"], j["grant_version"], p])
        db.execute(
            c,
            """INSERT INTO montage_events(id,job_id,source_id,grant_version,proof,created)
                VALUES (:id,:jid,:sid,:v,:p,:n) ON CONFLICT(id) DO NOTHING""",
            id=eid,
            jid=j["id"],
            sid=j["source_id"],
            v=j["grant_version"],
            p=json.dumps(p),
            n=db.now(),
        )
        event(c, eid)
        db.audit(c, "Montage permission recorded", eid, body.role + " / " + body.credit)
    return {"id": eid}


@router.post("/events/{eid}/revoke")
def withdraw(eid: str):
    with db.transaction() as c:
        if (
            db.execute(
                c, "UPDATE montage_events SET revoked=1 WHERE id=:id", id=eid
            ).rowcount
            != 1
        ):
            fail(404, "Excerpt not found.")
        db.audit(c, "Montage excerpt withdrawn", eid, "Permission withdrawn")
    return {"revoked": True}


@router.post("")
def enqueue(body: Compilation):
    with db.transaction() as c:
        sources, music = participants(
            c, {"selection": json.dumps(body.events), "music": body.music}, lock=True
        )
        ordered = chronology(sources, body.mode)
        seconds = sum(e["proof"]["end_ms"] - e["proof"]["start_ms"] for e in ordered)
        if (
            seconds > 90000
            or music
            and (
                music["proof"]["role"] != "soundtrack"
                or music["proof"]["end_ms"] - music["proof"]["start_ms"] < seconds
            )
        ):
            fail(
                422,
                "Montage exceeds 90 seconds or music rights do not cover its duration.",
            )

        # A changed credit, clock, license or grant is a new evidence-bound revision.
        fp = fingerprint([body.mode,[e["id"] for e in ordered], music["id"] if music else None])
        prior = db.one(c, "SELECT id FROM montages WHERE fingerprint=:f", f=fp)
        if prior:
            return {"id": prior["id"], "deduplicated": True}
        mid = db.uid()
        db.execute(
            c,
            """INSERT INTO montages(id,fingerprint,title,mode,selection,music,state,version,created)
                       VALUES(:id,:f,:t,:m,:s,:music,'QUEUED',1,:n) ON CONFLICT(fingerprint) DO NOTHING""",
            id=mid,
            f=fp,
            t=body.title,
            m=body.mode,
            s=json.dumps([e["id"] for e in ordered]),
            music=body.music,
            n=db.now(),
        )
        real = db.one(c, "SELECT id FROM montages WHERE fingerprint=:f", f=fp)["id"]
        if real == mid:
            db.audit(c, "Montage queued", mid, body.title)
    return {"id": real, "deduplicated": real != mid}


@router.post("/auto")
def auto_recap(body: AutoRecap):
    """Build a chronological recap from previously licensed, evidenced role annotations."""
    with db.engine.connect() as c:
        rows = db.rows(
            c,
            """SELECT e.id,e.source_id,e.proof,j.digest FROM montage_events e
                    JOIN jobs j ON j.id=e.job_id JOIN sources s ON s.id=e.source_id
                    WHERE e.revoked=0 AND s.revoked=0 AND s.grant_until>:n AND s.grant_version=e.grant_version
                    ORDER BY e.created DESC,e.id LIMIT 250""",
            n=db.now(),
        )
    for e in rows:
        e["proof"] = json.loads(e["proof"])
    paths = [[]]
    for phase in ("countdown", "first_gameplay", "discovery", "reaction"):
        options = [e for e in rows if e["proof"]["role"] == phase]
        proposed = []
        for path in paths:
            for e in options:
                p = e["proof"]
                a = p["asset_utc_ms"] + p["start_ms"] - p["uncertainty_ms"]
                b = p["asset_utc_ms"] + p["end_ms"] + p["uncertainty_ms"]
                ref = UNLOCK.get(p["region"])
                if (
                    phase == "countdown"
                    and (ref is None or b > ref)
                    or phase == "first_gameplay"
                    and (ref is None or a < ref)
                ):
                    continue
                if path:
                    prev = path[-1]["proof"]
                    if (
                        a
                        < prev["asset_utc_ms"] + prev["end_ms"] + prev["uncertainty_ms"]
                    ):
                        continue
                if any(
                    x["digest"] == e["digest"]
                    and x["proof"]["start_ms"] < p["end_ms"]
                    and x["proof"]["end_ms"] > p["start_ms"]
                    for x in path
                ):
                    continue
                proposed.append([*path, e])
        paths = sorted(
            proposed,
            key=lambda seq: (
                -len({e["source_id"] for e in seq}),
                sum(e["proof"]["uncertainty_ms"] for e in seq),
                seq[-1]["proof"]["asset_utc_ms"] + seq[-1]["proof"]["end_ms"],
            ),
        )[:40]
    for path in paths:
        if len({e["source_id"] for e in path}) >= 2:
            return enqueue(
                Compilation(
                    title=body.title,
                    mode="launch_recap",
                    events=[e["id"] for e in path],
                )
            )
    fail(
        409,
        "Four verified launch phases from at least two licensed sources are still required.",
    )


def process_once():
    with db.transaction() as c:
        db.execute(
            c,
            "UPDATE montages SET state='PARKED',note='Retry limit reached.' WHERE state='RENDERING' AND leased_until<:n AND attempts>=3",
            n=db.now(),
        )
        m = db.one(
            c,
            """SELECT * FROM montages WHERE state='QUEUED' OR (state='RENDERING' AND leased_until<:n)
                     ORDER BY created,id LIMIT 1"""
            + (
                " FOR UPDATE SKIP LOCKED"
                if db.engine.dialect.name == "postgresql"
                else ""
            ),
            n=db.now(),
        )
        if not m:
            return False
        lease = db.uid()
        db.execute(
            c,
            "UPDATE montages SET state='RENDERING',attempts=attempts+1,lease=:l,leased_until=:n WHERE id=:id",
            id=m["id"],
            l=lease,
            n=db.now() + 90,
        )
    out = db.DATA / "montages" / m["id"] / lease
    evidence = {}
    try:
        with db.engine.connect() as c:
            sources, music = participants(c, m)
        from .worker import renewal

        with renewal("montages",m["id"],lease):
            evidence = render(sources, music, out)
        evidence.update(mode=m["mode"], regional_unlock_source=CLOCK_SOURCE)
        state, note = (
            "REVIEW",
            "Check each credited source, its clock and the final render.",
        )
    except (HTTPException, ValueError, OSError, RuntimeError) as err:
        state, note = (
            "PARKED",
            str(err.detail if isinstance(err, HTTPException) else err)[:300],
        )
    with db.transaction() as c:
        if state == "REVIEW":
            try:
                participants(c, m, lock=True)
            except HTTPException as err:
                state, note = "PARKED", err.detail
        changed = db.execute(
            c,
            """UPDATE montages SET state=:s,note=:note,version=version+1,artifact=:a,evidence=:e,
                lease='',leased_until=0 WHERE id=:id AND lease=:l""",
            s=state,
            note=note,
            a=lease if state == "REVIEW" else "",
            e=json.dumps(evidence),
            id=m["id"],
            l=lease,
        ).rowcount
        if changed:
            db.audit(c, "Montage " + state.lower(), m["id"], note)
    return True


@router.get("/{mid}")
def detail(mid: str):
    with db.engine.connect() as c:
        m = row(c, mid)
        participants(c, m)
    return {k: m[k] for k in ("id", "title", "mode", "state", "version", "note")} | {
        "evidence": json.loads(m["evidence"])
    }


def verified_artifact(m):
    path = db.DATA / "montages" / m["id"] / m["artifact"] / "montage.mp4"
    if not path.is_file() or digest(path)!=json.loads(m["evidence"]).get("sha256"):
        fail(409,"Montage artifact checksum changed.")
    return path


@router.post("/{mid}/review")
def review(mid: str, body: Decision):
    with db.transaction() as c:
        m = row(c, mid, lock=True)
        participants(c, m, lock=True)
        if m["version"] != body.version:
            fail(409, "Refresh the montage version.")
        if body.action == "rerender" and m["state"] in {"REJECTED", "PARKED"}:
            state = "QUEUED"
        elif m["state"] == "REVIEW" and body.action in {"approve", "reject"}:
            if not json.loads(m["evidence"]).get("qc", {}).get("full_decode"):
                fail(409, "Technical review is incomplete.")
            if body.action=="approve":
                verified_artifact(m)
            state = "APPROVED" if body.action == "approve" else "REJECTED"
        else:
            fail(409, "This review transition is unavailable.")
        db.execute(
            c,
            "UPDATE montages SET state=:s,version=version+1,note=:n,attempts=0 WHERE id=:id",
            s=state,
            n=body.note,
            id=mid,
        )
        db.audit(c, "Montage " + state.lower(), mid, body.note)
    return {"state": state}


@router.get("/{mid}/media")
def media(mid: str, download: bool = False):
    with db.engine.connect() as c:
        m = row(c, mid)
        participants(c, m)
        if m["state"] not in ({"APPROVED"} if download else {"REVIEW", "APPROVED"}):
            fail(
                409,
                "Owner approval is required for export."
                if download
                else "Preview is unavailable.",
            )
        path=verified_artifact(m)
    return FileResponse(
        path,
        media_type="video/mp4",
        filename=f"montage-{mid[:8]}.mp4" if download else None,
        headers={"Cache-Control": "private, no-store"},
    )
