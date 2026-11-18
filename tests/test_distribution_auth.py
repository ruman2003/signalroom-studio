import os
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from studio.distribution import Response, Stop
from studio.distribution_auth import _write, begin, exchange, token_for


class OAuthTests(unittest.TestCase):
    """Scripted provider exchanges. No usable account or token is present."""

    def setUp(self):
        self.env = dict(
            YOUTUBE_CHANNEL_ID="test-channel",
            YOUTUBE_REDIRECT_URI="https://test.invalid/oauth-return",
            YOUTUBE_CLIENT_ID="test-client",
            YOUTUBE_CLIENT_SECRET="mock-secret",
            INSTAGRAM_ACCOUNT_ID="123",
            INSTAGRAM_REDIRECT_URI="https://test.invalid/instagram",
            INSTAGRAM_CLIENT_ID="test-ig-client",
            INSTAGRAM_CLIENT_SECRET="mock-ig-secret",
        )
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "oauth.json"

    def test_youtube_exchange_requires_callback_state_and_correct_identity(self):
        url, ctx = begin("youtube", self.env)
        q = parse_qs(urlsplit(url).query)
        self.assertEqual(q["code_challenge_method"], ["S256"])
        self.assertEqual(q["access_type"], ["offline"])
        self.assertNotIn("mock-secret", url)
        calls = []

        def transport(method, uri, headers, body):
            calls.append(uri)
            if uri == "https://oauth2.googleapis.com/token":
                self.assertEqual(parse_qs(body.decode())["code_verifier"], [ctx["verifier"]])
                return Response(
                    200, {"access_token": "mock-new", "refresh_token": "mock-refresh", "expires_in": 3600}, {}
                )
            self.assertEqual(headers["Authorization"], "Bearer mock-new")
            return Response(200, {"items": [{"id": "test-channel"}]}, {})

        with self.assertRaises(ValueError):
            exchange(ctx, ctx["redirect"] + "?state=other&code=test", self.env, transport)
        self.assertEqual(calls, [])
        grant = exchange(ctx, ctx["redirect"] + "?state=" + ctx["state"] + "&code=test", self.env, transport)
        self.assertEqual(grant["account_id"], "test-channel")
        self.assertEqual(grant["refresh_token"], "mock-refresh")
        self.assertEqual(len(calls), 2)

    def test_private_youtube_file_refresh_rotation(self):
        self.env["YOUTUBE_OAUTH_FILE"] = str(self.path)
        _write(
            self.path,
            dict(
                platform="youtube",
                account_id="test-channel",
                access_token="mock-old",
                expires_at=0,
                refresh_token="mock-refresh",
            ),
        )
        calls = []

        def refresh(method, url, headers, body):
            calls.append(url)
            self.assertEqual(parse_qs(body.decode())["grant_type"], ["refresh_token"])
            return Response(
                200, {"access_token": "mock-new", "refresh_token": "mock-rotated", "expires_in": 3600}, {}
            )

        for _ in range(2):
            self.assertEqual(token_for("youtube", "test-channel", self.env, refresh), "mock-new")
        self.assertEqual(calls, ["https://oauth2.googleapis.com/token"])
        self.assertIn("mock-rotated", self.path.read_text())
        if os.name != "nt":
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(Stop):
            token_for("youtube", "other", self.env, refresh)

    def test_ig_exchange_verifies_identity_and_refreshes_only_valid_long_lived_token(self):
        import time

        self.env["INSTAGRAM_OAUTH_FILE"] = str(self.path)
        url, ctx = begin("instagram", self.env)
        self.assertEqual(urlsplit(url).netloc, "www.instagram.com")

        def transport(method, uri, headers, body):
            parts = urlsplit(uri)
            if parts.path == "/oauth/access_token":
                self.assertEqual(parse_qs(body.decode())["grant_type"], ["authorization_code"])
                return Response(200, {"data": [{"access_token": "mock-short", "user_id": "123"}]}, {})
            if parts.path == "/access_token":
                self.assertEqual(parse_qs(parts.query)["grant_type"], ["ig_exchange_token"])
                return Response(200, {"access_token": "mock-long", "expires_in": 5184000}, {})
            if parts.path == "/refresh_access_token":
                self.assertEqual(parse_qs(parts.query)["grant_type"], ["ig_refresh_token"])
                return Response(200, {"access_token": "mock-renew", "expires_in": 5184000}, {})
            return Response(200, {"user_id": "123"}, {})

        grant = exchange(ctx, ctx["redirect"] + "?state=" + ctx["state"] + "&code=test", self.env, transport)
        self.assertEqual(grant["access_token"], "mock-long")
        grant["expires_at"] = time.time() + 3600
        _write(self.path, grant)
        self.assertEqual(token_for("instagram", "123", self.env, transport), "mock-renew")
        grant["expires_at"] = 0
        _write(self.path, grant)
        with self.assertRaises(Stop):
            token_for(
                "instagram", "123", self.env, lambda *a: self.fail("expired grant must be renewed by owner")
            )

    def test_credentials_not_disclosed_to_redirect_target(self):
        url, ctx = begin("youtube", self.env)
        with self.assertRaises(ValueError):
            exchange(
                ctx,
                "https://different.invalid/oauth-return?state=" + ctx["state"] + "&code=ignored",
                self.env,
                lambda *a: self.fail("invalid callback must not reach network"),
            )
