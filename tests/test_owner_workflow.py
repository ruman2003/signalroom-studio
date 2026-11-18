import asyncio
import hashlib
import hmac
import json
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import create_engine
from studio import server, worker, store as db, chat


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + (tmp_path / "ledger.db").as_posix())
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(server, "PRODUCTION", False)
    db.initialize()
    yield
    engine.dispose()


def test_http_owner_intake_review_and_revocation(ledger, monkeypatch):
    monkeypatch.setenv("APPROVAL_MODE", "DRAFT_ONLY")
    monkeypatch.setenv("YOUTUBE_CHANNEL_ID", "mock_channel")

    async def exercise():
        client = httpx.ASGITransport(app=server.app, client=("127.0.0.1", 40000))
        async with httpx.AsyncClient(transport=client, base_url="http://127.0.0.1") as api:
            assert (await api.get("/api/overview")).status_code == 401
            assert (await api.post("/api/session", json={"token": "loopback"})).status_code == 403
            api.headers["x-studio-action"] = "owner"
            assert (await api.post("/api/session", json={"token": "loopback"})).status_code == 200
            source = await api.post(
                "/api/sources",
                json={
                    "name": "Driving proof",
                    "kind": "upload",
                    "rights_note": "Local test permission",
                    "grant_until": db.now() + 600,
                    "destinations": ["youtube"],
                },
            )
            assert source.status_code == 201
            sid = source.json()["id"]
            path = db.ROOT / "fixtures/night-run.mp4"

            def upload_args():
                return {
                    "files": {"file": ("clip.mp4", path.read_bytes(), "video/mp4")},
                    "data": {"source_id": sid, "title": "Test drive"},
                }

            jid = (await api.post("/api/upload", **upload_args())).json()["id"]
            assert (await api.post("/api/upload", **upload_args())).json()["id"] == jid
            assert worker.render_once()
            job = (await api.get("/api/jobs/" + jid)).json()
            assert job["state"] == "REVIEW" and job["has_video"]
            media = await api.get(f"/api/jobs/{jid}/media/video", headers={"range": "bytes=0-9"})
            assert media.status_code == 206 and len(media.content) == 10
            payload = {"action": "approve", "reason": "Synthetic workflow QA", "version": job["version"]}
            assert (await api.post(f"/api/jobs/{jid}/review", json=payload)).json()["state"] == "APPROVED"
            assert (await api.post(f"/api/jobs/{jid}/review", json=payload)).status_code == 409
            published = await api.post(
                f"/api/jobs/{jid}/publish", json={"platform": "youtube", "version": payload["version"] + 1}
            )
            assert published.status_code == 409
            foreign = await api.post("/api/demo", json={}, headers={"origin": "https://unknown.invalid"})
            assert foreign.status_code == 403
            assert (await api.post("/api/sources/" + sid, json={"action": "revoke"})).status_code == 200
            assert (await api.get(f"/api/jobs/{jid}/media/video")).status_code == 403

    asyncio.run(exercise())


def test_chat_auth_redaction_spam_and_replay(ledger, monkeypatch):
    with db.transaction() as c:
        sid = db.register(c, "Channel", "live", "", "", "Authorized chat test", db.now() + 100, [])
        db.execute(c, "UPDATE sources SET active=1 WHERE id=:id", id=sid)
    secret = "test-secret-for-signed-notifications-only"
    monkeypatch.setenv("TWITCH_CHAT_GRANTS", json.dumps({"123": sid}))
    monkeypatch.setenv("TWITCH_EVENTSUB_SECRET", secret)
    stamp = datetime.now(UTC).isoformat()
    body = json.dumps(
        {
            "subscription": {"type": "channel.chat.message", "condition": {"broadcaster_user_id": "123"}},
            "event": {
                "broadcaster_user_id": "123",
                "chatter_user_id": "demo_author",
                "message": {"text": "untrusted chat"},
            },
        }
    ).encode()
    headers = {
        "twitch-eventsub-message-id": "evt",
        "twitch-eventsub-message-type": "notification",
        "twitch-eventsub-message-timestamp": stamp,
    }
    with pytest.raises(PermissionError):
        chat.receive(headers, body)
    headers["twitch-eventsub-message-signature"] = (
        "sha256=" + hmac.new(secret.encode(), b"evt" + stamp.encode() + body, hashlib.sha256).hexdigest()
    )
    chat.receive(headers, body)
    chat.receive(headers, body)
    with db.engine.connect() as c:
        rows = db.rows(c, "SELECT * FROM chat_observations")
    assert len(rows) == 1 and "untrusted chat" not in str(rows)
    burst = [{"author_hash": str(i), "text_hash": str(i), "at_ms": 1000 + i} for i in range(12)]
    assert chat.score(burst, 0, 5000)[0]["unique_authors"] == 12
    assert chat.score([dict(x, text_hash="repeated") for x in burst], 0, 5000) == []
    assert chat.score([dict(x, author_hash="same") for x in burst], 0, 5000) == []


def test_expired_lease_fences_previous_owner_and_fairness(ledger):
    ids = []
    for name in ("alpha", "beta"):
        with db.transaction() as c:
            sid = db.register(c, name, "upload", "", "", "Synthetic grant", db.now() + 100, [])
        ids.append(sid)
        for offset in (0, 2000):
            db.import_file(db.ROOT / "fixtures/night-run.mp4", sid, name, offset_ms=offset)
    first = db.claim()
    second = db.claim()
    assert first["source_id"] != second["source_id"]
    with db.transaction() as c:
        db.execute(c, "UPDATE jobs SET state='PARKED' WHERE id<>:id", id=first["id"])
        db.execute(c, "UPDATE jobs SET leased_until=0 WHERE id=:id", id=first["id"])
    retry = db.claim()
    assert retry["id"] == first["id"] and retry["lease"] != first["lease"]
    with db.transaction() as c:
        assert (
            db.execute(
                c,
                "UPDATE jobs SET state='APPROVED' WHERE id=:id AND lease=:l",
                id=first["id"],
                l=first["lease"],
            ).rowcount
            == 0
        )


def test_runtime_capacity_and_alternate_moment_idempotency(ledger, monkeypatch):
    from studio.contracts import CaptureSettings
    from fastapi import HTTPException

    monkeypatch.setenv("MAX_LIVE_SOURCES", "4")
    server.set_capture_settings(CaptureSettings(slots=2, buffer_minutes=10))
    with pytest.raises(HTTPException):
        server.set_capture_settings(CaptureSettings(slots=5, buffer_minutes=10))
    with db.transaction() as c:
        assert db.capture_settings(c) == {"slots": 2, "buffer_minutes": 10, "ceiling": 4}
        sid = db.register(c, "VOD", "upload", "", "", "Original fixture", db.now() + 1000, [])
    jid = db.import_file(db.ROOT / "fixtures/night-run.mp4", sid, "Original")
    with db.transaction() as c:
        job = db.one(c, "SELECT * FROM jobs WHERE id=:id", id=jid)
        measured = {
            "evidence": {
                "source_probe": {"duration_ms": 80000},
                "signals": {"ranked_peak_ms": [10000, 50000]},
            }
        }
        db.enqueue_alternates(c, job, measured)
        db.enqueue_alternates(c, job, measured)
        alt = db.rows(c, "SELECT options FROM jobs WHERE id<>:id", id=jid)
        assert len(alt) == 1 and json.loads(alt[0]["options"]) == {"start_ms": 43500, "end_ms": 54500}


def test_unauthorized_intake_leaves_no_promoted_asset(ledger):
    with pytest.raises(ValueError):
        db.import_file(db.ROOT / "fixtures/night-run.mp4", "unknown", "Unregistered")
    assert list((db.DATA / "assets").iterdir()) == []
