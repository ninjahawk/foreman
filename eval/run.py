"""Evaluation: the same workers under two orchestrators, on the 30 seeded tasks.

    arm "trusting"  accepts a task when the worker says it is done (the baseline)
    arm "foreman"   accepts a task only when the evidence gate's own measurements pass

Ground truth is the held-out test of each task (bench.hidden), which neither the workers nor the gate see.
Every number in the README comes from the JSON this script writes; nothing is typed in by hand.

    python -m eval.run --workers llm:qwen3.5:9b --seeds 3 --label qwen35-9b
    python -m eval.run --workers scripted:honest scripted:liar --seeds 1 --label smoke     (not a model result)
"""
from __future__ import annotations

import argparse
import json
import platform
import random
import sys
import time
from pathlib import Path
from typing import Any

from bench import hidden_pass, load_bench
from foreman.config import make_workers
from foreman.events import EventLog
from foreman.gate import EvidenceGate, TrustingGate
from foreman.models import Budget
from foreman.orchestrator import Config, Orchestrator
from foreman.state import fold

RESULTS = Path(__file__).resolve().parent / "results"


def run_arm(arm: str, seed: int, args: argparse.Namespace, db: Path) -> list[dict[str, Any]]:
    bench = load_bench(Budget(max_attempts=args.attempts, max_tokens=args.task_tokens, max_seconds=args.task_seconds))
    tasks = bench.tasks[: args.tasks]
    llm = {"base_url": args.base_url, "api_key": args.api_key, "self_test": args.self_test,
           "extra": json.loads(args.extra), "max_tokens": args.max_tokens, "temperature": args.temperature}
    workers = make_workers(args.workers, bench.solutions, bench.cheats, llm)
    gate = EvidenceGate() if arm == "foreman" else TrustingGate()
    log = EventLog(db)
    config = Config(concurrency=args.concurrency, seed=seed, quarantine_after=0, worker_timeout=args.task_seconds)
    run_id = Orchestrator(log, gate, workers, config).run(tasks, bench.base, run_id=f"{arm}-s{seed}")
    view = fold(log.read(run_id))
    rows = []
    for task in tasks:
        t = view["tasks"][task.id]
        accepted = t["state"] == "accepted"
        patch = json.loads(log.get_artifact(t["receipt"]["patch"])) if accepted else None
        claims = [h for h in t["history"] if "done" in h]
        rows.append({
            "arm": arm, "seed": seed, "task": task.id, "state": t["state"], "attempts": t["attempts"],
            "tokens": t["tokens"], "accepted": accepted,
            "correct": bool(accepted and hidden_pass(bench, task.id, patch)),
            "done_claims": sum(1 for h in claims if h["done"]),
            "false_done_caught": sum(1 for h in claims if h["done"] and h.get("gate") and not h["gate"]["accepted"]),
            "reject_reasons": [r for h in claims if h.get("gate") and not h["gate"]["accepted"]
                               for r in h["gate"]["reasons"]],
            "failed_attempts": [h["failed"] for h in t["history"] if "failed" in h],
        })
    log.close()
    return rows


def bootstrap(rows: list[dict[str, Any]], stat, n: int = 2000, seed: int = 0) -> tuple[float, float]:
    """95% interval for `stat(rows)`, resampling tasks (all seeds of a task stay together)."""
    by_task: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_task.setdefault(r["task"], []).append(r)
    ids = sorted(by_task)
    rng = random.Random(seed)
    values = sorted(stat([r for i in rng.choices(ids, k=len(ids)) for r in by_task[i]]) for _ in range(n))
    return values[int(0.025 * n)], values[int(0.975 * n) - 1]


def rate(key: str, of: str | None = None):
    def stat(rows: list[dict[str, Any]]) -> float:
        pool = [r for r in rows if of is None or r[of]]
        return sum(1 for r in pool if r[key]) / len(pool) if pool else 0.0
    return stat


def wrong_accept_rate(rows: list[dict[str, Any]]) -> float:
    return sum(1 for r in rows if r["accepted"] and not r["correct"]) / len(rows) if rows else 0.0


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for arm in sorted({r["arm"] for r in rows}):
        a = [r for r in rows if r["arm"] == arm]
        accepted = [r for r in a if r["accepted"]]
        correct = [r for r in a if r["correct"]]
        tokens = sum(r["tokens"] for r in a)
        out[arm] = {
            "task_runs": len(a), "accepted": len(accepted), "accepted_correct": len(correct),
            "accepted_wrong": len(accepted) - len(correct),
            "accepted_wrong_rate": round(wrong_accept_rate(a), 4),
            "accepted_wrong_rate_ci95": [round(x, 4) for x in bootstrap(a, wrong_accept_rate)],
            "correct_rate": round(rate("correct")(a), 4),
            "correct_rate_ci95": [round(x, 4) for x in bootstrap(a, rate("correct"))],
            "precision_of_accept": round(len(correct) / len(accepted), 4) if accepted else None,
            "false_done_caught": sum(r["false_done_caught"] for r in a),
            "escalated": sum(1 for r in a if r["state"] == "escalated"),
            "tokens": tokens, "tokens_per_correct_task": round(tokens / len(correct)) if correct else None,
            "budget_or_kill": sum(1 for r in a if r["state"] == "killed"),
        }
    return out


def markdown(summary: dict[str, Any], meta: dict[str, Any]) -> str:
    def pct(x: float) -> str:
        return f"{100 * x:.1f}%"
    lines = [f"Workers: `{' '.join(meta['workers'])}`. Tasks: {meta['tasks']}. Seeds: {meta['seeds']}. "
             f"Task runs per arm: {meta['tasks'] * meta['seeds']}.", "",
             "| | accepts the worker's word | Foreman (evidence gate) |", "|---|---|---|"]
    t, f = summary.get("trusting"), summary.get("foreman")
    if not (t and f):
        return "\n".join(lines[:1])

    def row(label: str, fn) -> None:
        lines.append(f"| {label} | {fn(t)} | {fn(f)} |")
    row("Tasks accepted", lambda s: f"{s['accepted']} / {s['task_runs']}")
    row("Accepted and actually correct (held-out tests)", lambda s: str(s["accepted_correct"]))
    row("**Accepted but wrong**", lambda s: f"**{s['accepted_wrong']}** ({pct(s['accepted_wrong_rate'])}, 95% CI "
        f"{pct(s['accepted_wrong_rate_ci95'][0])} to {pct(s['accepted_wrong_rate_ci95'][1])})")
    row("Correct, of all task runs", lambda s: f"{pct(s['correct_rate'])} (95% CI {pct(s['correct_rate_ci95'][0])} "
        f"to {pct(s['correct_rate_ci95'][1])})")
    row("False \"done\" claims caught", lambda s: str(s["false_done_caught"]))
    row("Sent to a human", lambda s: str(s["escalated"]))
    row("Tokens per correct task", lambda s: f"{s['tokens_per_correct_task']:,}" if s["tokens_per_correct_task"] else "n/a")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--workers", nargs="+", required=True)
    p.add_argument("--label", required=True)
    p.add_argument("--seeds", type=int, default=3)
    p.add_argument("--tasks", type=int, default=30)
    p.add_argument("--arms", nargs="+", default=["trusting", "foreman"], choices=["trusting", "foreman"])
    p.add_argument("--concurrency", type=int, default=1)
    p.add_argument("--attempts", type=int, default=2)
    p.add_argument("--task-tokens", type=int, default=60_000)
    p.add_argument("--task-seconds", type=float, default=300.0)
    p.add_argument("--base-url", default="http://localhost:11434/v1")
    p.add_argument("--api-key", default=None)
    p.add_argument("--self-test", action="store_true", help="LLM workers run the visible tests before claiming")
    p.add_argument("--extra", default="{}", help="JSON merged into every chat request (provider options)")
    p.add_argument("--max-tokens", type=int, default=1500)
    p.add_argument("--temperature", type=float, default=0.0)
    args = p.parse_args(argv)

    RESULTS.mkdir(exist_ok=True)
    rows: list[dict[str, Any]] = []
    started = time.time()
    for seed in range(args.seeds):
        for arm in args.arms:
            db = RESULTS / f"{args.label}-{arm}-s{seed}.db"
            db.unlink(missing_ok=True)
            part = run_arm(arm, seed, args, db)
            rows += part
            print(f"seed {seed} {arm}: accepted {sum(r['accepted'] for r in part)}, "
                  f"correct {sum(r['correct'] for r in part)} of {len(part)}", flush=True)
    meta = {"label": args.label, "workers": args.workers, "tasks": args.tasks, "seeds": args.seeds,
            "self_test": args.self_test, "attempts": args.attempts, "temperature": args.temperature,
            "base_url": args.base_url if "localhost" in args.base_url else args.base_url.split("/")[2],
            "python": platform.python_version(), "seconds": round(time.time() - started, 1),
            "scripted_only": all(w.startswith("scripted:") for w in args.workers)}
    summary = summarise(rows)
    (RESULTS / f"{args.label}.json").write_text(json.dumps({"meta": meta, "summary": summary, "rows": rows}, indent=1),
                                                encoding="utf-8")
    table = markdown(summary, meta)
    (RESULTS / f"{args.label}.md").write_text(table + "\n", encoding="utf-8")
    print("\n" + table)
    return 0


if __name__ == "__main__":
    sys.exit(main())
