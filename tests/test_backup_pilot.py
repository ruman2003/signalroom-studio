"""Use a disposable studio and a local-only encrypted repository for the recovery drill."""

from contextlib import closing
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

from scripts.backup_pilot import DrillError, Restic, backup, digest, restore
from studio.capture import CaptureSupervisor, LiveSource
from studio.capture_store import Ledger

PROJECT = Path(__file__).resolve().parents[1]
RESTIC = os.getenv("RESTIC_TEST_BINARY") or shutil.which("restic")


def seed(data):
    env = {**os.environ, "STUDIO_DATA": str(data), "DATABASE_URL": "", "ASR_MODEL_PATH": ""}
    subprocess.run(
        [
            sys.executable,
            "-c",
            "from studio import store; from studio.worker import render_once; "
            "store.initialize(); job=store.demo(); "
            'c=store.engine.connect(); store.execute(c,"UPDATE jobs SET options=:o WHERE id=:j",o=\'{"width":360}\',j=job); '
            "c.commit(); c.close(); assert render_once(); "
            "c=store.engine.connect(); assert store.one(c,'SELECT state FROM jobs WHERE id=:j',j=job)['state']=='REVIEW'; "
            "c.close(); store.engine.dispose()",
        ],
        cwd=PROJECT,
        env=env,
        check=True,
        capture_output=True,
    )
    capture = data / "capture"
    ledger = Ledger(capture)
    spec = LiveSource("drill", "spool://drill", "drill-grant")
    path = data / "sealed.ts"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-i",
            str(PROJECT / "fixtures/night-run.mp4"),
            "-t",
            "2",
            "-map",
            "0:v:0",
            "-c",
            "copy",
            "-f",
            "mpegts",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    ledger.ingest(spec, str(uuid.uuid4()), 0, path)


class ColdPreconditions(unittest.TestCase):
    def test_writer_confirmation_and_active_db_lock(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            data = base / "pilot"
            data.mkdir()
            key = base / "password"
            key.write_text("unit-test-key")
            repo = Restic(base / "backup", key, "unused")
            with self.assertRaisesRegex(DrillError, "writers-stopped"):
                backup(data, repo, writers_stopped=False)
            with closing(sqlite3.connect(data / "studio.db")) as connection:
                connection.execute("CREATE TABLE marker(value TEXT)")
                connection.execute("BEGIN IMMEDIATE")
                with self.assertRaisesRegex(DrillError, "writer is active"):
                    backup(data, repo, writers_stopped=True)
            self.assertFalse(repo.repo.exists())

    def test_running_recorder_refuses_snapshot(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            data = base / "pilot"
            data.mkdir()
            sqlite3.connect(data / "studio.db").close()
            key = base / "password"
            key.write_text("unit-test-key")
            sup = CaptureSupervisor(data / "capture", lambda *_: None)
            try:
                with self.assertRaisesRegex(ValueError, "CAPTURE_WRITER_ACTIVE"):
                    backup(data, Restic(base / "encrypted", key, "unused"), writers_stopped=True)
            finally:
                sup.close()

    def test_repository_cannot_be_inside_source(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            key = base / "password"
            key.write_text("unit-test-key")
            data = base / "pilot"
            data.mkdir()
            with self.assertRaisesRegex(DrillError, "separate"):
                backup(data, Restic(data / "encrypted", key, "unused"), writers_stopped=True)


@unittest.skipUnless(RESTIC and shutil.which("ffmpeg"), "set RESTIC_TEST_BINARY to a verified restic binary")
class EncryptedRestoreDrill(unittest.TestCase):
    def test_encrypted_full_media_and_capture_ledger_recovery(self):
        start = time.monotonic()
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            source = base / "original"
            seed(source)
            password = base / "vault-key"
            password.write_text(secrets.token_urlsafe(48))
            repo = Restic(base / "encrypted", password, RESTIC)
            saved = backup(source, repo, writers_stopped=True)
            repo.run("check", "--read-data")
            fresh = base / "restored"
            loaded = restore(fresh, repo, saved["snapshot"])
            self.assertEqual(saved["file_count"], loaded["file_count"])
            self.assertEqual(
                loaded["checks"],
                {
                    "databases": ["studio.db", "capture/ledger.sqlite3"],
                    "job_inputs": 1,
                    "renders": 1,
                    "ring_segments": 1,
                },
            )
            with self.assertRaisesRegex(DrillError, "fresh"):
                restore(fresh, repo, saved["snapshot"])
            with self.assertRaisesRegex(DrillError, "distinct"):
                restore(source / "nested", repo, saved["snapshot"])
            wrong = base / "wrong-key"
            wrong.write_text(secrets.token_urlsafe(48))
            wrong_repo = Restic(repo.repo, wrong, RESTIC)
            with self.assertRaisesRegex(DrillError, "failed with exit"):
                restore(base / "wrong-restore", wrong_repo, saved["snapshot"])
            self.assertFalse((base / "wrong-restore").exists())
            for root in (source, fresh):
                with closing(sqlite3.connect(root / "studio.db")) as conn:
                    review = conn.execute("SELECT state FROM jobs").fetchone()[0]
                    self.assertEqual(review, "REVIEW")
            source_clip = next((source / "renders").rglob("clip.mp4"))
            restored_clip = next((fresh / "renders").rglob("clip.mp4"))
            self.assertEqual(digest(source_clip), digest(restored_clip))
            subprocess.run(
                ["ffmpeg", "-v", "error", "-nostdin", "-xerror", "-i", str(restored_clip), "-f", "null", "-"],
                capture_output=True,
                check=True,
            )
            name = os.getenv("PILOT_DRILL_REPORT")
            if name:
                payload = {
                    "type": "LOCAL_ENCRYPTED_RESTORE_DRILL",
                    "os": platform.platform(),
                    "restic": subprocess.check_output([RESTIC, "version"], text=True).strip(),
                    "fixture": digest(PROJECT / "fixtures/night-run.mp4"),
                    "restored_clip_sha256": digest(restored_clip),
                    "snapshot_id": loaded["snapshot"],
                    "verified_files": loaded["file_count"],
                    "verified": loaded["checks"],
                    "job_state": review,
                    "restored_video_decode": "passed",
                    "restic_check_read_data": "passed",
                    "wrong_password_rejected": True,
                    "existing_restore_target_rejected": True,
                    "nested_restore_target_rejected": True,
                    "cloud_storage_contacted": False,
                    "elapsed_seconds": round(time.monotonic() - start, 3),
                }
                Path(name).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
