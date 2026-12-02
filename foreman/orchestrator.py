"""The scheduler. Dispatches tasks to workers, sends every claim through the gate, enforces budgets.

One task moves through an explicit state machine:

    queued -> running -> verifying -> accepted
                 ^            |
                 |            v
              retrying <- (rejected)  -> escalated      (attempts or budget used up)
    any non-terminal state -> killed                    (kill switch)

Every transition is an event in the log; nothing else is kept. `resume()` rebuilds a stopped run from it.
"""
from __future__ import annotations

import json
import random
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Sequence

from .budget import BudgetExceeded, KillSwitch, RunLedger, TaskLedger
from .events import GENESIS, EventLog
from .gate import Gate
from .models import Claim, Reason, Task, TaskState, Usage
from .receipts import build_receipt
from .sandbox import Tree, tree_hash
from .workers.base import RateLimited, Worker, WorkerContext

TICK = 0.05  # seconds: how often blocked steps poll the kill switch


@dataclass(frozen=True)
class Config:
    concurrency: int = 3
    worker_timeout: float = 120.0       # one worker call
    rate_limit_retries: int = 4         # backoff rounds before a rate-limited attempt counts as failed
    backoff_base: float = 0.5           # seconds; doubled each round, with jitter, capped by backoff_cap
    backoff_cap: float = 20.0
    quarantine_after: int = 3           # false claims or crashes before a worker gets no more tasks (0 = never)
    retry_with: str = "same"            # same | rotate: who gets the retry
    run_max_tokens: int = 2_000_000
    run_max_seconds: float = 3600.0
    seed: int = 0


class _Attempt(Exception):
    """Internal: an attempt ended without a claim."""

    def __init__(self, reason: Reason, detail: str) -> None:
        super().__init__(detail)
        self.reason, self.detail = reason, detail


class Orchestrator:
    def __init__(self, log: EventLog, gate: Gate, workers: Sequence[Worker], config: Config | None = None,
                 receipt_key: str | None = None) -> None:
        if not workers:
            raise ValueError("at least one worker is required")
        self.log, self.gate, self.workers = log, gate, list(workers)
        self.config = config or Config()
        self.receipt_key = receipt_key
        self.kill = KillSwitch()
        self._lock = threading.Lock()
        self._strikes: dict[str, int] = {}
        self._quarantined: set[str] = set()
        self._receipt_head = GENESIS
        self._next_worker = 0
        self._ledger = RunLedger(self.config.run_max_tokens, self.config.run_max_seconds)
        self._budget_dead = False

    # -- public ----------------------------------------------------------------------------------------------
    def run(self, tasks: Sequence[Task], base: Tree, run_id: str | None = None) -> str:
        """Run all tasks to a terminal state. Blocks; returns the run id."""
        run_id = run_id or uuid.uuid4().hex[:12]
        ids = [t.id for t in tasks]
        if len(set(ids)) != len(ids):
            raise ValueError("task ids must be unique")
        self.log.append(
            run_id, "run.started",
            tasks=[t.public() for t in tasks], gate=self.gate.name, base_tree=tree_hash(base),
            workers=[{"name": w.name, "kind": getattr(w, "kind", "model"),
                      "behaviour": getattr(w, "behaviour", None)} for w in self.workers],
            config=self.config.__dict__,
            base_artifact=self.log.put_artifact(json.dumps(base, sort_keys=True)),
            tasks_artifact=self.log.put_artifact(json.dumps([t.to_json() for t in tasks], sort_keys=True)))
        for t in tasks:
            self.log.append(run_id, "task.queued", t.id, budget=t.budget.__dict__)
        self._execute(run_id, list(tasks), base, attempts_done={})
        return run_id

    def resume(self, run_id: str) -> str:
        """Continue a run that stopped (crash, restart). Finished tasks are not repeated."""
        events = self.log.read(run_id)
        started = next((e for e in events if e.type == "run.started"), None)
        if started is None:
            raise ValueError(f"unknown run {run_id!r}")
        if any(e.type in ("run.finished", "run.killed") for e in events):
            return run_id
        base: Tree = json.loads(self.log.get_artifact(started.data["base_artifact"]) or "{}")
        tasks = [Task.from_json(t) for t in json.loads(self.log.get_artifact(started.data["tasks_artifact"]) or "[]")]
        terminal = {e.task_id for e in events if e.type in ("task.accepted", "task.escalated", "task.killed")}
        attempts: dict[str, int] = {}
        for e in events:
            if e.type == "task.claimed" or e.type == "task.attempt_failed":
                attempts[e.task_id or ""] = e.data.get("attempt", 0)
            if e.type == "task.accepted":
                self._receipt_head = e.data["receipt"]["hash"]
            if e.type == "task.claimed":
                u = e.data.get("usage", {})
                self._ledger.charge(Usage(u.get("tokens_in", 0), u.get("tokens_out", 0)))
        todo = [t for t in tasks if t.id not in terminal]
        self.log.append(run_id, "run.resumed", remaining=[t.id for t in todo])
        self._execute(run_id, todo, base, attempts_done=attempts)
        return run_id

    def stop(self, reason: str = "operator") -> None:
        """The kill switch. Running workers are cancelled; nothing new starts."""
        self.kill.trip(reason)

    # -- scheduling ------------------------------------------------------------------------------------------
    def _execute(self, run_id: str, tasks: list[Task], base: Tree, attempts_done: dict[str, int]) -> None:
        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=max(1, self.config.concurrency), thread_name_prefix="foreman") as pool:
            futures = [pool.submit(self._drive, run_id, t, base, attempts_done.get(t.id, 0)) for t in tasks]
            for f in futures:
                f.result()
        if self.kill.tripped:
            self.log.append(run_id, "run.killed", reason=self.kill.reason)
        u = self._ledger.usage
        self.log.append(run_id, "run.finished", seconds=round(time.monotonic() - started, 3), tokens=u.tokens,
                        receipt_head=self._receipt_head, killed=self.kill.tripped)

    def _pick_worker(self, exclude: str | None = None) -> Worker | None:
        with self._lock:
            live = [w for w in self.workers if w.name not in self._quarantined]
            if exclude and len(live) > 1:
                live = [w for w in live if w.name != exclude]
            if not live:
                return None
            w = live[self._next_worker % len(live)]
            self._next_worker += 1
            return w

    def _drive(self, run_id: str, task: Task, base: Tree, attempts_done: int) -> None:
        """Take one task to a terminal state. Never raises: an unexpected error escalates the task."""
        ledger = TaskLedger(task.budget, attempts=attempts_done)
        try:
            self._drive_inner(run_id, task, base, ledger)
        except Exception as exc:  # defensive: a scheduler bug must not take the run down
            self.log.append(run_id, "task.escalated", task.id, reason="internal_error", detail=repr(exc)[:300])

    def _drive_inner(self, run_id: str, task: Task, base: Tree, ledger: TaskLedger) -> None:
        feedback: str | None = None
        last_reasons: list[str] = []
        worker: Worker | None = None
        rescued = False
        while True:
            if self.kill.tripped:
                self.log.append(run_id, "task.killed", task.id, reason=self.kill.reason)
                return
            try:
                self._ledger.check()
                ledger.check()
            except BudgetExceeded as exc:
                self._budget_trip(run_id, task, exc)
                return
            if not ledger.can_attempt() and not rescued and worker is not None and worker.name in self._quarantined:
                # the attempts were spent on a worker that has since been benched: one more, with someone else
                rescued = True
                ledger.attempts -= 1
                feedback = None
                self.log.append(run_id, "task.reassigned", task.id, from_worker=worker.name)
            if not ledger.can_attempt():
                self.log.append(run_id, "task.escalated", task.id, reason="attempts_exhausted",
                                attempts=ledger.attempts, last_reasons=last_reasons)
                return
            previous = worker.name if worker else None
            if worker is None or self.config.retry_with == "rotate" or worker.name in self._quarantined:
                worker = self._pick_worker(exclude=previous if self.config.retry_with == "rotate" else None)
            if worker is None:
                self.log.append(run_id, "task.escalated", task.id, reason="no_trusted_worker_left")
                return

            ledger.attempts += 1
            attempt = ledger.attempts
            self.log.append(run_id, "task.started", task.id, attempt=attempt, worker=worker.name,
                            state=TaskState.RUNNING.value, has_feedback=feedback is not None)
            try:
                claim = self._call_worker(run_id, task, base, worker, attempt, feedback, ledger)
            except _Attempt as failed:
                if failed.reason is Reason.BUDGET and self.kill.tripped:
                    continue  # loop top records the kill
                self.log.append(run_id, "task.attempt_failed", task.id, attempt=attempt, worker=worker.name,
                                reason=failed.reason.value, detail=failed.detail[:300])
                if failed.reason is Reason.WORKER_CRASH:
                    self._strike(run_id, worker, "crash")
                last_reasons = [failed.reason.value]
                feedback = None
                if ledger.can_attempt() and not self.kill.tripped:
                    self.log.append(run_id, "task.retrying", task.id, after=failed.reason.value)
                continue

            ledger.charge(claim.usage)
            self._ledger.charge(claim.usage)
            patch_hash = self.log.put_artifact(claim.patch_json())
            self.log.append(run_id, "task.claimed", task.id, attempt=attempt, worker=worker.name, done=claim.done,
                            says_tests_pass=claim.says_tests_pass, says_files_changed=list(claim.says_files_changed),
                            summary=claim.summary[:400], patch=patch_hash, files=sorted(claim.patch),
                            usage={"tokens_in": claim.usage.tokens_in, "tokens_out": claim.usage.tokens_out,
                                   "seconds": round(claim.usage.seconds, 3)})
            if self.kill.tripped:
                continue
            self.log.append(run_id, "task.verifying", task.id, attempt=attempt, state=TaskState.VERIFYING.value)
            report = self.gate.verify(task, base, claim)
            self.log.append(run_id, "gate.report", task.id, attempt=attempt, worker=worker.name, **report.to_json())

            if report.accepted:
                with self._lock:  # receipts are chained: build and append under one lock
                    receipt = build_receipt(run_id, task, attempt, worker.name, claim, report,
                                            self._receipt_head, self.gate.name, self.receipt_key)
                    self._receipt_head = receipt["hash"]
                    self.log.append(run_id, "task.accepted", task.id, attempt=attempt, worker=worker.name,
                                    receipt=receipt, state=TaskState.ACCEPTED.value)
                return

            last_reasons = [r.value for r in report.reasons]
            self.log.append(run_id, "task.rejected", task.id, attempt=attempt, worker=worker.name,
                            reasons=last_reasons, false_claims=list(report.false_claims))
            if claim.done:  # the worker said done and the gate disagreed: that is a false completion
                self._strike(run_id, worker, "false_claim")
            feedback = report.feedback()
            if ledger.can_attempt():
                self.log.append(run_id, "task.retrying", task.id, after=last_reasons)

    # -- one worker call, with timeout, rate-limit backoff and cancellation ---------------------------------
    def _call_worker(self, run_id: str, task: Task, base: Tree, worker: Worker, attempt: int,
                     feedback: str | None, ledger: TaskLedger) -> Claim:
        rng = random.Random(f"{self.config.seed}-{task.id}-{attempt}")
        for round_ in range(self.config.rate_limit_retries + 1):
            ctx = WorkerContext(task=task.public(), tree=dict(base), attempt=attempt, feedback=feedback,
                                seed=self.config.seed)
            box: dict[str, Any] = {}

            def call(ctx: WorkerContext = ctx, box: dict[str, Any] = box) -> None:
                try:
                    box["claim"] = worker.run(ctx)
                except BaseException as exc:  # noqa: BLE001 - reported, not swallowed
                    box["error"] = exc

            thread = threading.Thread(target=call, daemon=True, name=f"worker-{worker.name}-{task.id}")
            thread.start()
            deadline = time.monotonic() + min(self.config.worker_timeout, max(ledger.seconds_left(), TICK))
            while thread.is_alive():
                thread.join(TICK)
                if self.kill.tripped:
                    ctx.cancel.set()
                    raise _Attempt(Reason.BUDGET, "killed")
                if time.monotonic() > deadline:
                    ctx.cancel.set()  # cooperative: the thread is abandoned either way
                    over_budget = ledger.seconds_left() <= 0
                    raise _Attempt(Reason.BUDGET if over_budget else Reason.WORKER_TIMEOUT,
                                   f"no answer within {self.config.worker_timeout:g}s"
                                   if not over_budget else "task time budget used up")
            err = box.get("error")
            if err is None:
                claim = box["claim"]
                if not isinstance(claim, Claim):
                    raise _Attempt(Reason.WORKER_CRASH, f"worker returned {type(claim).__name__}, not a Claim")
                return claim
            if isinstance(err, RateLimited):
                if round_ >= self.config.rate_limit_retries:
                    break
                wait = min(self.config.backoff_cap, max(err.retry_after, self.config.backoff_base * 2 ** round_))
                wait *= 0.75 + 0.5 * rng.random()  # jitter, so parallel tasks do not retry in step
                self.log.append(run_id, "worker.rate_limited", task.id, worker=worker.name, round=round_ + 1,
                                wait=round(wait, 3))
                if self.kill.wait(min(wait, ledger.seconds_left())):
                    raise _Attempt(Reason.BUDGET, "killed")
                continue
            self.log.append(run_id, "worker.crashed", task.id, worker=worker.name, error=repr(err)[:300])
            raise _Attempt(Reason.WORKER_CRASH, repr(err))
        raise _Attempt(Reason.RATE_LIMITED, f"still rate limited after {self.config.rate_limit_retries} retries")

    # -- bookkeeping -----------------------------------------------------------------------------------------
    def _budget_trip(self, run_id: str, task: Task, exc: BudgetExceeded) -> None:
        self.log.append(run_id, "budget.tripped", task.id, what=exc.what, used=exc.used, limit=exc.limit)
        if exc.what.startswith("run"):
            with self._lock:
                first = not self._budget_dead
                self._budget_dead = True
            if first:
                self.kill.trip(f"run budget: {exc}")
            self.log.append(run_id, "task.killed", task.id, reason=f"run budget: {exc}")
        else:
            self.log.append(run_id, "task.escalated", task.id, reason="budget_exceeded", detail=str(exc))

    def _strike(self, run_id: str, worker: Worker, kind: str) -> None:
        """Count a false completion or a crash against a worker; bench it at the limit."""
        with self._lock:
            n = self._strikes.get(worker.name, 0) + 1
            self._strikes[worker.name] = n
            limit = self.config.quarantine_after
            newly = bool(limit) and n >= limit and worker.name not in self._quarantined
            if newly:
                self._quarantined.add(worker.name)
        if newly:
            self.log.append(run_id, "worker.quarantined", worker=worker.name, strikes=n, last=kind)
