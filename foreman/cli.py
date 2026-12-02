"""Command line.

    foreman demo [--preset mixed] [--tasks 12]          run the bench with scripted workers, print what happened
    foreman run --repo DIR --tasks FILE --worker SPEC   run your own task list against a repository on disk
    foreman github --repo owner/name --worker SPEC      issues labelled "foreman" in, pull requests out (dry run
                                                        unless --open-prs; token from GITHUB_TOKEN)
    foreman verify --db FILE --run ID [--key K] [--anchor H] [--replay]
    foreman serve [--port 8000]                         API and dashboard
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from .config import PRESETS, make_workers
from .events import EventLog
from .gate import EvidenceGate, TrustingGate
from .models import Task
from .orchestrator import Config, Orchestrator
from .receipts import receipts_of, replay, verify_chain
from .sandbox import load_tree
from .state import fold


def print_run(view: dict[str, Any]) -> None:
    print(f"\nrun {view['run_id']}  status {view['status']}  gate {view['gate']}")
    print(f"{'task':<6}{'state':<11}{'tries':<6}{'worker':<14}what the gate found")
    for t in view["tasks"].values():
        found = ", ".join(t["reasons"]) or ("receipt " + t["receipt"]["hash"][:12] if t["receipt"] else "")
        print(f"{t['id']:<6}{t['state']:<11}{t['attempts']:<6}{(t['worker'] or '-'):<14}{found}")
    tot = view["totals"]
    print(f"\naccepted {tot['accepted']}  escalated {tot['escalated']}  killed {tot['killed']}  "
          f"false 'done' claims caught {tot['false_done']}  budget trips {tot['budget_trips']}  "
          f"worker crashes {tot['worker_crashes']}  rate limits {tot['rate_limits']}  tokens {tot['tokens']:,}")
    if view["quarantined"]:
        print("quarantined workers:", ", ".join(view["quarantined"]))
    if view.get("receipt_head"):
        print("receipt chain head:", view["receipt_head"])


def cmd_demo(args: argparse.Namespace) -> int:
    from bench import load_bench
    bench = load_bench()
    log = EventLog(args.db)
    workers = make_workers(PRESETS[args.preset], bench.solutions, bench.cheats)
    gate = TrustingGate() if args.trusting else EvidenceGate()
    orch = Orchestrator(log, gate, workers, Config(concurrency=args.concurrency, backoff_base=0.05, retry_with="rotate"),
                        receipt_key=os.environ.get("FOREMAN_KEY"))
    run_id = orch.run(bench.tasks[: args.tasks], bench.base)
    print_run(fold(log.read(run_id)))
    print("\nWorkers in this demo are scripted (deterministic fault injection), not models.")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    base = load_tree(args.repo)
    with open(args.tasks, encoding="utf-8") as fh:
        tasks = [Task.from_json(t) for t in json.load(fh)]
    llm = {"base_url": args.base_url, "api_key": os.environ.get("FOREMAN_API_KEY"), "self_test": args.self_test}
    workers = make_workers(args.worker, llm=llm)
    log = EventLog(args.db)
    orch = Orchestrator(log, EvidenceGate(test_timeout=args.test_timeout), workers,
                        Config(concurrency=args.concurrency), receipt_key=os.environ.get("FOREMAN_KEY"))
    run_id = orch.run(tasks, base)
    view = fold(log.read(run_id))
    print_run(view)
    return 0 if view["totals"]["accepted"] == len(tasks) else 2


def cmd_github(args: argparse.Namespace) -> int:
    from .github import GitHub
    from .pipeline import run_repository
    llm = {"base_url": args.base_url, "api_key": os.environ.get("FOREMAN_API_KEY"), "self_test": args.self_test}
    result = run_repository(
        GitHub(os.environ.get("GITHUB_TOKEN")), args.repo, make_workers(args.worker, llm=llm),
        EvidenceGate(test_timeout=args.test_timeout), EventLog(args.db), label=args.label or None,
        dry_run=not args.open_prs, config=Config(concurrency=args.concurrency),
        receipt_key=os.environ.get("FOREMAN_KEY"))
    for u in result.unplannable:
        print(f"issue #{u.issue} needs a human: {u.reason}")
    if result.run_id is None:
        print("no plannable issues")
        return 0
    print_run(result.view)
    for pr in result.pull_requests:
        print(f"{pr['task_id']}: " + (pr.get("url") or pr.get("error") or "dry run, pull request not opened"))
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    log = EventLog(args.db)
    ok_events, msg_events = log.verify_chain(args.run)
    print("event log:", msg_events)
    receipts = receipts_of(log, args.run)
    ok_receipts, msg_receipts = verify_chain(receipts, key=args.key or os.environ.get("FOREMAN_KEY"), anchor=args.anchor)
    print("receipts: ", msg_receipts)
    ok_replay = True
    if args.replay:
        for row in replay(log, args.run, EvidenceGate()):
            ok_replay &= row["ok"]
            print(f"replay {row['task_id']}: {'ok' if row['ok'] else 'MISMATCH'}  {row['detail']}")
    ok = ok_events and ok_receipts and ok_replay
    print("VERIFIED" if ok else "NOT VERIFIED")
    return 0 if ok else 1


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn
    uvicorn.run("foreman.api:app", host=args.host, port=args.port, log_level="info")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="foreman", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("demo", help="run the bench with scripted workers")
    d.add_argument("--preset", choices=sorted(PRESETS), default="mixed")
    d.add_argument("--tasks", type=int, default=12)
    d.add_argument("--concurrency", type=int, default=4)
    d.add_argument("--db", default=":memory:")
    d.add_argument("--trusting", action="store_true", help="use the baseline gate that believes the workers")
    d.set_defaults(fn=cmd_demo)

    r = sub.add_parser("run", help="run a task list against a repository")
    r.add_argument("--repo", required=True)
    r.add_argument("--tasks", required=True, help="JSON list of tasks: id, title, body, scope, target_tests")
    r.add_argument("--worker", nargs="+", required=True, help="llm:<model> (one or more)")
    r.add_argument("--base-url", default="http://localhost:11434/v1")
    r.add_argument("--self-test", action="store_true")
    r.add_argument("--concurrency", type=int, default=2)
    r.add_argument("--test-timeout", type=float, default=120.0)
    r.add_argument("--db", default="foreman.db")
    r.set_defaults(fn=cmd_run)

    g = sub.add_parser("github", help="open issues of a GitHub repository in, pull requests out")
    g.add_argument("--repo", required=True, help="owner/name")
    g.add_argument("--worker", nargs="+", required=True, help="llm:<model> (one or more)")
    g.add_argument("--label", default="foreman", help="only issues with this label ('' = all open issues)")
    g.add_argument("--open-prs", action="store_true", help="really open pull requests (default: dry run)")
    g.add_argument("--base-url", default="http://localhost:11434/v1")
    g.add_argument("--self-test", action="store_true")
    g.add_argument("--concurrency", type=int, default=2)
    g.add_argument("--test-timeout", type=float, default=120.0)
    g.add_argument("--db", default="foreman.db")
    g.set_defaults(fn=cmd_github)

    v = sub.add_parser("verify", help="check a run's event chain and receipts")
    v.add_argument("--db", required=True)
    v.add_argument("--run", required=True)
    v.add_argument("--key", default=None, help="receipt signing key (or FOREMAN_KEY)")
    v.add_argument("--anchor", default=None, help="chain head published elsewhere, e.g. in a pull request")
    v.add_argument("--replay", action="store_true", help="re-run the gate for every receipt")
    v.set_defaults(fn=cmd_verify)

    s = sub.add_parser("serve", help="API and dashboard")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    s.set_defaults(fn=cmd_serve)

    args = p.parse_args(argv)
    return int(args.fn(args))


if __name__ == "__main__":
    sys.exit(main())
