"""Simulated release-ledger tests. These receipts exist only inside temporary SQLite databases."""

import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine

from studio import schedule_benchmark as benchmark
from studio import schedule_guard as guard
from studio import schedule_plan as plan
from studio import schedule_queue as queue
from studio import store as db
from studio.discovery import asset_key
from studio.worker import publish_gate


@pytest.fixture
def studio(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + (tmp_path / "test.db").as_posix())
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setenv("YOUTUBE_CHANNEL_ID", "owned")
    monkeypatch.setenv("YOUTUBE_ACCESS_TOKEN", "mock")
    monkeypatch.setenv("APPROVAL_MODE", "HUMAN_APPROVAL")
    monkeypatch.setenv("PUBLIC_POSTS_ENABLED", "false")
    monkeypatch.setenv("REVIEW_MODEL", "reviewer")
    monkeypatch.setenv("PUBLISH_MAX_PER_ACCOUNT_HOUR", "2")
    monkeypatch.setenv("PUBLISH_MAX_PER_ACCOUNT_DAY", "8")
    db.initialize()
    with db.transaction() as c:
        sid = db.register(
            c,
            "Creator",
            "upload",
            "Game",
            "",
            "Licensed test source",
            db.now() + 8 * 86400,
            ["youtube"],
        )
    path = tmp_path / "source.mp4"
    path.write_bytes(b"test source only")
    jid = db.import_file(path, sid, "Clip")
    out = tmp_path / "renders" / jid / "one"
    out.mkdir(parents=True)
    (out / "clip.mp4").write_bytes(b"test render")
    with db.transaction() as c:
        j = db.one(c, "SELECT * FROM jobs WHERE id=:id", id=jid)
        e = {
            "input_sha256": j["digest"],
            "output_sha256": db.digest_file(out / "clip.mp4"),
            "job_id": jid,
            "source_id": sid,
            "capture_epoch": j["epoch"],
            "release_sha256": benchmark.release_hash(),
            "story": {"peak_ms": 2000},
            "hard_qc": {"passed": True},
            "source_probe": {"audio_codec": None},
            "unresolved_editorial_defects": [],
            "supervisor": {
                "status": "LOCAL_VISUAL_REVIEW",
                "model": "reviewer",
                "model_digest": "a" * 64,
                "prompt_hash": "b" * 64,
                "provider": "ollama_loopback",
                "evidence_sha256": {"source_sheet": "1" * 64, "output_sheet": "2" * 64},
                "frames": [
                    {"source_ms": 1000, "output_ms": 1000},
                    {"source_ms": 2000, "output_ms": 2000},
                ],
                "verdict": {"decision": "no_visible_defect", "defects": []},
            },
        }
        result = {
            "video": "clip.mp4",
            "hard_qc_passed": True,
            "start_ms": 0,
            "end_ms": 4000,
            "evidence": e,
        }
        db.execute(
            c,
            "UPDATE jobs SET state='APPROVED',result_dir='one',result=:r WHERE id=:j",
            r=json.dumps(result),
            j=jid,
        )
        db.execute(
            c,
            "INSERT INTO discovery_assets VALUES (:k,:j,:s,:g,:e,0,:d,4000)",
            k=asset_key(j),
            j=jid,
            s=sid,
            g=j["grant_version"],
            e=j["epoch"],
            d=j["digest"],
        )
        db.execute(
            c,
            """INSERT INTO discovery_candidates (id,asset_id,job_id,window_ms,peak_ms,category,status,fingerprint,score,data,created)
                    VALUES ('candidate',:a,:j,0,2000,'world_detail','OBSERVED','1234567812345678',0.7,'{}',:now)""",
            a=asset_key(j),
            j=jid,
            now=db.now(),
        )
    yield sid, jid, result
    engine.dispose()


def test_timezone_repeated_hour_and_window_preferences(studio):
    with db.transaction() as c:
        prefs = plan.save_preferences(c, "youtube", "America/New_York", 1, 2, 60, 0)
        with pytest.raises(ValueError):
            plan.save_preferences(c, "youtube", "America/New_York", 2, 3, 60, 0)
        with pytest.raises(ValueError):
            plan.save_preferences(c, "youtube", "Invalid/Zone", 2, 3, 60, 1)
    before = int(datetime(2026, 11, 1, 5, tzinfo=UTC).timestamp())
    assert plan.within_window(before, prefs) and plan.within_window(
        before + 3600, prefs
    )
    assert not plan.within_window(before + 7200, prefs)
    assert (
        plan.slot_options(prefs, [{"slot": before}], {}, before, before + 7200)[0]
        == before + 3600
    )


def test_schedule_metric_support_cadence_and_source_expiry(studio, monkeypatch):
    prefs = {"timezone": "UTC", "start_hour": 0, "end_hour": 24, "minimum_gap": 30}
    now = int(datetime(2026, 11, 1, 13, tzinfo=UTC).timestamp())
    target = plan.slot_options(prefs, [], {15: (325, 3)}, now, now + 8 * 3600)
    assert target == (now + 7200, 325, 3)
    monkeypatch.setenv("PUBLISH_MAX_PER_ACCOUNT_DAY", "1")
    assert plan.slot_options(prefs, [{"slot": now + 1800}], {}, now, now + 7200) is None
    assert plan.slot_options(prefs, [], {}, now, now) is None


def test_recommendations_book_and_future_duplicate(studio):
    _sid, jid, _result = studio
    with db.transaction() as c:
        choices = plan.recommendations(c, "youtube")
        assert choices[0]["job_id"] == jid and choices[0]["median_24h_views"] is None
        j = db.one(c, "SELECT * FROM jobs WHERE id=:id", id=jid)
        receipt = queue.queue(
            c, j, "youtube", "private", j["version"], choices[0]["slot"]
        )
        assert receipt["state"] == "READY"
        assert not plan.recommendations(c, "youtube")
        assert (
            db.one(c, "SELECT fingerprint FROM schedule_holds")["fingerprint"]
            == "1234567812345678"
        )


def test_guarded_profile_requires_actual_receipt_and_benchmark(studio, monkeypatch):
    monkeypatch.setenv("APPROVAL_MODE", "GUARDED_AUTOPUBLISH")
    with db.transaction() as c:
        blockers = guard.release_checks(c, "youtube", "private", "")
        assert {
            "REAL_ACCOUNT_TEST_REQUIRED",
            "MATCHING_BLIND_CALIBRATION_REQUIRED",
        } <= set(blockers)
        with pytest.raises(ValueError):
            guard.enroll(
                c,
                "youtube",
                "private",
                [studio[0]],
                db.now() + 3600,
                "",
                guard.OPT_IN,
                "test",
                None,
            )
    assert not queue.guarded_once()


def seed_simulated_gates(c, jid, result, transport="provider_https"):
    # A synthetic historical upload on a separate job; this never accesses a provider.
    probe = "historic"
    j = db.one(c, "SELECT * FROM jobs WHERE id=:j", j=jid)
    cols = list(j)
    values = dict(j, id=probe, dedupe="different")
    db.execute(
        c,
        "INSERT INTO jobs ("
        + ",".join(cols)
        + ") VALUES ("
        + ",".join(":" + k for k in cols)
        + ")",
        **values,
    )
    proof = {
        "id": "remote",
        "visibility": "private",
        "upload": "processed",
        "processing": "succeeded",
        "channel_id": "owned",
        "verification_transport": transport,
    }
    db.execute(
        c,
        "INSERT INTO intents VALUES ('prior',:j,'youtube','owned','VERIFIED',:p,'',0,0,:t)",
        j=probe,
        p=json.dumps({"remote_id": "remote", "proof": proof}),
        t=db.now(),
    )
    db.execute(
        c,
        "INSERT INTO schedule_benchmarks VALUES ('b','test',:rel,:r,'{}',:t)",
        rel=benchmark.release_hash(),
        r=benchmark.review_identity(result["evidence"]),
        t=db.now(),
    )


def test_mock_proof_rejected_and_kill_switch_hard(studio, monkeypatch):
    monkeypatch.setenv("APPROVAL_MODE", "GUARDED_AUTOPUBLISH")
    _sid, jid, result = studio
    with db.transaction() as c:
        seed_simulated_gates(c, jid, result, transport="simulated")
        assert "REAL_ACCOUNT_TEST_REQUIRED" in guard.release_checks(
            c, "youtube", "private", "b"
        )
        db.execute(c, "INSERT INTO runtime VALUES ('publish_switch',0,'false')")
        assert "PUBLISHING_PAUSED" in guard.release_checks(c, "youtube", "private", "b")


def test_simulated_pass_uses_fenced_policy_and_revocation(studio, monkeypatch):
    monkeypatch.setenv("APPROVAL_MODE", "GUARDED_AUTOPUBLISH")
    sid, jid, result = studio
    with db.transaction() as c:
        seed_simulated_gates(c, jid, result)
        db.execute(c, "UPDATE jobs SET state='REVIEW' WHERE id=:j", j=jid)
        pid = guard.enroll(
            c,
            "youtube",
            "private",
            [sid],
            db.now() + 48 * 3600,
            "b",
            guard.OPT_IN,
            "simulation",
            None,
        )
    assert queue.guarded_once()
    with db.transaction() as c:
        r = db.one(c, "SELECT * FROM intents WHERE job_id=:j", j=jid)
        p = json.loads(r["payload"])
        assert (
            p["guarded_policy_id"] == pid
            and p["visibility"] == "private"
            and p["title"] == "Gameplay at 0:02"
        )
        assert publish_gate(c, r, p)
        db.execute(c, "UPDATE intents SET state='RECONCILE' WHERE id='prior'")
        assert not publish_gate(c, r, p)
        db.execute(c, "UPDATE intents SET state='VERIFIED' WHERE id='prior'")
        db.execute(c, "UPDATE sources SET revoked=1 WHERE id=:s", s=sid)
        assert not publish_gate(c, r, p)
        db.execute(c, "UPDATE sources SET revoked=0 WHERE id=:s", s=sid)
        guard.disable(c, "youtube", pid)
        assert not publish_gate(c, r, p)


def test_audible_stale_version_and_unchecked_copy_do_not_self_approve(
    studio, monkeypatch
):
    sid, jid, r = studio
    with db.transaction() as c:
        seed_simulated_gates(c, jid, r)
        j = db.one(c, "SELECT * FROM jobs WHERE id=:id", id=jid)
        policy = {
            "platform": "youtube",
            "active": 1,
            "expires": db.now() + 7200,
            "benchmark_id": "b",
            "source_grants": json.dumps({sid: j["grant_version"]}),
        }
        event = plan.event_for(c, j, r)
        r["evidence"]["source_probe"]["audio_codec"] = "aac"
        assert (
            guard.candidate_block(c, j, r, event, policy)
            == "HUMAN_AUDIO_REVIEW_REQUIRED"
        )
        r["evidence"]["source_probe"]["audio_codec"] = None
        r["evidence"]["release_sha256"] = "d" * 64
        assert guard.candidate_block(c, j, r, event, policy) == "UNCALIBRATED_REVIEWER"


def test_calibration_rejects_arbitrary_summary_or_outside_path(studio):
    with db.transaction() as c:
        with pytest.raises(ValueError):
            benchmark.import_trial(c, "../not-allowed")
        with pytest.raises(ValueError):
            benchmark.import_trial(c, "missing")
    assert not queue.guarded_once()
