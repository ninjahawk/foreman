"""Read model: fold a run's events into the view the dashboard, the CLI and the evaluation use."""
from __future__ import annotations

from typing import Any, Iterable

from .events import Event

_STATE_BY_EVENT = {
    "task.queued": "queued", "task.started": "running", "task.verifying": "verifying",
    "task.accepted": "accepted", "task.retrying": "retrying", "task.escalated": "escalated",
    "task.killed": "killed",
}


def fold(events: Iterable[Event]) -> dict[str, Any]:
    run: dict[str, Any] = {"run_id": None, "status": "empty", "gate": None, "workers": [], "tasks": {},
                           "totals": {"accepted": 0, "escalated": 0, "killed": 0, "claims": 0, "rejected_claims": 0,
                                      "false_done": 0, "budget_trips": 0, "worker_crashes": 0, "rate_limits": 0,
                                      "tokens": 0},
                           "quarantined": [], "receipt_head": None, "last_seq": 0}
    tasks: dict[str, dict[str, Any]] = run["tasks"]
    tot = run["totals"]
    for e in events:
        run["run_id"], run["last_seq"] = e.run_id, e.seq
        d = e.data
        if e.type == "run.started":
            run.update(status="running", gate=d.get("gate"), workers=d.get("workers", []), started=e.ts)
            for t in d.get("tasks", []):
                tasks[t["id"]] = {"id": t["id"], "title": t["title"], "scope": t["scope"], "state": "queued",
                                  "attempts": 0, "worker": None, "reasons": [], "false_claims": [], "tokens": 0,
                                  "receipt": None, "history": []}
            continue
        if e.type == "run.resumed":
            run["status"] = "running"
        elif e.type == "run.killed":
            run["status"], run["kill_reason"] = "killed", d.get("reason")
        elif e.type == "run.finished":
            run["status"] = "killed" if d.get("killed") else "finished"
            run["seconds"], run["receipt_head"] = d.get("seconds"), d.get("receipt_head")
        elif e.type == "worker.quarantined":
            run["quarantined"].append(d.get("worker"))
        t = tasks.get(e.task_id or "")
        if t is None:
            continue
        if e.type in _STATE_BY_EVENT:
            t["state"] = _STATE_BY_EVENT[e.type]
        if e.type == "task.started":
            t["attempts"], t["worker"] = d.get("attempt", 0), d.get("worker")
        elif e.type == "task.claimed":
            tokens = d.get("usage", {}).get("tokens_in", 0) + d.get("usage", {}).get("tokens_out", 0)
            t["tokens"] += tokens
            tot["tokens"] += tokens
            tot["claims"] += 1
            t["history"].append({"attempt": d.get("attempt"), "worker": d.get("worker"), "done": d.get("done"),
                                 "says_tests_pass": d.get("says_tests_pass"), "summary": d.get("summary")})
        elif e.type == "gate.report" and t["history"]:
            t["history"][-1]["gate"] = {"accepted": d.get("accepted"), "reasons": d.get("reasons"),
                                        "checks": d.get("checks"), "false_claims": d.get("false_claims"),
                                        "seconds": d.get("seconds")}
        elif e.type == "task.rejected":
            t["reasons"], t["false_claims"] = d.get("reasons", []), d.get("false_claims", [])
            tot["rejected_claims"] += 1
            if t["history"] and t["history"][-1].get("done"):
                tot["false_done"] += 1
        elif e.type == "task.accepted":
            t["receipt"] = d.get("receipt")
            t["reasons"] = []
            tot["accepted"] += 1
            run["receipt_head"] = d["receipt"]["hash"]
        elif e.type == "task.escalated":
            t["escalation"] = d.get("reason")
            tot["escalated"] += 1
        elif e.type == "task.killed":
            tot["killed"] += 1
        elif e.type == "budget.tripped":
            tot["budget_trips"] += 1
        elif e.type == "worker.crashed":
            tot["worker_crashes"] += 1
        elif e.type == "worker.rate_limited":
            tot["rate_limits"] += 1
        elif e.type == "task.attempt_failed":
            t["reasons"] = [d.get("reason")]
            t["history"].append({"attempt": d.get("attempt"), "worker": d.get("worker"), "failed": d.get("reason"),
                                 "detail": d.get("detail")})
    return run
