"""Headless check of the read-only copy written by export_site.py (or of a deployed copy).

    python scripts/site_check.py --dir site            serves the folder under /foreman/ and checks it
    python scripts/site_check.py --url https://...     checks a deployed copy

Exits non-zero unless: the browser's own fold of every run equals what the server reported at export time,
both chains verify, a tampered event is detected, and "Start run" plays a recording to its end.
"""
from __future__ import annotations

import argparse
import functools
import http.server
import json
import shutil
import tempfile
import threading
from pathlib import Path


def serve(folder: Path) -> tuple[http.server.ThreadingHTTPServer, str]:
    root = Path(tempfile.mkdtemp())
    shutil.copytree(folder, root / "foreman")  # a sub-path, like a project page
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a, **k) -> None:
            pass

    handler = functools.partial(Quiet, directory=str(root))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/foreman/"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="site")
    ap.add_argument("--url", default=None)
    ap.add_argument("--shot", default=None)
    args = ap.parse_args()
    from playwright.sync_api import sync_playwright

    srv = None
    url = args.url
    if not url:
        srv, url = serve(Path(args.dir))
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(url)
        page.wait_for_selector("#runs option", state="attached", timeout=20_000)
        data = page.evaluate("fetch('data.json').then(r => r.json())")
        assert len(data["order"]) >= 4
        for run_id in data["order"]:
            want = data["runs"][run_id]["server_view"]
            got = page.evaluate("id => fetch('/api/runs/' + id).then(r => r.json())", run_id)
            assert got["status"] == want["status"] and got["totals"] == want["totals"], (run_id, got["totals"], want)
            assert got["receipt_head"] == want["receipt_head"], run_id
            rc = page.evaluate("id => fetch('/api/runs/' + id + '/receipts').then(r => r.json())", run_id)
            assert rc["chain_ok"] and rc["log_ok"], (run_id, rc["chain"], rc["log"])
            assert len(rc["receipts"]) == want["totals"]["accepted"], run_id
        # tampering with one stored event must be detected, and undone cleanly
        page.click("#ro-tamper")
        page.wait_for_function("document.querySelector('#receipts').textContent.includes('does not match its hash')")
        page.click("#ro-tamper")
        page.wait_for_function("document.querySelector('#receipts').textContent.includes('events, chain intact')")
        # a recording played from the Start button
        page.select_option("#preset", "mixed")
        page.click("#start")
        page.wait_for_function("document.querySelectorAll('.task.s-queued').length > 0", timeout=10_000)
        page.wait_for_function("document.querySelector('#runnote').textContent.includes('finished')", timeout=120_000)
        first = data["runs"][data["order"][0]]["server_view"]["totals"]
        assert page.locator(".task.s-accepted").count() == first["accepted"]
        page.locator(".task.s-accepted").first.click()
        page.wait_for_selector("#detail pre .add")
        page.click("#replay")
        page.wait_for_function("document.querySelector('#receipts').textContent.includes('every receipt reproduced')")
        if args.shot:
            page.screenshot(path=args.shot, full_page=True)
        assert not errors, errors
        browser.close()
    if srv:
        srv.shutdown()
    print(json.dumps({"ok": True, "url": url, "runs": len(data["order"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
