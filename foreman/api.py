"""HTTP API and dashboard.

The server keeps no state of its own: every answer is folded from the event log, so a restarted server shows
the same runs and an interrupted run can be resumed. Visitors can start runs on the built-in bench repository
with scripted workers, or with a model worker using their own key for a known provider. Keys are used for the
run and never written to the log.
"""
from __future__ import annotations

import asyncio
import difflib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from .config import PRESETS, endpoint_allowed, make_workers
from .events import EventLog
from .gate import EvidenceGate, TrustingGate
from .models import Budget
from .orchestrator import Config, Orchestrator
from .receipts import receipts_of, replay, verify_chain
from .state import fold
from .workers.scripted import BEHAVIOURS

WEB = Path(__file__).resolve().parent / "web"
MAX_ACTIVE_RUNS = int(os.environ.get("FOREMAN_MAX_RUNS", "2"))
ALLOW_ANY_ENDPOINT = os.environ.get("FOREMAN_ALLOW_ANY_ENDPOINT") == "1"


class LLMOptions(BaseModel):
    model: str = Field(min_length=1, max_length=120)
    base_url: str = Field(max_length=300)
    api_key: str | None = Field(default=None, max_length=400)
    self_test: bool = False


class StartRun(BaseModel):
    preset: str | None = "mixed"
    workers: list[str] | None = Field(default=None, max_length=12)
    tasks: int = Field(default=12, ge=1, le=30)
    gate: str = Field(default="evidence", pattern="^(evidence|trusting)$")
    concurrency: int = Field(default=4, ge=1, le=6)
    retry_with: str = Field(default="rotate", pattern="^(same|rotate)$")
    max_attempts: int = Field(default=3, ge=1, le=4)
    run_max_tokens: int = Field(default=400_000, ge=1_000, le=2_000_000)
    llm: LLMOptions | None = None


class Server:
    """Owns the log, the shared gate and the live orchestrators."""

    def __init__(self, db: str) -> None:
        if db != ":memory:":
            Path(db).parent.mkdir(parents=True, exist_ok=True)
        self.log = EventLog(db)
        self.gate = EvidenceGate()
        self.key = os.environ.get("FOREMAN_KEY")
        self.live: dict[str, Orchestrator] = {}
        self.lock = threading.Lock()
        self._bench = None

    @property
    def bench(self):
        if self._bench is None:
            from bench import load_bench
            self._bench = load_bench()
        return self._bench

    def start(self, req: StartRun) -> str:
        specs = req.workers or PRESETS.get(req.preset or "", [])
        if not specs:
            raise HTTPException(400, f"unknown preset {req.preset!r}; choose from {sorted(PRESETS)}")
        llm: dict[str, Any] = {}
        if any(s.startswith("llm:") for s in specs) or req.llm:
            if req.llm is None:
                raise HTTPException(400, "llm workers need the llm options (model, base_url, api_key)")
            if not endpoint_allowed(req.llm.base_url, ALLOW_ANY_ENDPOINT):
                raise HTTPException(400, "base_url must be https and one of the known providers")
            llm = {"base_url": req.llm.base_url, "api_key": req.llm.api_key, "self_test": req.llm.self_test,
                   "timeout": 60.0}
            if not any(s.startswith("llm:") for s in specs):
                specs = [f"llm:{req.llm.model}"] + list(specs)
        bench = self.bench
        from dataclasses import replace
        tasks = [replace(t, budget=Budget(max_attempts=req.max_attempts, max_tokens=60_000, max_seconds=120))
                 for t in bench.tasks[: req.tasks]]
        try:
            workers = make_workers(specs, bench.solutions, bench.cheats, llm, delay=0.8)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        gate = self.gate if req.gate == "evidence" else TrustingGate()
        config = Config(concurrency=req.concurrency, retry_with=req.retry_with, backoff_base=0.3,
                        worker_timeout=90, run_max_tokens=req.run_max_tokens, run_max_seconds=600)
        orch = Orchestrator(self.log, gate, workers, config, receipt_key=self.key)
        run_id = f"r{int(time.time() * 1000):x}"
        with self.lock:
            if len(self.live) >= MAX_ACTIVE_RUNS:
                raise HTTPException(429, f"{MAX_ACTIVE_RUNS} runs are already active; wait or kill one")
            self.live[run_id] = orch

        def work() -> None:
            try:
                orch.run(tasks, bench.base, run_id=run_id)
            finally:
                with self.lock:
                    self.live.pop(run_id, None)

        threading.Thread(target=work, daemon=True, name=f"run-{run_id}").start()
        deadline = time.monotonic() + 5
        while not self.log.read(run_id) and time.monotonic() < deadline:
            time.sleep(0.01)  # return only once the run is visible to readers
        return run_id

    def view(self, run_id: str) -> dict[str, Any]:
        events = self.log.read(run_id)
        if not events:
            raise HTTPException(404, f"unknown run {run_id!r}")
        view = fold(events)
        view["live"] = run_id in self.live
        return view


def create_app(db: str | None = None) -> FastAPI:
    server = Server(db or os.environ.get("FOREMAN_DB", "runs/foreman.db"))
    app = FastAPI(title="Foreman", version="0.1.0")
    app.state.server = server

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return (WEB / "index.html").read_text(encoding="utf-8")

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "active_runs": len(server.live), "runs": len(server.log.runs()),
                "signed_receipts": bool(server.key), "sandbox": server.gate.runner.kind}

    @app.get("/api/options")
    def options() -> dict[str, Any]:
        return {"presets": PRESETS, "behaviours": BEHAVIOURS, "max_tasks": 30,
                "tasks": [t.public() for t in server.bench.tasks]}

    @app.post("/api/runs")
    def start(req: StartRun) -> dict[str, str]:
        return {"run_id": server.start(req)}

    @app.get("/api/runs")
    def runs() -> list[dict[str, Any]]:
        out = []
        for run_id in server.log.runs()[-20:]:
            v = fold(server.log.read(run_id))
            out.append({"run_id": run_id, "status": v["status"], "gate": v["gate"], "totals": v["totals"],
                        "started": v.get("started"), "live": run_id in server.live})
        return out[::-1]

    @app.get("/api/runs/{run_id}")
    def run(run_id: str) -> dict[str, Any]:
        return server.view(run_id)

    @app.post("/api/runs/{run_id}/kill")
    def kill(run_id: str) -> dict[str, Any]:
        orch = server.live.get(run_id)
        if orch is None:
            raise HTTPException(409, "run is not active")
        orch.stop("kill switch (dashboard)")
        return {"killed": True}

    @app.post("/api/runs/{run_id}/resume")
    def resume(run_id: str) -> dict[str, Any]:
        view = server.view(run_id)
        if view["live"] or view["status"] != "running":
            raise HTTPException(409, "only an interrupted run can be resumed")
        started = next(e for e in server.log.read(run_id) if e.type == "run.started")
        specs = [f"scripted:{w['behaviour']}" for w in started.data["workers"] if w.get("kind") == "scripted"]
        if len(specs) != len(started.data["workers"]):
            raise HTTPException(409, "runs with model workers cannot be resumed from the dashboard (keys are not stored)")
        bench = server.bench
        orch = Orchestrator(server.log, server.gate, make_workers(specs, bench.solutions, bench.cheats, delay=0.8),
                            Config(**{**started.data["config"]}), receipt_key=server.key)
        with server.lock:
            server.live[run_id] = orch

        def work() -> None:
            try:
                orch.resume(run_id)
            finally:
                with server.lock:
                    server.live.pop(run_id, None)

        threading.Thread(target=work, daemon=True).start()
        return {"resumed": True}

    @app.get("/api/runs/{run_id}/events")
    async def events(run_id: str, after: int = 0) -> StreamingResponse:
        server.view(run_id)

        async def stream():
            last, idle = after, 0.0
            while True:
                batch = await asyncio.to_thread(server.log.read, run_id, last)
                for e in batch:
                    last = e.seq
                    yield f"id: {e.seq}\ndata: {json.dumps(e.to_json())}\n\n"
                if batch:
                    idle = 0.0
                    if any(e.type == "run.finished" for e in batch):
                        yield "event: end\ndata: {}\n\n"
                        return
                else:
                    idle += 0.25
                    if idle >= 15:
                        idle = 0.0
                        yield ": keep-alive\n\n"
                await asyncio.sleep(0.25)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/runs/{run_id}/tasks/{task_id}")
    def task(run_id: str, task_id: str) -> dict[str, Any]:
        view = server.view(run_id)
        if task_id not in view["tasks"]:
            raise HTTPException(404, "unknown task")
        started = next(e for e in server.log.read(run_id) if e.type == "run.started")
        base = json.loads(server.log.get_artifact(started.data["base_artifact"]) or "{}")
        diffs = []
        for e in server.log.read(run_id):
            if e.type == "task.claimed" and e.task_id == task_id:  # only patches a worker submitted
                patch = json.loads(server.log.get_artifact(e.data["patch"]) or "{}")
                text = []
                for path, content in sorted(patch.items()):
                    text += difflib.unified_diff(base.get(path, "").splitlines(), (content or "").splitlines(),
                                                 f"a/{path}", f"b/{path}", lineterm="", n=2)
                diffs.append({"attempt": e.data["attempt"], "worker": e.data["worker"], "diff": "\n".join(text)[:20000]})
        public = next(t for t in started.data["tasks"] if t["id"] == task_id)
        return {"task": public, "state": view["tasks"][task_id], "diffs": diffs}

    @app.get("/api/runs/{run_id}/receipts")
    def receipts(run_id: str) -> dict[str, Any]:
        view = server.view(run_id)
        items = receipts_of(server.log, run_id)
        ok, msg = verify_chain(items, key=server.key, anchor=view["receipt_head"] if items else None)
        ok_log, msg_log = server.log.verify_chain(run_id)
        return {"receipts": items, "chain_ok": ok, "chain": msg, "log_ok": ok_log, "log": msg_log,
                "head": view["receipt_head"]}

    @app.post("/api/runs/{run_id}/replay")
    def replay_run(run_id: str) -> dict[str, Any]:
        view = server.view(run_id)
        if view["live"]:
            raise HTTPException(409, "wait for the run to finish")
        rows = replay(server.log, run_id, EvidenceGate())
        return {"rows": rows, "all_ok": all(r["ok"] for r in rows)}

    return app


app = create_app()
