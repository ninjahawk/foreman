"""Export a read-only copy of the dashboard that needs no server (any static host).

    python scripts/export_site.py --out site

The script starts the real API in-process, runs four runs on the bench repository with the scripted workers
(one of them stopped with the kill switch), and writes:

    site/index.html   the dashboard file from foreman/web, unchanged, plus site_shim.js loaded before it
    site/data.json    every event exactly as it was hashed, every receipt body exactly as it was hashed,
                      the task pages, and the server's own answer to "replay gate"

Nothing in the static copy is taken on trust where it can be checked: the browser recomputes SHA-256 over
the stored strings, checks every link of both chains, and builds the run view from the events it verified.
What it cannot do without a server is run code, so "Start run" plays the matching recording at its recorded
pace and "Replay gate" shows the answer the server gave at export time. Both are labelled on the page.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from foreman.api import create_app  # noqa: E402
from foreman.models import canonical  # noqa: E402

RUNS = [  # (preset, gate, tasks, kill after seconds or None)
    ("mixed", "evidence", 12, None),
    ("mixed", "trusting", 12, None),
    ("hostile", "evidence", 12, None),
    ("honest", "evidence", 12, None),
    ("mixed", "evidence", 30, 6.0),
]
BANNER = """<div id="ro-banner" style="background:#1f2a3a;border-bottom:1px solid #2a313c;padding:9px 20px;font-size:13px;color:#c9d1d9">
<b>Read-only deployment.</b> These are recorded runs of the real server (made by <code>scripts/export_site.py</code>).
Your browser recomputes every SHA-256 of the event log and the receipt chain and builds this view from the events it checked.
<b>Start run</b> plays the matching recording at its recorded pace. Code only runs on a server:
<code>docker build -t foreman . &amp;&amp; docker run -p 7860:7860 foreman</code>
(<a style="color:#58a6ff" href="https://github.com/ninjahawk/foreman">source</a>).
<button class="ghost" id="ro-tamper" style="margin-left:8px;padding:3px 10px">Tamper with one stored event</button>
<span id="ro-tamper-note"></span></div>"""


def wait_finished(client: TestClient, run_id: str, timeout: float = 600) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = client.get(f"/api/runs/{run_id}").json()
        if not v["live"] and v["status"] != "running":
            return
        time.sleep(0.3)
    raise SystemExit(f"run {run_id} did not finish in {timeout} s")


def export(out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(str(Path(tmp) / "site.db"))
        server = app.state.server
        client = TestClient(app)
        data: dict = {"options": client.get("/api/options").json(), "health": client.get("/api/health").json(),
                      "exported": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()), "runs": {}, "order": []}
        for preset, gate, tasks, kill_after in RUNS:
            run_id = client.post("/api/runs", json={"preset": preset, "gate": gate, "tasks": tasks}).json()["run_id"]
            if kill_after:
                time.sleep(kill_after)
                client.post(f"/api/runs/{run_id}/kill")
            wait_finished(client, run_id)
            view = client.get(f"/api/runs/{run_id}").json()
            events = server.log.read(run_id)
            ok, msg = server.log.verify_chain(run_id)
            if not ok:
                raise SystemExit(f"{run_id}: {msg}")
            receipts = client.get(f"/api/runs/{run_id}/receipts").json()
            data["runs"][run_id] = {
                "preset": preset, "gate": gate, "tasks": tasks, "killed": bool(kill_after),
                # the exact bytes each hash was computed over; the browser parses these, nothing else
                "events": [[e.seq, canonical([e.run_id, e.ts, e.type, e.task_id, e.data, e.prev]).decode("utf-8"),
                            e.hash] for e in events],
                "receipt_bodies": {r["hash"]: canonical({k: v for k, v in r.items() if k not in ("hash", "sig")})
                                   .decode("utf-8") for r in receipts["receipts"]},
                "task_pages": {tid: client.get(f"/api/runs/{run_id}/tasks/{tid}").json() for tid in view["tasks"]},
                "replay": client.post(f"/api/runs/{run_id}/replay").json(),
                "server_view": {"status": view["status"], "totals": view["totals"],
                                "receipt_head": view["receipt_head"]},
            }
            data["order"].append(run_id)
            print(f"{run_id} {preset}/{gate} {tasks} tasks: {view['status']}, {view['totals']['accepted']} accepted, "
                  f"{view['totals']['false_done']} false done caught, {len(events)} events")
            time.sleep(0.01)  # run ids come from the clock
        server.log.close()
    page = (ROOT / "foreman" / "web" / "index.html").read_text(encoding="utf-8")
    marker = "<script>\nconst $ = id"
    if page.count(marker) != 1 or page.count("<main>") != 1:
        raise SystemExit("dashboard layout changed: update the two insertion points in export_site.py")
    page = page.replace("<main>", BANNER + "\n<main>").replace(marker, '<script src="site_shim.js"></script>\n' + marker)
    (out / "index.html").write_text(page, encoding="utf-8", newline="\n")
    (out / "site_shim.js").write_text((ROOT / "scripts" / "site_shim.js").read_text(encoding="utf-8"),
                                      encoding="utf-8", newline="\n")
    (out / "data.json").write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (out / ".nojekyll").write_text("", encoding="utf-8")
    return data


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default="site")
    args = ap.parse_args()
    d = export(Path(args.out))
    print(f"wrote {args.out}: {len(d['order'])} runs, {(Path(args.out) / 'data.json').stat().st_size // 1024} KB")
