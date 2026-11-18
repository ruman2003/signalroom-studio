import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from studio import editor_review
from studio.media import render_job

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "night-run.mp4"


@pytest.fixture
def fake_ollama(monkeypatch, tmp_path):
    recording = {"cloud_disabled": True, "decisions": [], "captures": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/api/status":
                self.reply({"cloud": {"disabled": recording["cloud_disabled"]}})
            else:
                self.reply({"models": [{"name": "test-vision:local", "digest": "0" * 64}]})

        def reply(self, value):
            data = json.dumps(value).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/api/show":
                self.reply({"capabilities": ["vision"], "details": {"format": "gguf"}})
                return
            prompt = data["messages"][1]
            context = json.loads(prompt["content"])
            images = [base64.b64decode(i) for i in prompt["images"]]
            recording["captures"].append((context, images))
            choice = recording["decisions"].pop(0)
            verdict = {
                "decision": choice,
                "defects": [
                    {
                        "code": "hud_lost",
                        "output_ms": context["output_times_ms"][0],
                        "observation": "Synthetic injected HUD defect",
                    }
                ]
                if choice == "repair"
                else [],
            }
            self.reply({"done": True, "message": {"content": json.dumps(verdict)}})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("REVIEW_MODEL", "test-vision:local")
    monkeypatch.setenv("REVIEW_OLLAMA_PORT", str(server.server_address[1]))
    monkeypatch.setenv("STUDIO_DATA", str(tmp_path / "budget"))
    monkeypatch.setenv("VLM_CALLS_PER_HOUR", "4")
    yield recording
    server.shutdown()
    server.server_close()
    thread.join()


def run(out):
    return render_job(FIXTURE, out, title="Fixture", width=360, start_ms=6000, end_ms=8300, markers_ms=[7000])


def test_comparative_review_uses_new_media_and_rechecks_repair(fake_ollama, tmp_path):
    fake_ollama["decisions"] = ["repair", "no_visible_defect"]
    result = run(tmp_path / "out")
    revisions = result["evidence"]["revisions"]
    assert [r["layout"] for r in revisions] == ["dual_view", "fit"]
    assert result["hard_qc_passed"] and not result["editorial_blocked"]
    assert result["evidence"]["editorial_review"] == "HUMAN_REVIEW_REQUIRED"
    assert len(fake_ollama["captures"]) == 2
    first, second = [imgs for _, imgs in fake_ollama["captures"]]
    assert len(first) == 4 and all(i.startswith(b"\xff\xd8") and len(i) > 1000 for i in first)
    assert first[0] == second[0] and first[1] != second[1]


def test_cloud_preflight_refusal_never_transfers_pixels(fake_ollama, tmp_path):
    fake_ollama["cloud_disabled"] = False
    result = run(tmp_path / "out")
    assert fake_ollama["captures"] == []
    assert result["evidence"]["supervisor"]["reason"] == "CLOUD_DISABLE_UNCONFIRMED"


def test_advisory_defect_survives_failed_independent_recheck(fake_ollama, tmp_path):
    fake_ollama["decisions"] = ["repair", "repair"]
    result = run(tmp_path / "out")
    assert result["editorial_blocked"] and result["hard_qc_passed"]


def test_shared_budget_enforced_across_calls(tmp_path):
    editor_review._reserve(tmp_path, 1)
    with pytest.raises(editor_review.Unavailable, match="HOURLY_CALL_CAP"):
        editor_review._reserve(tmp_path, 1)


def test_quota_during_repair_keeps_original_defect_open(fake_ollama, tmp_path, monkeypatch):
    monkeypatch.setenv("VLM_CALLS_PER_HOUR", "1")
    fake_ollama["decisions"] = ["repair"]
    result = run(tmp_path / "out")
    assert result["editorial_blocked"]
    assert result["evidence"]["supervisor"]["reason"] == "HOURLY_CALL_CAP"
    assert result["evidence"]["unresolved_editorial_defects"][0]["code"] == "hud_lost"
