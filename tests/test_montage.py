import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from studio import montage as m
from studio import store as db


class MontageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.alt = Path(cls.tmp.name) / "scope.mp4"
        # Second original recording and a synthetic music bed; no third-party media.
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "aevalsrc=0.15*sin(2*PI*180*t)*(1+0.5*sin(2*PI*3*t)):s=48000",
                "-t",
                "9",
                "-filter_complex",
                "[0:a]showwaves=s=640x360:mode=line:rate=30:colors=cyan[v]",
                "-map",
                "[v]",
                "-map",
                "0:a",
                "-c:v",
                "libx264",
                "-threads",
                "2",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                str(cls.alt),
            ],
            check=True,
            capture_output=True,
        )

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        tree = Path(self.temp.name)
        engine = create_engine("sqlite:///" + (tree / "db.sqlite").as_posix())
        self.patch = patch.multiple(db, DATA=tree, engine=engine)
        self.patch.start()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.patch.stop)
        self.addCleanup(engine.dispose)
        db.initialize()
        with db.transaction() as c:
            for src in ("fixture-a", "fixture-b"):
                db.register(
                    c,
                    src,
                    "fixture",
                    "Lab",
                    "",
                    "Original fixture. Internal exercises only.",
                    4102444800,
                    [],
                    source_id=src,
                )
        self.a = db.import_file(
            db.ROOT / "fixtures/night-run.mp4",
            "fixture-a",
            "Simulated drive",
            epoch="lab-a",
            offset_ms=5000,
        )
        self.b = db.import_file(
            self.alt, "fixture-b", "Synthesis monitor", epoch="lab-b", offset_ms=8000
        )
        app = FastAPI()
        app.include_router(m.router)
        self.client = TestClient(app)
        self.base = "/api/montages"

    def excerpt(self, job, role, start, end, utc, **extra):
        data = {
            "job_id": job,
            "role": role,
            "credit": "Studio fixture A" if job == self.a else "Studio fixture B",
            "start_ms": start,
            "end_ms": end,
            "asset_utc_ms": utc,
            "uncertainty_ms": 0,
            "region": "NZ_MAINLAND",
            "clock_evidence": "Simulated station UTC for a controlled fixture drill.",
            "observed": "Synthetic fixture role annotation for a chronology test.",
            "rights_reference": "Studio-generated media and synchronization grant for this fixture drill.",
            "permission": "compilation_video",
            "use_original_audio": False,
            **extra,
        }
        r = self.client.post(self.base + "/events", json=data)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["id"]

    def create(self, events, **more):
        return self.client.post(
            self.base,
            json={
                "events": events,
                "title": "Studio chronology",
                "mode": "chronology",
                **more,
            },
        )

    def test_compile_owner_review_music_and_component_withdrawal(self):
        clock = 1770000000000
        a = self.excerpt(
            self.a,
            "footage",
            6000,
            8000,
            clock,
            credit="Night Run / Studio fixture",
            observed="The procedural car approaches the overhead checkpoint.",
        )
        b = self.excerpt(
            self.b,
            "footage",
            2000,
            4000,
            clock + 15000,
            credit="Signal scope / Studio fixture",
            observed="A synthetic cyan waveform is displayed on the second source.",
        )
        track = self.excerpt(
            self.b,
            "soundtrack",
            0,
            5000,
            clock,
            permission="music_sync",
            credit="Studio synthesized tone",
            observed="An original test tone provides the licensed audio bed.",
        )
        res = self.create([b, a], music=track)
        self.assertEqual(res.status_code, 200, res.text)
        mid = res.json()["id"]
        self.assertTrue(
            self.create([a, b], music=track, title="Renamed").json()["deduplicated"]
        )
        self.assertTrue(m.process_once())
        endpoint = f"{self.base}/{mid}"
        info = self.client.get(endpoint).json()
        self.assertEqual(info["state"], "REVIEW", info)
        self.assertEqual(
            self.client.get(endpoint + "/media?download=true").status_code, 409
        )
        t = info["evidence"]["timeline"]
        self.assertEqual([e["event_id"] for e in t], [a, b])
        self.assertEqual([e["output_start_ms"] for e in t], [0, 2000])
        self.assertEqual([e["epoch_start_ms"] for e in t], [11000, 10000])
        self.assertTrue(
            all(e["pts"]["last_frame_pts"] > e["pts"]["first_frame_pts"] for e in t)
        )
        self.assertEqual(info["evidence"]["music"]["event_id"], track)
        review = {
            "version": info["version"],
            "action": "approve",
            "note": "SIMULATED owner review of the timed fixture and credits.",
        }
        artifact=next((db.DATA/"montages"/mid).glob("*/montage.mp4"))
        original=artifact.read_bytes()
        artifact.write_bytes(original+b"unexpected edit")
        self.assertEqual(self.client.post(endpoint+"/review",json=review).status_code,409)
        artifact.write_bytes(original)
        self.assertEqual(
            self.client.post(endpoint + "/review", json=review).status_code, 200
        )
        self.assertEqual(
            self.client.post(endpoint + "/review", json=review).status_code, 409
        )
        response = self.client.get(endpoint + "/media?download=true")
        self.assertEqual(response.status_code, 200)
        if dest := os.getenv("MONTAGE_SAMPLE_DIR"):
            dest = Path(dest)
            dest.mkdir(exist_ok=True, parents=True)
            (dest / "studio-chronology.mp4").write_bytes(response.content)
            (dest / "evidence.json").write_text(
                json.dumps(
                    {
                        "type": "SYNTHETIC_FIXTURE",
                        "human_quality_ratings": 0,
                        "real_creator_permissions_tested": 0,
                        "external_post": False,
                        **info["evidence"],
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
        self.assertEqual(
            self.client.post(self.base + "/events/" + track + "/revoke").status_code,
            200,
        )
        self.assertEqual(
            self.client.get(endpoint + "/media?download=true").status_code, 403
        )
        self.assertEqual(self.client.get(endpoint).status_code, 403)

    def test_verified_phases_auto_selection_and_unlock(self):
        release = m.UNLOCK["NZ_MAINLAND"]
        self.assertEqual(release, 1794999600000)
        ids = [
            self.excerpt(self.a, "countdown", 0, 1000, release - 4000),
            self.excerpt(self.b, "first_gameplay", 0, 1000, release + 1000),
            self.excerpt(self.a, "discovery", 7000, 8000, release - 4000),
            self.excerpt(self.b, "reaction", 6000, 7000, release + 1000),
        ]
        queued = self.client.post(
            self.base + "/auto", json={"title": "Synthetic launch test"}
        )
        self.assertEqual(queued.status_code, 200, queued.text)
        self.assertTrue(self.create(ids, mode="launch_recap").json()["deduplicated"])
        self.assertTrue(m.process_once())
        mid = queued.json()["id"]
        result = self.client.get(self.base + "/" + mid).json()
        self.assertEqual(result["state"], "REVIEW", result)
        self.assertEqual(len(result["evidence"]["qc"]["source_frame_matches"]), 4)
        if dest := os.getenv("MONTAGE_SAMPLE_DIR"):
            dest = Path(dest)
            dest.mkdir(exist_ok=True, parents=True)
            (dest / "launch-phase-drill.mp4").write_bytes(
                self.client.get(self.base + "/" + mid + "/media").content
            )
            (dest / "launch-evidence.json").write_text(
                json.dumps(
                    {
                        "type": "SYNTHETIC_PHASE_DRILL",
                        "editorial_claim": "Simulated phase labels with controlled fixture clocks.",
                        "real_streamers": 0,
                        "external_post": False,
                        **result["evidence"],
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
        early = self.excerpt(
            self.b, "first_gameplay", 0, 1000, release + 1000, region="INDIA"
        )
        self.assertEqual(
            self.create([ids[0], early, *ids[2:]], mode="launch_recap").status_code, 422
        )
        pending = self.create([ids[0], ids[1]]).json()["id"]
        with db.transaction() as c:
            db.execute(c, "UPDATE sources SET revoked=1 WHERE id='fixture-a'")
        self.assertTrue(m.process_once())
        self.assertEqual(
            next(
                i["state"]
                for i in self.client.get(self.base).json()["items"]
                if i["id"] == pending
            ),
            "PARKED",
        )

    def test_ambiguous_clock_and_unlicensed_sound_rejected(self):
        t = 1770000000000
        a = self.excerpt(self.a, "footage", 0, 1000, t, uncertainty_ms=700)
        b = self.excerpt(self.b, "reaction", 0, 1000, t + 1500, uncertainty_ms=100)
        self.assertEqual(self.create([a, b]).status_code, 422)
        self.assertEqual(self.create([a, a]).status_code, 422)
        proof = self.client.get(self.base).json()["events"][0]["proof"]
        proof.update(use_original_audio=True, permission="compilation_video")
        self.assertEqual(
            self.client.post(self.base + "/events", json=proof).status_code, 422
        )
        self.assertEqual(
            self.client.post(
                self.base + "/auto", json={"title": "Missing roles"}
            ).status_code,
            409,
        )
