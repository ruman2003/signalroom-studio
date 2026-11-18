"""SQLite integration drills. MockPlatform deliberately makes no external calls."""

import json
import os
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine

from studio import distribution, distribution_runtime as runtime, learning_ops, server, store as db, worker
from studio.contracts import Publish
from studio.distribution_origin import authorized, media_url


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.engine = create_engine("sqlite:///" + (self.root / "test.db").as_posix())
        self.addCleanup(self.engine.dispose)
        for key, value in (("engine", self.engine), ("DATA", self.root)):
            patcher = patch.object(db, key, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        env_patch = patch.dict(
            os.environ,
            {
                "APPROVAL_MODE": "HUMAN_APPROVAL",
                "YOUTUBE_CHANNEL_ID": "test",
                "YOUTUBE_ACCESS_TOKEN": "mock",
                "PUBLIC_POSTS_ENABLED": "false",
                "PUBLISH_MAX_PER_ACCOUNT_HOUR": "2",
                "PUBLISH_MAX_PER_ACCOUNT_DAY": "8",
            },
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)
        db.initialize()
        source = self.root / "footage.mp4"
        source.write_bytes(b"fixture source")
        with db.transaction() as c:
            self.sid = db.register(
                c, "owned test", "upload", "Test Game", "", "local test grant", db.now() + 99999, ["youtube"]
            )
        self.job = db.import_file(source, self.sid, "Fixture")
        output = self.root / "renders" / self.job / "attempt"
        output.mkdir(parents=True)
        self.path = output / "result.mp4"
        self.path.write_bytes(b"reviewed bytes for mock transport")
        self.digest = db.digest_file(self.path)
        result = {
            "hard_qc_passed": True,
            "video": "result.mp4",
            "evidence": {"output_sha256": self.digest, "spatial": {"layout": "fit"}},
            "duration_ms": 9000,
        }
        with db.transaction() as c:
            db.execute(
                c,
                "UPDATE jobs SET state='APPROVED',result_dir='attempt',result=:r WHERE id=:id",
                r=json.dumps(result),
                id=self.job,
            )

    def queue(self):
        return server.publish(self.job, Publish(platform="youtube", visibility="private", version=1))["id"]

    def test_lease_worker_immutable_receipt_verification_and_metric_window(self):
        iid = self.queue()
        self.assertEqual(iid, self.queue())
        published = (datetime.now(UTC) - timedelta(hours=24, minutes=2)).isoformat()
        calls = []

        def fake(method, url, headers, body):
            calls.append((method, url))
            if "/channels?" in url:
                return distribution.Response(200, {"items": [{"id": "test"}]}, {})
            if method == "POST":
                return distribution.Response(
                    200,
                    {},
                    {"location": "https://www.googleapis.com/upload/youtube/v3/videos?upload_id=fixture"},
                )
            if method == "PUT":
                return (
                    distribution.Response(201, {"id": "remote"}, {})
                    if body
                    else distribution.Response(308, {}, {})
                )
            return distribution.Response(
                200,
                {
                    "items": [
                        {
                            "id": "remote",
                            "snippet": {"channelId": "test", "publishedAt": published},
                            "status": {"uploadStatus": "processed", "privacyStatus": "private"},
                            "processingDetails": {"processingStatus": "succeeded"},
                        }
                    ]
                },
                {},
            )

        with patch.object(distribution, "http", fake):
            for _ in range(3):
                with db.transaction() as c:
                    db.execute(c, "UPDATE intents SET next_run=0 WHERE id=:id", id=iid)
                self.assertTrue(worker.distribute_once())
        with db.transaction() as c:
            row = db.one(c, "SELECT * FROM intents WHERE id=:id", id=iid)
            self.assertEqual(row["state"], "VERIFIED")
            self.assertEqual(sum(m == "POST" for m, _ in calls), 1)
            db.execute(c, "UPDATE intents SET next_run=0 WHERE id=:id", id=iid)
        self.assertTrue(
            runtime.poll_once(fetch=lambda *a, **k: {"state": "PARTIAL", "values": {"viewCount": 0}})
        )
        self.assertFalse(runtime.poll_once(fetch=lambda *a, **k: self.fail("duplicate collection")))
        with db.engine.connect() as c:
            row = db.one(c, "SELECT * FROM metric_windows WHERE intent_id=:id", id=iid)
            self.assertEqual(row["age_hours"], 24)
            data = json.loads(
                db.one(c, "SELECT data FROM observations WHERE id=:id", id=row["observation_id"])["data"]
            )
        self.assertGreaterEqual(data["post_age_hours"], 24)
        self.assertEqual(data["values"]["viewCount"], 0)

    def test_parked_receipt_cannot_spawn_another_intent(self):
        iid = self.queue()
        with db.transaction() as c:
            row = db.one(c, "SELECT payload FROM intents WHERE id=:id", id=iid)
            data = json.loads(row["payload"])
            data.update(state="RECONCILE", publish_sent=True)
            db.execute(
                c, "UPDATE intents SET state='RECONCILE',payload=:p WHERE id=:id", p=json.dumps(data), id=iid
            )
        with self.assertRaises(server.HTTPException) as err:
            server.retry_publishing(iid)
        self.assertEqual(err.exception.status_code, 409)
        self.assertEqual(self.queue(), iid)

    def test_signed_origin_binding(self):
        secret = "x" * 32
        env = {"MEDIA_DELIVERY_SECRET": secret, "INSTAGRAM_MEDIA_ORIGIN": "https://example.org/delivery"}
        from urllib.parse import parse_qs, urlsplit

        parts = urlsplit(media_url({"intent_id": "id", "media_sha256": self.digest}, env))
        q = parse_qs(parts.query)
        with patch.dict(os.environ, env):
            self.assertTrue(authorized("id", self.digest, int(q["expiry"][0]), q["sig"][0]))
            self.assertFalse(authorized("id", "a" * 64, int(q["expiry"][0]), q["sig"][0]))
            self.assertFalse(authorized("id", self.digest, 0, q["sig"][0]))
        with self.assertRaises(distribution.Stop) as err:
            media_url(
                {"intent_id": "id", "media_sha256": self.digest},
                {"INSTAGRAM_MEDIA_ORIGIN": env["INSTAGRAM_MEDIA_ORIGIN"]},
            )
        self.assertEqual(err.exception.reason, "delivery_signing_key_missing")

    def test_study_freeze_and_empty_experiment_hold(self):
        sid = learning_ops.register(
            "owner",
            hypothesis="Preserve HUD in full frame",
            platform="youtube",
            metric="viewCount",
            window=24,
            champion_layout="fit",
            challenger_layout="dual_view",
            holdout_creators=["held"],
        )
        learning_ops.enroll("owner", sid, self.job, "held", "hi", "driving", "night")
        with self.assertRaises(ValueError):
            learning_ops.enroll("owner", sid, self.job, "new", "en", "driving", "night")
        self.assertEqual(learning_ops.evaluate(sid)["decision"], "HOLD")
        with self.assertRaises(ValueError):
            learning_ops.decision("owner", sid, "start")
        self.assertEqual(learning_ops.editorial_options(self.job, {}), {})

    def test_reviewed_media_changed_rejected(self):
        self.path.write_bytes(b"mutated")
        with self.assertRaises(server.HTTPException) as err:
            self.queue()
        self.assertEqual(err.exception.status_code, 409)

    def test_local_cadence(self):
        iid = self.queue()
        row = dict(platform="youtube", account_id="test", id=iid)
        self.assertTrue(runtime.cadence(row))
        self.assertTrue(runtime.cadence(row))
        with patch.dict(os.environ, {"PUBLISH_MAX_PER_ACCOUNT_HOUR": "1"}):
            self.assertFalse(runtime.cadence(dict(row, id="other")))

    def test_public_youtube_requires_private_account_proof(self):
        with patch.dict(os.environ, {"PUBLIC_POSTS_ENABLED": "true"}):
            with self.assertRaises(server.HTTPException) as err:
                server.publish(self.job, Publish(platform="youtube", visibility="public", version=1))
        self.assertEqual(err.exception.status_code, 409)
