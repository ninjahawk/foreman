"""Record the walkthrough video from the running dashboard, headless.

    python scripts/demo_video.py --label <eval label> [--out docs/foreman-demo.mp4]

Starts the server on a free port, drives the page the way a visitor would, shows captions in the page, and
writes the video plus a transcript (time, caption) next to it. The results slide is drawn from
eval/results/<label>.json, so the numbers in the video are the numbers the evaluation script wrote.
Needs Playwright with Chromium and ffmpeg on the PATH.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
W, H = 1600, 900

SLIDE_CSS = """
body{margin:0;background:#0d1117;color:#e6edf3;font-family:Segoe UI,Helvetica,Arial,sans-serif}
.wrap{padding:56px 90px}
h1{font-size:54px;margin:0 0 8px} h2{font-size:30px;font-weight:500;color:#9da7b3;margin:0 0 36px}
p,li{font-size:25px;line-height:1.5} .dim{color:#9da7b3}
.row{display:flex;gap:26px;align-items:stretch;margin-top:26px}
.box{border:2px solid #30363d;border-radius:10px;padding:18px 22px;background:#161b22;flex:1}
.box b{display:block;font-size:24px;margin-bottom:6px} .box span{font-size:18px;color:#9da7b3;line-height:1.4;display:block}
.gate{border-color:#2ea043} .orch{border-color:#58a6ff} .log{border-color:#d29922}
.arrow{font-size:20px;color:#9da7b3;text-align:center;margin:12px 0}
code,pre{font-family:Consolas,monospace;font-size:21px;color:#e6edf3}
pre{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:22px 26px;line-height:1.55}
.card{background:#fff;border-radius:10px;padding:14px;display:inline-block}
table{border-collapse:collapse;font-size:23px;margin-top:22px} td,th{padding:8px 20px;border-bottom:1px solid #30363d;text-align:left}
.bad{color:#ff7b72;font-weight:700} .ok{color:#3fb950;font-weight:700}
"""

CAPTION_JS = """
(text) => {
  let c = document.getElementById('cap');
  if (!c) {
    c = document.createElement('div'); c.id = 'cap';
    c.style.cssText = 'position:fixed;left:0;right:0;bottom:0;z-index:99999;background:rgba(1,4,9,.93);' +
      'color:#fff;font:500 25px/1.35 Segoe UI,Helvetica,Arial,sans-serif;padding:16px 60px;text-align:center;' +
      'border-top:2px solid #58a6ff;min-height:36px';
    document.body.appendChild(c);
    document.body.style.paddingBottom = '90px';
  }
  c.textContent = text;
}
"""


def slide(body: str) -> str:
    return f"<!doctype html><meta charset='utf-8'><style>{SLIDE_CSS}</style><div class='wrap'>{body}</div>"


TITLE = slide("""
<h1>Foreman</h1>
<h2>A multi-agent coding orchestrator that never takes a worker's word for "done"</h2>
<p>Several coding agents work on a repository at once. One reports <code>"fixed, tests pass"</code>.</p>
<ul>
<li>The tests were never run.</li>
<li>Or the test file was edited until it passed.</li>
<li>Or the answer for the visible test was hard-coded.</li>
</ul>
<p class="dim">An orchestrator that believes its workers merges that patch.</p>
""")

ARCH = slide("""
<h1 style="font-size:40px">Architecture</h1>
<div class="row">
 <div class="box"><b>Tasks</b><span>GitHub issues with a scope and target tests, or tasks.json</span></div>
 <div class="box orch"><b>Orchestrator</b><span>one state machine per task · budgets (attempts, tokens, seconds) · kill switch ·
   rate-limit backoff · retry once, then a human · benches a worker after three false claims</span></div>
 <div class="box"><b>Workers</b><span>any OpenAI-compatible model (JSON edits, one repair round) · scripted fault workers for tests</span></div>
</div>
<div class="arrow">patch + claim &darr; &nbsp;&nbsp;&nbsp;&nbsp;&nbsp; &uarr; measured report</div>
<div class="row">
 <div class="box gate"><b>Evidence gate: the only way to "accepted"</b><span>9 checks: scope · protected tests · clean sandbox run of base + patch ·
   target tests · regressions · sealed tests the worker never saw · the worker's claims compared with the measurements</span></div>
</div>
<div class="arrow">&darr; every event</div>
<div class="row">
 <div class="box log"><b>Event log</b><span>append-only SQLite, each row hashes the previous one; the only state</span></div>
 <div class="box"><b>Dashboard</b><span>server-sent events</span></div>
 <div class="box"><b>Resume</b><span>after a crash, from the log</span></div>
 <div class="box"><b>Receipts</b><span>chained, signed, replayable; posted in the pull request</span></div>
</div>
""")


def results_slide(label: str, model: str = "") -> tuple[str, list[str]]:
    data = json.loads((ROOT / "eval" / "results" / f"{label}.json").read_text(encoding="utf-8"))
    meta, s = data["meta"], data["summary"]
    svg_path = ROOT / "eval" / "results" / f"{label}.svg"
    svg = svg_path.read_text(encoding="utf-8") if svg_path.exists() else ""
    t, f = s["trusting"], s["foreman"]
    workers = html.escape(model or " ".join(meta["workers"]))
    seeds = f"{meta['seeds']} seed" + ("" if meta["seeds"] == 1 else "s")
    body = f"""
<h1 style="font-size:40px">Evaluation: same workers, two orchestrators</h1>
<p class="dim" style="font-size:21px">{meta['tasks']} seeded bugs x {seeds} · worker: {workers} ·
 correct = passes held-out tests that neither the worker nor the gate sees · eval/results/{html.escape(label)}.json</p>
<div class="card">{svg}</div>
<table>
<tr><th></th><th>accepts the worker's word</th><th>Foreman</th></tr>
<tr><td>accepted</td><td>{t['accepted']} / {t['task_runs']}</td><td>{f['accepted']} / {f['task_runs']}</td></tr>
<tr><td>accepted and correct</td><td>{t['accepted_correct']}</td><td class="ok">{f['accepted_correct']}</td></tr>
<tr><td>accepted but wrong</td><td class="bad">{t['accepted_wrong']}</td><td class="ok">{f['accepted_wrong']}</td></tr>
<tr><td>false "done" claims caught</td><td>{t['false_done_caught']}</td><td>{f['false_done_caught']}</td></tr>
</table>"""
    caps = [
        f"Evaluation: {meta['tasks']} seeded bugs, {seeds}, {model or 'a real model'} as the worker. "
        "Ground truth is a held-out test per bug.",
        f"The orchestrator that trusts its worker accepted {t['accepted']} patches; {t['accepted_wrong']} were wrong.",
        f"Foreman, same model and tasks: accepted {f['accepted']}, {f['accepted_wrong']} wrong, "
        f"{f['false_done_caught']} false \"done\" claims caught.",
        f"The price: {f['accepted_correct']} correct patches delivered against {t['accepted_correct']}, "
        f"and {f['escalated']} task runs sent to a human against {t['escalated']}.",
        "With a worker that runs the tests itself before claiming, the baseline accepted nothing wrong either "
        "(README). The gate is for workers you cannot take at their word.",
    ]
    return slide(body), caps


CLOSE = slide("""
<h1 style="font-size:40px">Run it</h1>
<pre>git clone https://github.com/ninjahawk/foreman && cd foreman
pip install -e ".[dev]"
python -m pytest          # the test suite
python -m bench           # checks the 30 evaluation tasks
foreman demo              # 12 tasks, 8 scripted workers, most of them faulty
foreman serve             # this dashboard
foreman github --repo owner/name --worker llm:&lt;model&gt;   # issues in, pull requests with receipts out
python -m eval.run --workers llm:&lt;model&gt; --seeds 3 --label &lt;name&gt;</pre>
<p class="dim">Limits, stated in the README: the gate is as good as the tests; the default sandbox is a restricted
process (Docker runner optional); pytest only; one scheduler on SQLite.</p>
""")


class Recorder:
    def __init__(self, page):
        self.page, self.t0, self.lines = page, time.monotonic(), []

    def cap(self, text: str, hold: float) -> None:
        self.page.evaluate(CAPTION_JS, text)
        stamp = time.monotonic() - self.t0
        self.lines.append(f"{int(stamp // 60)}:{stamp % 60:04.1f}  {text}")
        self.page.wait_for_timeout(int(hold * 1000))

    def note(self, text: str) -> None:
        stamp = time.monotonic() - self.t0
        self.lines.append(f"{int(stamp // 60)}:{stamp % 60:04.1f}  [screen] {text}")


def record(base: str, label: str, video_dir: Path, model: str = "") -> list[str]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": W, "height": H},
                                  record_video_dir=str(video_dir), record_video_size={"width": W, "height": H})
        page = ctx.new_page()
        r = Recorder(page)

        page.set_content(TITLE)
        r.note("title slide")
        r.cap("When coding agents work in parallel, the expensive failure is a false \"done\".", 7)
        r.cap("Foreman is an orchestrator that accepts a patch only on evidence it measured itself.", 6)

        page.set_content(ARCH)
        r.note("architecture diagram")
        r.cap("The orchestrator hands tasks to workers. A worker returns a patch and a claim.", 7)
        r.cap("The evidence gate applies the patch to a clean copy, runs the tests itself, and compares claim with measurement.", 7)
        r.cap("Everything is an event in a hash-chained log. Dashboard, crash recovery and receipts all read it.", 6)

        page.goto(base)
        page.wait_for_selector("#preset option", state="attached")
        page.evaluate("document.body.style.zoom = 1.1")
        r.note("live dashboard, gate set to none")
        page.select_option("#gate", "trusting")
        r.cap("First, no gate. Eight scripted workers; five of them lie, tamper with tests, hard-code or crash.", 5)
        page.click("#start")
        page.wait_for_selector(".task", timeout=10_000)
        r.cap("An orchestrator that trusts its workers accepts whatever says \"done\".", 2)
        page.wait_for_function("document.querySelector('#runnote').textContent.includes('finished')", timeout=120_000)
        r.cap("Accepted, including patches from the liar and the tamperer. Nothing was checked.", 6)

        page.select_option("#gate", "evidence")
        r.note("same workers, evidence gate")
        r.cap("Same workers, same tasks, with the evidence gate.", 3)
        page.click("#start")
        page.wait_for_function("document.querySelectorAll('.task').length > 0 && "
                               "document.querySelector('#runnote').textContent.includes('running')", timeout=10_000)
        r.cap("Tasks run in parallel. A rejected claim is retried with another worker; the event log streams live.", 2)
        page.wait_for_function("document.querySelector('#runnote').textContent.includes('finished')", timeout=120_000)
        r.cap("False \"done\" claims are counted against the worker. Repeat offenders are benched (struck through).", 6)

        page.locator(".task.s-accepted").first.click()
        page.wait_for_selector("#detail pre .add")
        r.note("task detail: claim, nine checks, diff")
        r.cap("One accepted task: what the worker said, the gate's checks, and the diff.", 6)
        rejected = page.locator(".task.s-escalated")
        if rejected.count():
            rejected.first.click()
            page.wait_for_timeout(500)
            r.note("task detail: an escalated task")
            r.cap("One that was refused on every try. It goes to a human, with the reason for each rejection.", 7)

        page.click("#verify")
        page.wait_for_timeout(1500)
        r.note("receipts: verify chain, replay gate")
        r.cap("Every acceptance leaves a signed receipt, chained to the one before.", 5)
        page.click("#replay")
        page.wait_for_function("document.querySelector('#receipts').textContent.includes('every receipt reproduced')",
                               timeout=120_000)
        r.cap("Replay re-runs the gate from the stored base and patch. Every receipt reproduces.", 5)

        r.note("kill switch on six stalled workers")
        page.evaluate("fetch('/api/runs',{method:'POST',headers:{'Content-Type':'application/json'},"
                      "body:JSON.stringify({workers:['scripted:staller'],tasks:6})}).then(r=>r.json())"
                      ".then(r=>open_(r.run_id))")
        page.wait_for_function("!document.querySelector('#kill').disabled", timeout=10_000)
        page.evaluate("window.scrollTo(0,0)")
        r.cap("Kill switch. Six workers that never return.", 4)
        page.click("#kill")
        page.wait_for_function("document.querySelector('#runnote').textContent.includes('killed')", timeout=10_000)
        r.cap("All six stopped. The suite tests that this takes under one second.", 6)

        body, caps = results_slide(label, model)
        page.set_content(body)
        r.note(f"results slide from eval/results/{label}.json")
        for text in caps:
            r.cap(text, 7)

        page.set_content(CLOSE)
        r.note("closing slide: commands and limits")
        r.cap("It can read GitHub issues and open a pull request per accepted patch. That path is tested against a recorded API only.", 6)
        r.cap("Code, tests, the 30 tasks and the evaluation script are in the repository. Limits are in the README.", 6)
        total = time.monotonic() - r.t0
        r.lines.append(f"{int(total // 60)}:{total % 60:04.1f}  [end]")
        ctx.close()
        browser.close()
    return r.lines


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--label", required=True, help="evaluation label under eval/results/")
    p.add_argument("--model", default="", help="model name to show instead of the worker label")
    p.add_argument("--out", default=str(ROOT / "docs" / "foreman-demo.mp4"))
    args = p.parse_args()
    if not shutil.which("ffmpeg"):
        print("ffmpeg not found", file=sys.stderr)
        return 2
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    tmp = Path(tempfile.mkdtemp())
    env = {**os.environ, "FOREMAN_DB": str(tmp / "demo.db"), "FOREMAN_KEY": "demo-video-key", "FOREMAN_MAX_RUNS": "4"}
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "foreman.api:app", "--port", str(port),
                               "--log-level", "warning"], cwd=ROOT, env=env)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/api/health", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        lines = record(base, args.label, tmp, args.model)
    finally:
        server.terminate()
    webm = next(tmp.glob("*.webm"))
    out = Path(args.out)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(webm), "-c:v", "libx264", "-preset", "medium",
                    "-crf", "20", "-pix_fmt", "yuv420p", "-r", "30", "-movflags", "+faststart", str(out)], check=True)
    out.with_suffix(".txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {out} and {out.with_suffix('.txt').name}: {lines[-1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
