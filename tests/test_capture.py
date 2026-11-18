import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid

from studio.capture import CaptureError, CaptureSupervisor, LiveSource, download_url
from studio.capture_discovery import discover_streams
from studio.capture_gateway import receive
from studio.capture_net import _addresses, _host, media_response, probe_file
from studio.capture_store import Ledger


class Response(io.BytesIO):
    def __init__(self, body, **headers):
        super().__init__(body)
        self.headers = headers

    def getheader(self, key, default=None):
        return self.headers.get(key, default)


class SecurityAndDiscovery(unittest.TestCase):
    @patch.dict(os.environ, {"MEDIA_ALLOWED_HOSTS": "media.example"})
    def test_direct_url_policy(self):
        self.assertEqual(_host("https://media.example/stream?sign=test")[1], "media.example")
        for url in (
            "http://media.example/file",
            "https://media.example:8443/f",
            "https://u@media.example/f",
            "https://sub.media.example/f",
            "https://media.example/f#x",
            "file:///etc/hosts",
        ):
            with self.subTest(url=url), self.assertRaises(CaptureError):
                _host(url)
        with (
            patch(
                "socket.getaddrinfo",
                return_value=[
                    (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("1.1.1.1", 443)),
                    (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443)),
                ],
            ),
            self.assertRaisesRegex(CaptureError, "NONPUBLIC"),
        ):
            _addresses("media.example")

    @patch.dict(os.environ, {"MEDIA_ALLOWED_HOSTS": "media.example"})
    def test_redirect_rechecks_allowlist_before_dial(self):
        with (
            patch("studio.capture_net._addresses", return_value=["1.1.1.1"]),
            patch("studio.capture_net._PinnedTLS") as connect,
        ):
            res = connect.return_value.getresponse.return_value
            res.status = 302
            res.getheader.return_value = "https://unlisted.example/video"
            with self.assertRaisesRegex(CaptureError, "HOST_NOT_ALLOWED"):
                with media_response("https://media.example/movie"):
                    self.fail()
            connect.assert_called_once_with("media.example", "1.1.1.1")

    @patch.dict(os.environ, {"TWITCH_APP_TOKEN": "local-test", "TWITCH_CLIENT_ID": "client"})
    def test_discovery_separates_creator_registry(self):
        with patch(
            "studio.capture_discovery._get",
            side_effect=[
                {"client_id": "client"},
                {"data": [{"user_id": "42", "title": "Data"}, {"user_id": "73"}]},
            ],
        ) as request:
            found = discover_streams(["42"], game_id="9")
            self.assertEqual([x["registered_creator"] for x in found], [True, False])
            self.assertIn("game_id=9", request.call_args.args[1])
        with (
            patch("studio.capture_discovery._get", return_value={"client_id": "other"}),
            self.assertRaisesRegex(CaptureError, "MISMATCH"),
        ):
            discover_streams(["42"])

    def test_invalid_source_ids(self):
        for identifier in ("../a", "x/y", "a.b", ""):
            with self.assertRaises(CaptureError):
                LiveSource(identifier, "spool://" + identifier)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg and ffprobe required")
class RecorderIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.media = Path(cls.temp.name)
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=160x90:rate=10",
                "-t",
                "4",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-g",
                "10",
                "-sc_threshold",
                "0",
                "-f",
                "segment",
                "-segment_time",
                "1",
                "-segment_format",
                "mpegts",
                str(cls.media / "%09d.ts"),
            ],
            check=True,
        )

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.spec = LiveSource("pilot", "spool://pilot", "grant-v1")
        self.epoch = str(uuid.uuid4())

    def tearDown(self):
        self.tmp.cleanup()

    def stage(self, indices, epoch=None, grant="grant-v1"):
        inbox = self.root / "inbox" / self.spec.source_id / (epoch or self.epoch)
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / "grant.json").write_text(
            json.dumps({"source_id": self.spec.source_id, "rights_version": grant})
        )
        for i in indices:
            shutil.copyfile(self.media / f"{i:09d}.ts", inbox / f"{i:09d}.ts")
        return inbox

    def test_restart_gap_pins_and_cleanup(self):
        ledger = Ledger(self.root)
        folder = self.stage([0, 1, 3])
        for i in (0, 1, 3):
            ledger.ingest(self.spec, self.epoch, i, folder / f"{i:09d}.ts")
        ledger.cleanup(0)
        rows = ledger.next_batch(self.spec, 20000, 30)
        self.assertEqual([r["seq"] for r in rows], [0, 1])
        self.assertEqual(rows[1]["end_ms"], 2000)
        self.assertTrue(all((self.root / row["path"]).is_file() for row in rows))
        ledger = Ledger(self.root)
        observed = []

        def receive(src, media, epoch, start, end):
            observed.append((src, float(probe_file(media)["format"]["duration"]), epoch, start, end))

        self.assertTrue(ledger.deliver(rows, receive, lambda: True))
        self.assertEqual(observed, [("pilot", 2.0, rows[0]["epoch"], 0, 2000)])
        ledger.cleanup(0)
        tail = ledger.next_batch(self.spec, 20000, 0)
        self.assertEqual(tail[0]["start_ms"], 0)
        self.assertNotEqual(tail[0]["epoch"], rows[0]["epoch"])
        self.assertFalse((self.root / rows[0]["path"]).exists())
        self.assertTrue((self.root / tail[0]["path"]).exists())
        self.assertEqual(ledger.health()[0]["discontinuities"], 1)

    def test_failed_delivery_retries_same_window_then_parks(self):
        ledger = Ledger(self.root)
        folder = self.stage([0, 1])
        ledger.ingest(self.spec, self.epoch, 0, folder / "000000000.ts")

        def fail(*_args):
            raise OSError("fake external outage")

        attempts = []
        for retry in range(3):
            rows = ledger.next_batch(self.spec, 20000, 0)
            attempts.append([r["seq"] for r in rows])
            ledger.deliver(rows, fail, lambda: True)
            if retry == 0:
                ledger.ingest(self.spec, self.epoch, 1, folder / "000000001.ts")
        self.assertEqual(attempts, [[0], [0], [0]])
        self.assertEqual([r["seq"] for r in ledger.next_batch(self.spec, 20000, 0)], [1])
        self.assertEqual(ledger.health()[0]["parked_segments"], 1)
        ledger.cleanup(0)
        self.assertTrue((self.root / rows[0]["path"]).is_file())

    def test_supervisor_pause_revoke_and_resume(self):
        received = threading.Event()

        def accept(*_args):
            received.set()

        supervisor = CaptureSupervisor(self.root, accept, window_seconds=1, poll_seconds=0.03)
        folder = self.stage([0], grant="old-grant")
        try:
            supervisor.sync([self.spec])
            self.assertFalse(received.wait(0.2))
            self.assertTrue((folder / "000000000.ts").exists())
            supervisor.sync([])
            self.assertFalse(received.wait(0.1))
            self.stage([0], str(uuid.uuid4()))
            supervisor.sync([self.spec])
            self.assertTrue(received.wait(5))
        finally:
            supervisor.close()

    def test_corrupt_segment_and_clock_reset(self):
        folder = self.stage([0, 1])
        ledger = Ledger(self.root)
        ledger.ingest(self.spec, self.epoch, 0, folder / "000000000.ts")
        shutil.copyfile(self.media / "000000000.ts", folder / "000000001.ts")
        ledger.ingest(self.spec, self.epoch, 1, folder / "000000001.ts")
        self.assertEqual(ledger.health()[0]["discontinuities"], 1)
        row = ledger.next_batch(self.spec, 500, 0)[0]
        Path(self.root / row["path"]).write_bytes(b"invalid")
        self.assertFalse(ledger.deliver([row], lambda *_: self.fail(), lambda: True))

    def test_download_integrity_and_failure_cleanup(self):
        data = (self.media / "000000000.ts").read_bytes()
        dest = self.root / "vod.ts"
        response = Response(data, **{"Content-Type": "video/mp2t", "Content-Length": str(len(data))})
        with patch("studio.capture_net.media_response", return_value=contextlib.nullcontext(response)):
            download_url("https://test/source", dest)
        self.assertEqual(dest.read_bytes(), data)
        for body, headers in [
            (b"#EXTM3U", {"Content-Type": "application/vnd.apple.mpegurl"}),
            (b"bad", {"Content-Type": "video/mp4", "Content-Length": "8"}),
            (b"invalid data", {"Content-Type": "video/mp4"}),
        ]:
            with patch(
                "studio.capture_net.media_response",
                return_value=contextlib.nullcontext(Response(body, **headers)),
            ):
                with self.assertRaises(CaptureError):
                    download_url("https://test/source", dest)
            self.assertEqual(dest.read_bytes(), data)
            self.assertFalse(list(dest.parent.glob("*.part")))

    def test_creator_push_seals_segments_and_checks_grant(self):
        incoming = self.root / "sender.ts"
        incoming.write_bytes(b"".join(p.read_bytes() for p in sorted(self.media.glob("*.ts"))))
        with incoming.open("rb") as stream:
            with self.assertRaisesRegex(CaptureError, "INACTIVE_SOURCE_GRANT"):
                receive(self.root, self.spec, stream, lambda: False)
            receive(self.root, self.spec, stream, lambda: True, segment_seconds=1)
        sealed = sorted((self.root / "inbox" / "pilot").glob("*/*.ts"))
        self.assertEqual(len(sealed), 4)
        self.assertTrue(all(probe_file(p)["streams"][0]["codec_name"] == "h264" for p in sealed))
        self.assertEqual(
            json.loads((sealed[0].parent / "grant.json").read_text())["rights_version"], "grant-v1"
        )

    def test_only_one_supervisor_owns_capture_volume(self):
        sup = CaptureSupervisor(self.root, lambda *_: None)
        try:
            with self.assertRaisesRegex(CaptureError, "VOLUME_IN_USE"):
                CaptureSupervisor(self.root, lambda *_: None)
        finally:
            sup.close()
        other = CaptureSupervisor(self.root, lambda *_: None)
        other.close()

    @patch.dict(os.environ, {"MEDIA_ALLOWED_HOSTS": "test.example"})
    def test_direct_live_ts_uses_the_same_callback(self):
        stream = Response(
            b"".join(p.read_bytes() for p in sorted(self.media.glob("*.ts"))),
            **{"Content-Type": "video/mp2t"},
        )
        received = threading.Event()
        spec = LiveSource("direct", "https://test.example/live", "grant-a")
        supervisor = CaptureSupervisor(
            self.root, lambda *a: received.set(), window_seconds=1, poll_seconds=0.03
        )
        with patch("studio.capture.media_response", return_value=contextlib.nullcontext(stream)) as fetch:
            try:
                supervisor.sync([spec])
                self.assertTrue(received.wait(5))
                fetch.assert_called_with(spec.url)
                self.assertGreater(supervisor.health()[0]["segments"], 0)
            finally:
                supervisor.close()
