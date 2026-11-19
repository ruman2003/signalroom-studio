"""Run a private desktop/phone browser drill against a disposable local studio."""

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def exercise(url):
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 960})
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url)
        page.get_by_role("button", name="Import footage").click()
        page.get_by_role("button", name="Register upload source").click()
        page.get_by_label("Creator or source name").fill("Browser drill")
        page.get_by_label("Permission record").fill(
            "Original studio fixture for offline browser verification"
        )
        page.get_by_label("Grant expires on").fill("2030-01-01")
        page.get_by_label("I hold permission").check()
        page.get_by_role("button", name="Register source", exact=True).click()
        page.get_by_label("Clip title").fill("Browser test drive")
        page.get_by_label("Video file").set_input_files(
            str(ROOT / "fixtures/night-run.mp4")
        )
        page.get_by_label("This footage is covered").check()
        page.get_by_role("button", name="Queue footage").click()
        page.get_by_text("Footage queued", exact=True).first.wait_for()
        page.get_by_role("button", name="Clip library").first.click()
        page.locator(".badge.review").first.wait_for(timeout=120000)
        page.get_by_role("button", name="Browser test drive", exact=False).click()
        page.locator("video").last.wait_for()
        for _ in range(60):
            media = page.locator("video").evaluate_all(
                "els=>els.map(v=>[v.videoWidth,v.videoHeight,v.duration])"
            )
            if len(media) == 2 and all(m[0] > 0 for m in media):
                break
            time.sleep(0.1)
        job_url = page.locator("video").last.get_attribute("src").split("/media/")[0]
        metadata = page.request.get(url + job_url).json()["result"]
        expected_duration = metadata["duration_ms"] / 1000
        assert metadata["hard_qc_passed"]
        page.get_by_label("Review note").fill(
            "Original and vertical media decoded in a simulated owner review."
        )
        page.get_by_role("button", name="Approve draft").click()
        page.locator(".badge.approved").first.wait_for()
        page.get_by_role("button", name="Publishing", exact=True).click()
        page.get_by_role("button", name="Pause publishing").click()
        page.locator("dialog").get_by_role("button", name="Pause publishing").click()
        page.get_by_role("button", name="Resume publishing").click()
        page.get_by_role("button", name="Pause publishing").wait_for()
        page.get_by_role("button", name="Settings", exact=True).click()
        page.get_by_role("button", name="Spatial editor").click()
        page.get_by_text("A05 · Spatial editor", exact=True).wait_for()
        page.get_by_role("button", name="Close dialog").click()
        page.set_viewport_size({"width": 390, "height": 844})
        page.reload()
        page.get_by_role("button", name="Open navigation").click()
        page.get_by_role("button", name="Control room", exact=True).click()
        page.get_by_role("heading", name="Control room").wait_for()
        width = page.evaluate("document.documentElement.scrollWidth")
        browser.close()
    assert not errors and width == 390 and media[0] == [960, 540, 16], (
        errors,
        width,
        media,
    )
    assert media[1][:2] == [1080, 1920] and 0 < expected_duration <= 16
    assert abs(media[1][2] - expected_duration) < 0.1, (media, expected_duration)
    return dict(
        creator_grant=True,
        uploaded=True,
        reviewed=True,
        approved=True,
        pause_and_resume=True,
        role_evidence=True,
        original_and_draft=media,
        mobile_width=width,
        page_errors=errors,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--app-python", default=sys.executable)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        env = dict(
            os.environ,
            APP_ENV="development",
            APPROVAL_MODE="DRAFT_ONLY",
            PUBLIC_POSTS_ENABLED="false",
            DATABASE_URL="",
            STUDIO_DATA=temp,
            REVIEW_MODEL="",
            ASR_MODEL_PATH="",
        )
        url = f"http://127.0.0.1:{port}"
        proc = subprocess.Popen(
            [args.app_python, "-m", "studio", "--no-demo", "--port", str(port)],
            env=env,
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            for _ in range(200):
                try:
                    with urlopen(url + "/healthz", timeout=1):
                        break
                except OSError:
                    if proc.poll() is not None:
                        raise RuntimeError("Studio startup failed")
                    time.sleep(0.2)
            print(json.dumps(exercise(url), indent=2))
        finally:
            import psutil

            children = (
                psutil.Process(proc.pid).children(recursive=True)
                if proc.poll() is None
                else []
            )
            proc.terminate()
            for child in children:
                try:
                    child.terminate()
                except psutil.NoSuchProcess:
                    pass
            psutil.wait_procs(children, timeout=10)
            proc.wait(timeout=30)
