"""Headless check of the dashboard: start the server, run the mixed preset, press nothing a user could not.

    python scripts/ui_check.py [--shots docs/]

Exits non-zero if the page does not show what the API reports. Needs `pip install playwright` and a Chromium
(`python -m playwright install chromium`). Not part of the unit tests.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--shots", default=None)
    p.add_argument("--port", type=int, default=0, help="0 = pick a free port")
    args = p.parse_args()
    from playwright.sync_api import sync_playwright

    if not args.port:
        import socket
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            args.port = sock.getsockname()[1]

    env = {**os.environ, "FOREMAN_DB": str(Path(tempfile.mkdtemp()) / "ui.db"), "FOREMAN_KEY": "ui-check-key"}
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "foreman.api:app", "--port", str(args.port),
                               "--log-level", "warning"], cwd=ROOT, env=env)
    base = f"http://127.0.0.1:{args.port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/api/health", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base)
            page.wait_for_selector("#preset option", state="attached")
            page.click("#start")
            page.wait_for_selector(".task", timeout=10_000)
            assert page.locator(".task").count() == 12, "12 task cards"
            page.wait_for_function("document.querySelector('#runnote').textContent.includes('finished')", timeout=90_000)
            accepted = page.locator(".task.s-accepted").count()
            shown = page.locator("#totals .stat b").first.text_content()
            assert shown == f"{accepted}/12", (shown, accepted)
            assert page.locator("#feed div").count() > 40, "event feed is live"
            page.locator(".task.s-accepted").first.click()
            page.wait_for_selector("#detail pre .add")
            assert page.locator("#detail .check.ok").count() >= 8, "the gate's checks are listed"
            page.click("#replay")
            page.wait_for_function("document.querySelector('#receipts').textContent.includes('every receipt reproduced')",
                                   timeout=60_000)
            if args.shots:
                page.screenshot(path=str(Path(args.shots) / "dashboard.png"), full_page=True)
            # kill switch on a run that would never end by itself
            page.select_option("#preset", "hostile")
            page.evaluate("fetch('/api/runs',{method:'POST',headers:{'Content-Type':'application/json'},"
                          "body:JSON.stringify({workers:['scripted:staller'],tasks:6})}).then(r=>r.json())"
                          ".then(r=>open_(r.run_id))")
            page.wait_for_function("!document.querySelector('#kill').disabled", timeout=10_000)
            page.click("#kill")
            page.wait_for_function("document.querySelector('#runnote').textContent.includes('killed')", timeout=10_000)
            assert page.locator(".task.s-killed").count() == 6
            if args.shots:
                page.screenshot(path=str(Path(args.shots) / "killed.png"), full_page=True)
            assert not errors, errors
            browser.close()
        print(f"ui check ok: {accepted}/12 accepted, receipts replayed, kill switch stopped 6 tasks")
        return 0
    finally:
        server.terminate()


if __name__ == "__main__":
    sys.exit(main())
