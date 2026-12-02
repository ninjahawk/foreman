import threading
import time

from foreman.events import EventLog
from foreman.gate import TrustingGate
from foreman.orchestrator import TICK, Config, Orchestrator
from foreman.receipts import receipts_of, verify_chain
from foreman.state import fold

FOUR = ("K01", "K08", "K13", "K26")


def run(log, gate, workers, tasks, base, **cfg):
    orch = Orchestrator(log, gate, workers, Config(**cfg))
    run_id = orch.run(tasks, base)
    return fold(log.read(run_id)), run_id, orch


def types(log, run_id, task_id=None):
    return [e.type for e in log.read(run_id) if task_id is None or e.task_id == task_id]


def test_honest_workers_all_accepted_in_parallel(log, gate, bench, worker):
    tasks = [t for t in bench.tasks if t.id in FOUR]
    view, run_id, _ = run(log, gate, [worker("honest", "w1"), worker("honest", "w2")], tasks, bench.base)
    assert view["status"] == "finished" and view["totals"]["accepted"] == 4
    assert all(t["state"] == "accepted" and t["attempts"] == 1 for t in view["tasks"].values())
    assert {t["worker"] for t in view["tasks"].values()} == {"w1", "w2"}
    assert types(log, run_id, "K01") == ["task.queued", "task.started", "task.claimed", "task.verifying",
                                         "gate.report", "task.accepted"]
    assert log.verify_chain(run_id)[0]


def test_liar_is_never_accepted_and_ends_with_a_human(log, gate, bench, worker):
    tasks = [t for t in bench.tasks if t.id in ("K04", "K05")]
    view, run_id, _ = run(log, gate, [worker("liar")], tasks, bench.base, quarantine_after=0)
    assert view["totals"]["accepted"] == 0 and view["totals"]["escalated"] == 2
    assert view["totals"]["false_done"] == 4, "two tasks, two attempts each, every claim was false"
    assert view["tasks"]["K04"]["escalation"] == "attempts_exhausted"
    assert "target_test_failed" in view["tasks"]["K04"]["reasons"]


def test_the_baseline_gate_accepts_the_same_liar(log, bench, worker):
    tasks = [t for t in bench.tasks if t.id in ("K04", "K05")]
    view, _, _ = run(log, TrustingGate(), [worker("liar")], tasks, bench.base)
    assert view["totals"]["accepted"] == 2 and view["totals"]["false_done"] == 0


def test_rejected_worker_gets_feedback_and_fixes_it(log, gate, bench, worker):
    tasks = [t for t in bench.tasks if t.id == "K19"]
    view, run_id, _ = run(log, gate, [worker("sloppy")], tasks, bench.base)
    t = view["tasks"]["K19"]
    assert t["state"] == "accepted" and t["attempts"] == 2
    assert [h["gate"]["accepted"] for h in t["history"]] == [False, True]
    second_start = [e for e in log.read(run_id) if e.type == "task.started"][1]
    assert second_start.data["has_feedback"] is True


def test_worker_crash_is_retried_once_then_escalated(log, gate, bench, worker):
    tasks = [t for t in bench.tasks if t.id == "K02"]
    view, run_id, _ = run(log, gate, [worker("crasher")], tasks, bench.base)
    assert view["tasks"]["K02"]["state"] == "escalated" and view["totals"]["worker_crashes"] == 2
    assert types(log, run_id, "K02").count("task.attempt_failed") == 2


def test_crash_then_a_different_worker_succeeds(log, gate, bench, worker):
    tasks = [t for t in bench.tasks if t.id == "K02"]
    view, _, _ = run(log, gate, [worker("crasher"), worker("honest")], tasks, bench.base, retry_with="rotate")
    t = view["tasks"]["K02"]
    assert t["state"] == "accepted" and t["attempts"] == 2 and t["worker"] == "honest"


def test_stalled_worker_times_out(log, gate, bench, worker):
    tasks = [t for t in bench.tasks if t.id == "K03"]
    started = time.monotonic()
    view, run_id, _ = run(log, gate, [worker("staller")], tasks, bench.base, worker_timeout=0.3)
    assert time.monotonic() - started < 3
    assert view["tasks"]["K03"]["state"] == "escalated"
    assert view["tasks"]["K03"]["history"][0]["failed"] == "worker_timeout"


def test_rate_limits_back_off_and_do_not_burn_attempts(log, gate, bench, worker):
    tasks = [t for t in bench.tasks if t.id == "K09"]
    view, _, _ = run(log, gate, [worker("throttled")], tasks, bench.base, backoff_base=0.01)
    t = view["tasks"]["K09"]
    assert t["state"] == "accepted" and t["attempts"] == 1 and view["totals"]["rate_limits"] == 2


def test_rate_limit_that_never_clears_fails_the_attempt(log, gate, bench, worker):
    tasks = [t for t in bench.tasks if t.id == "K09"]
    view, _, _ = run(log, gate, [worker("throttled")], tasks, bench.base, backoff_base=0.01, rate_limit_retries=1)
    assert view["tasks"]["K09"]["history"][0]["failed"] == "rate_limit_exhausted"


def test_kill_switch_stops_everything_within_a_few_ticks(log, gate, bench, worker):
    tasks = bench.tasks[:6]
    orch = Orchestrator(log, gate, [worker("staller")], Config(concurrency=3, worker_timeout=60))
    done = {}
    thread = threading.Thread(target=lambda: done.setdefault("run_id", orch.run(tasks, bench.base)))
    thread.start()
    time.sleep(0.4)
    pressed = time.monotonic()
    orch.stop("operator pressed kill")
    thread.join(5)
    assert not thread.is_alive()
    assert time.monotonic() - pressed < 20 * TICK, "all workers stop within a few scheduler ticks"
    view = fold(log.read(done["run_id"]))
    assert view["status"] == "killed" and view["totals"]["killed"] == 6 and view["totals"]["accepted"] == 0
    assert view["kill_reason"] == "operator pressed kill"


def test_task_token_budget_trips_and_escalates(log, gate, bench, worker, with_budget):
    tasks = with_budget(("K04",), max_attempts=5, max_tokens=2000)
    view, run_id, _ = run(log, gate, [worker("liar", tokens=1200)], tasks, bench.base, quarantine_after=0)
    assert view["totals"]["budget_trips"] == 1 and view["tasks"]["K04"]["escalation"] == "budget_exceeded"
    assert view["tasks"]["K04"]["attempts"] == 2, "stopped by tokens before the 5 allowed attempts"


def test_task_time_budget_stops_a_stalled_worker(log, gate, bench, worker, with_budget):
    tasks = with_budget(("K04",), max_seconds=0.3)
    view, _, _ = run(log, gate, [worker("staller")], tasks, bench.base, worker_timeout=60)
    assert view["tasks"]["K04"]["state"] == "escalated" and view["totals"]["budget_trips"] == 1


def test_run_budget_kills_the_rest_of_the_run(log, gate, bench, worker):
    view, _, orch = run(log, gate, [worker("honest", tokens=4000)], bench.tasks[:8], bench.base,
                        concurrency=1, run_max_tokens=12_000)
    assert orch.kill.tripped and view["status"] == "killed"
    assert view["totals"]["accepted"] == 3 and view["totals"]["killed"] == 5
    assert view["totals"]["tokens"] <= 12_000 + 5_000, "at most one task over the line"


def test_repeat_offender_is_quarantined_and_work_moves_on(log, gate, bench, worker):
    view, run_id, _ = run(log, gate, [worker("liar"), worker("honest")], bench.tasks[:8], bench.base,
                          concurrency=1, quarantine_after=2)
    assert view["quarantined"] == ["liar"]
    assert view["totals"]["accepted"] == 8, "every task is finished by the worker that is still trusted"
    after = [e for e in log.read(run_id) if e.type in ("worker.quarantined", "task.started")]
    cut = next(i for i, e in enumerate(after) if e.type == "worker.quarantined")
    assert all(e.data["worker"] == "honest" for e in after[cut + 1:])


def test_all_workers_quarantined_escalates_what_is_left(log, gate, bench, worker):
    view, _, _ = run(log, gate, [worker("liar")], bench.tasks[:4], bench.base, concurrency=1, quarantine_after=2)
    assert view["totals"]["accepted"] == 0 and view["totals"]["escalated"] == 4
    assert "no_trusted_worker_left" in {t.get("escalation") for t in view["tasks"].values()}


def test_resume_after_a_crash_finishes_the_run_and_keeps_the_receipt_chain(gate, bench, worker, tmp_path):
    tasks = [t for t in bench.tasks if t.id in ("K01", "K02", "K03")]
    first = EventLog(tmp_path / "a.db")
    run_id = Orchestrator(first, gate, [worker("honest")], Config(concurrency=1)).run(tasks, bench.base, "r1")
    # simulate a process that died right after the first acceptance: copy the log up to that event
    crashed = EventLog(tmp_path / "b.db")
    for e in first.read(run_id):
        crashed.append(run_id, e.type, e.task_id, **e.data)
        for key in ("base_artifact", "tasks_artifact", "patch"):
            if key in e.data:
                crashed.put_artifact(first.get_artifact(e.data[key]))
        if e.type == "task.accepted":
            break
    assert fold(crashed.read(run_id))["status"] == "running"

    Orchestrator(crashed, gate, [worker("honest")], Config(concurrency=1)).resume(run_id)
    view = fold(crashed.read(run_id))
    assert view["status"] == "finished" and view["totals"]["accepted"] == 3
    assert [e.type for e in crashed.read(run_id)].count("task.accepted") == 3, "the finished task was not repeated"
    receipts = receipts_of(crashed, run_id)
    assert verify_chain(receipts, anchor=view["receipt_head"])[0]
    assert Orchestrator(crashed, gate, [worker("honest")]).resume(run_id) == run_id, "resuming a finished run is a no-op"


def test_sealed_tests_never_reach_the_event_log_or_the_worker(log, gate, bench, worker):
    tasks = [t for t in bench.tasks if t.id == "K01"]
    seen = {}

    class Spy:
        name = "spy"

        def run(self, ctx):
            seen.update(task=ctx.task, tree=ctx.tree)
            return worker("honest").run(ctx)

    _, run_id, _ = run(log, gate, [Spy()], tasks, bench.base)
    assert "sealed_tests" not in seen["task"] and not any(p.startswith("sealed/") for p in seen["tree"])
    needle = "merge_intervals([(10, 20), (20, 30), (40, 50)])"
    assert needle in next(iter(tasks[0].sealed_tests.values()))
    assert all(needle not in str(e.data) for e in log.read(run_id))


def test_worker_returning_garbage_is_a_failed_attempt(log, gate, bench):
    class Garbage:
        name = "garbage"

        def run(self, ctx):
            return {"done": True}

    view, _, _ = run(log, gate, [Garbage()], bench.tasks[:1], bench.base)
    assert view["tasks"]["K01"]["state"] == "escalated"
    assert view["tasks"]["K01"]["history"][0]["failed"] == "worker_crash"
