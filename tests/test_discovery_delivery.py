import json
import shutil

import pytest
from sqlalchemy import create_engine
from studio import (
    store as db,
    youtube_watch as yt,
    grok,
    discovery,
    discovery_api as api,
)


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + (tmp_path / "ledger.db").as_posix())
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(db, "DATA", tmp_path)
    db.initialize()
    yield
    engine.dispose()


def test_archive_requires_specific_grant(ledger, monkeypatch):
    monkeypatch.setenv("YOUTUBE_DATA_API_KEY", "fixture")
    vid = "abcdefghijk"

    def request(kind, params):
        return (
            {"items": [{"id": {"videoId": vid}}]}
            if kind == "search"
            else {
                "items": [
                    {
                        "id": vid,
                        "liveStreamingDetails": {
                            "actualStartTime": "2026-11-19T01:00:00Z",
                            "actualEndTime": "2026-11-19T02:10:00Z",
                        },
                        "snippet": {
                            "channelId": "test",
                            "channelTitle": "Creator",
                            "title": "Archive",
                        },
                    }
                ]
            }
        )

    assert yt.scan_once(request)
    assert not yt.archive_once()
    with db.transaction() as c:
        sid = db.register(
            c,
            "Original",
            "url",
            "",
            "https://fixture.invalid/original",
            "Explicit test rights",
            db.now() + 200,
            [],
        )
    yt.authorize(vid, yt.ArchivePermission(source_id=sid, confirmed_original=True))
    assert yt.archive_once(
        lambda url, path: shutil.copyfile(db.ROOT / "fixtures/night-run.mp4", path)
    )
    assert yt.catalog()["videos"][0]["job_id"]
    assert not yt.archive_once()


def test_index_mark_recovery_and_grok(ledger, monkeypatch):
    jid = db.demo()
    with db.engine.connect() as c:
        job = db.one(c, "SELECT * FROM jobs WHERE id=:j", j=jid)
    path = db.DATA / "assets" / job["asset"]
    event = {
        "category": "world_detail",
        "peak_ms": 3500,
        "start_ms": 1000,
        "end_ms": 5200,
        "status": "UNCERTAIN",
        "fingerprint": "test",
    }
    monkeypatch.setattr(
        "studio.world_analysis.index_features",
        lambda *a, **kw: {"features": {}, "candidates": [event]},
    )
    aid = discovery.index_asset(job, path)
    assert discovery.index_asset(job, path) == aid
    cand = discovery.select_event(aid, {})
    m = api.mark(
        api.Mark(
            asset_id=aid,
            category="world_detail",
            peak_ms=3500,
            observation="Measured fixture",
        )
    )
    assert m["matched"] and api.recover_mark(m["id"]) == api.recover_mark(m["id"])
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    assert grok.suggest(job, cand, path)["state"] == "BLOCKED_AUTH"
    monkeypatch.setenv("XAI_API_KEY", "fixture")
    monkeypatch.setenv("MONTHLY_AI_BUDGET", "1")
    monkeypatch.setenv("XAI_MAX_CLIP_USD", "0.01")
    monkeypatch.setenv(
        "XAI_MEDIA_GRANTS", json.dumps({job["source_id"]: job["grant_version"]})
    )
    calls = []

    def transport(method, endpoint, payload=None):
        if endpoint == "models":
            return {"data": [{"id": "vision"}]}, {}
        if endpoint == "language-models":
            return {
                "models": [
                    {
                        "id": "vision",
                        "input_modalities": ["image", "text"],
                        "output_modalities": ["text"],
                        "prompt_text_token_price": 1,
                        "prompt_image_token_price": 1,
                        "completion_text_token_price": 1,
                    }
                ]
            }, {}
        calls.append(payload["model"])
        return {
            "usage": {"cost_in_usd_ticks": 100},
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            dict(
                                status="UNCERTAIN",
                                description="Pixel change",
                                hooks=["Watch the corner", "When does it move?"],
                                source_times_ms=[3500],
                            )
                        )
                    }
                }
            ],
        }, {}

    for _ in range(2):
        assert (
            grok.suggest(job, cand, path, transport=transport)["state"]
            == "REVIEW_REQUIRED"
        )
    assert calls == ["vision"]
