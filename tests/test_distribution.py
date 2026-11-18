import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from studio.distribution import Response, advance, metrics


def ok(data=None, code=200, **headers):
    return Response(code, data or {}, headers)


class Script:
    """No network. Each expected exchange is consumed in order."""

    def __init__(self, steps):
        self.steps, self.calls = list(steps), []

    def __call__(self, method, url, headers, body=None):
        exp_method, suffix, reply = self.steps.pop(0)
        if method != exp_method or not urlsplit(url).path.endswith(suffix):
            raise AssertionError(f"Expected {exp_method} {suffix}, received {method} {urlsplit(url).path}")
        self.calls.append((method, url, body, headers))
        if isinstance(reply, Exception):
            raise reply
        return reply


class DistributionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "clip.mp4"
        self.file.write_bytes(b"reviewed fixture bytes")
        self.digest = hashlib.sha256(self.file.read_bytes()).hexdigest()
        self.intent = dict(
            intent_id="intent1",
            platform="youtube",
            account_id="testChannel",
            state="READY",
            media_path=str(self.file),
            media_sha256=self.digest,
            title="Fixture",
            caption="Test clip",
        )
        self.env = dict(
            APPROVAL_MODE="HUMAN_APPROVAL",
            YOUTUBE_CHANNEL_ID="testChannel",
            YOUTUBE_ACCESS_TOKEN="mock",
            INSTAGRAM_ACCOUNT_ID="123",
            INSTAGRAM_ACCESS_TOKEN="mock",
            INSTAGRAM_MEDIA_ORIGIN="https://test.example/artifacts",
        )
        self.snapshots = []
        self.identity = ("GET", "/channels", ok({"items": [{"id": "testChannel"}]}))
        self.session = "https://www.googleapis.com/upload/youtube/v3/videos?upload_id=test"
        self.begin = ("POST", "/videos", ok(location=self.session))
        self.ig_identity = ("GET", "/me", ok({"user_id": "123"}))
        self.quota = (
            "GET",
            "/content_publishing_limit",
            ok({"data": [{"quota_usage": 2, "config": {"quota_total": 5}}]}),
        )

    def drive(self, script, gate=lambda: True):
        self.intent = advance(self.intent, self.snapshots.append, gate, transport=script, env=self.env)
        return self.intent

    def test_default_draft_has_no_outbound_requests(self):
        self.env.pop("APPROVAL_MODE")
        self.assertEqual(self.drive(Script([]))["reason"], "draft_only")

    def test_missing_oauth_and_wrong_account(self):
        del self.env["YOUTUBE_ACCESS_TOKEN"]
        self.assertEqual(self.drive(Script([]))["state"], "NEEDS_AUTH")
        self.env["YOUTUBE_ACCESS_TOKEN"] = "mock"
        self.assertEqual(
            self.drive(Script([("GET", "/channels", ok({"items": [{"id": "otherChannel"}]}))]))["reason"],
            "remote_account_mismatch",
        )

    def test_digest_and_rights_before_session(self):
        self.file.write_bytes(b"different")
        self.assertEqual(self.drive(Script([self.identity]))["reason"], "approved_media_digest_mismatch")
        self.file.write_bytes(b"reviewed fixture bytes")
        allowed = iter([True, False])
        self.assertEqual(self.drive(Script([self.identity]), gate=lambda: next(allowed))["state"], "BLOCKED")

    def test_public_requires_independent_flag_and_visibility_is_immutable(self):
        self.intent["visibility"] = "public"
        self.assertEqual(self.drive(Script([]))["reason"], "public_posts_disabled")
        self.intent["visibility"] = "private"
        self.drive(Script([self.identity, self.begin]))
        self.intent["visibility"] = "public"
        self.assertEqual(self.drive(Script([]))["reason"], "intent_changed_after_checkpoint")

    def test_youtube_resume_partial_then_verify(self):
        script = Script([self.identity, self.begin])
        self.assertEqual(self.drive(script)["session_url"], self.session)
        self.assertEqual(json.loads(script.calls[-1][2])["status"]["privacyStatus"], "private")
        script = Script(
            [
                self.identity,
                ("PUT", "/videos", ok(code=308, range="bytes=0-5")),
                ("PUT", "/videos", ok({"id": "vid"}, code=201)),
            ]
        )
        self.assertEqual(self.drive(script)["remote_id"], "vid")
        self.assertEqual(script.calls[-1][2], self.file.read_bytes()[6:])
        result = {
            "id": "vid",
            "snippet": {"channelId": "testChannel"},
            "status": {"privacyStatus": "private", "uploadStatus": "processed"},
            "processingDetails": {"processingStatus": "succeeded"},
        }
        self.assertEqual(
            self.drive(Script([self.identity, ("GET", "/videos", ok({"items": [result]}))]))["state"],
            "VERIFIED",
        )
        self.assertEqual(self.drive(Script([]))["state"], "VERIFIED")
        self.assertIsNone(self.intent["session_url"])

    def test_youtube_lost_receipt_queries_same_session(self):
        self.drive(Script([self.identity, self.begin]))
        self.drive(
            Script([self.identity, ("PUT", "/videos", ok(code=308)), ("PUT", "/videos", TimeoutError())])
        )
        self.assertEqual(self.intent["state"], "PENDING")
        self.drive(Script([self.identity, ("PUT", "/videos", ok({"id": "recovered"}, code=201))]))
        self.assertEqual(self.intent["remote_id"], "recovered")

    def test_session_expiry_prevents_second_insert(self):
        self.drive(Script([self.identity, self.begin]))
        self.drive(Script([self.identity, ("PUT", "/videos", ok(code=410))]))
        self.assertEqual(self.intent["state"], "RECONCILE")
        self.assertEqual(self.intent["session_url"], self.session)

    def test_session_location_allowlist(self):
        result = self.drive(
            Script([self.identity, ("POST", "/videos", ok(location="https://example.org/x"))])
        )
        self.assertEqual(result["reason"], "untrusted_upload_session")

    def test_missing_quota_never_creates_reel(self):
        self.ig()
        self.assertEqual(
            self.drive(Script([self.ig_identity, ("GET", "/content_publishing_limit", ok({"data": []}))]))[
                "reason"
            ],
            "platform_quota_unknown",
        )

    def ig(self):
        self.intent.update(platform="instagram", account_id="123", visibility="public")
        self.env["PUBLIC_POSTS_ENABLED"] = "true"

    def test_reel_reviewed_url_is_bound_to_hash(self):
        self.ig()
        self.intent.update(media_url="https://test.example/artifacts/other.mp4")
        self.assertEqual(self.drive(Script([self.ig_identity]))["reason"], "immutable_media_origin_required")

    def ig_create(self):
        self.ig()
        self.drive(Script([self.ig_identity, self.quota, ("POST", "/media", ok({"id": "456"}))]))

    def test_ig_lost_publish_receipt_stays_parked(self):
        self.ig_create()
        self.drive(
            Script(
                [
                    self.ig_identity,
                    ("GET", "/456", ok({"status_code": "FINISHED"})),
                    self.quota,
                    ("POST", "/media_publish", TimeoutError()),
                ]
            )
        )
        self.assertEqual(self.intent["state"], "RECONCILE")
        self.assertTrue(self.snapshots[-2]["publish_sent"])
        self.assertEqual(self.drive(Script([]))["state"], "RECONCILE")

    def test_crash_after_ig_dispatch_checkpoint_prevents_duplicate(self):
        self.ig_create()

        def kill(snapshot):
            self.snapshots.append(snapshot)
            if snapshot.get("publish_sent"):
                raise RuntimeError("simulated restart")

        with self.assertRaises(RuntimeError):
            advance(
                self.intent,
                kill,
                lambda: True,
                env=self.env,
                transport=Script(
                    [self.ig_identity, ("GET", "/456", ok({"status_code": "FINISHED"})), self.quota]
                ),
            )
        self.intent = self.snapshots[-1]
        self.assertEqual(self.drive(Script([self.ig_identity]))["state"], "RECONCILE")

    def test_ig_requires_owner_readback(self):
        self.ig_create()
        self.drive(
            Script(
                [
                    self.ig_identity,
                    ("GET", "/456", ok({"status_code": "FINISHED"})),
                    self.quota,
                    ("POST", "/media_publish", ok({"id": "789"})),
                ]
            )
        )
        self.assertEqual(self.intent["state"], "PENDING")
        self.drive(
            Script(
                [
                    self.ig_identity,
                    (
                        "GET",
                        "/789",
                        ok({"id": "789", "owner": {"id": "other"}, "media_product_type": "REELS"}),
                    ),
                ]
            )
        )
        self.assertEqual(self.intent["reason"], "remote_media_owner_mismatch")
        self.drive(
            Script(
                [
                    self.ig_identity,
                    ("GET", "/789", ok({"id": "789", "owner": {"id": "123"}, "media_product_type": "REELS"})),
                ]
            )
        )
        self.assertEqual(self.intent["state"], "VERIFIED")

    def test_analytics_missing_field_differs_from_zero(self):
        video = {
            "id": "vid",
            "snippet": {"channelId": "testChannel"},
            "statistics": {"viewCount": "0", "likeCount": "2"},
        }
        script = Script(
            [
                self.identity,
                ("GET", "/videos", ok({"items": [video]})),
                (
                    "GET",
                    "/reports",
                    ok({"columnHeaders": [{"name": "averageViewDuration"}], "rows": [[4.5]]}),
                ),
            ]
        )
        snapshot = metrics("youtube", "testChannel", "vid", transport=script, env=self.env)
        self.assertEqual(snapshot["state"], "PARTIAL")
        self.assertEqual(snapshot["values"]["viewCount"], 0)
        self.assertIsNone(snapshot["values"]["commentCount"])
        self.assertEqual(snapshot["values"]["averageViewDuration"], 4.5)

    def test_quota_response(self):
        error = {"error": {"errors": [{"reason": "quotaExceeded"}]}}
        self.drive(Script([self.identity, ("POST", "/videos", ok(error, code=403))]))
        self.assertEqual(self.intent["reason"], "quota_exhausted")
