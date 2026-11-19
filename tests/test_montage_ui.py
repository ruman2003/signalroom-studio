"""Optional real-browser check of the integrated application against a disposable ledger."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.request import urlopen


class MontageBrowserTest(unittest.TestCase):
    @unittest.skipUnless(
        os.getenv("STUDIO_BROWSER_CHANNEL"),
        "set STUDIO_BROWSER_CHANNEL for a local browser drill",
    )
    def test_register_excerpt_via_integrated_console(self):
        from playwright.sync_api import sync_playwright

        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as scratch:
            env = {
                **os.environ,
                "STUDIO_DATA": scratch,
                "DATABASE_URL": "",
                "APP_ENV": "development",
                "APPROVAL_MODE": "DRAFT_ONLY",
                "PUBLIC_POSTS_ENABLED": "false",
            }
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            url = f"http://127.0.0.1:{port}"
            code = (
                "from studio import store; store.initialize(); store.demo(); "
                f"import uvicorn; uvicorn.run('studio.server:app',host='127.0.0.1',port={port},log_level='error')"
            )
            with subprocess.Popen(
                [sys.executable, "-c", code],
                env=env,
                cwd=root,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            ) as server:
                try:
                    for _ in range(60):
                        if server.poll() is not None:
                            self.fail(
                                server.stderr.read().decode(errors="replace")[-1000:]
                            )
                        try:
                            urlopen(url + "/", timeout=2).close()
                            break
                        except OSError:
                            time.sleep(0.2)
                    with sync_playwright() as pw:
                        browser = pw.chromium.launch(
                            channel=os.environ["STUDIO_BROWSER_CHANNEL"], headless=True
                        )
                        page = browser.new_page(viewport={"width": 1280, "height": 900})
                        errors = []
                        page.on("pageerror", lambda err: errors.append(str(err)))
                        page.goto(url)
                        page.locator("[data-nav=montage]").click()
                        page.get_by_role("heading", name="Compilation desk").wait_for()
                        page.get_by_text(
                            "Register a licensed excerpt", exact=True
                        ).click()
                        form = page.locator("[data-excerpt]")
                        for key, value in {
                            "credit": "Browser drill",
                            "start": "0",
                            "end": "1",
                            "clock": "2026-11-18T11:00",
                            "uncertainty": "50",
                            "clock_evidence": "Controlled test clock and fixture.",
                            "observed": "Synthetic checkpoint recording.",
                            "rights_reference": "Project-owned original fixture.",
                        }.items():
                            form.locator(f"[name={key}]").fill(value)
                        form.locator("[name=role]").select_option("footage")
                        form.get_by_role("button", name="Register excerpt").click()
                        page.locator("[data-build] input[type=checkbox]").wait_for(
                            timeout=10000
                        )
                        self.assertEqual(errors, [])
                        page.set_viewport_size({"width": 390, "height": 844})
                        width = page.evaluate("document.documentElement.scrollWidth")
                        self.assertLessEqual(width, 390)
                        if name := os.getenv("MONTAGE_UI_REPORT"):
                            Path(name).write_text(
                                json.dumps(
                                    {
                                        "type": "LOCAL_BROWSER_DRILL",
                                        "browser": browser.version,
                                        "route": "Launch montages",
                                        "fixture_excerpt_registered": True,
                                        "mobile_viewport_width": 390,
                                        "document_width": width,
                                        "page_errors": errors,
                                    },
                                    indent=2,
                                ),
                                encoding="utf-8",
                            )
                        browser.close()
                finally:
                    server.terminate()
                    server.wait(timeout=10)
