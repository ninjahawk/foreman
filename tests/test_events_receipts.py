import copy
import sqlite3
import threading

from foreman.events import EventLog
from foreman.orchestrator import Config, Orchestrator
from foreman.receipts import receipts_of, replay, verify_chain
from foreman.state import fold


def test_event_chain_detects_an_edited_row(tmp_path):
    path = tmp_path / "log.db"
    log = EventLog(path)
    for i in range(5):
        log.append("r", "tick", n=i)
    assert log.verify_chain("r") == (True, "5 events, chain intact")
    log.close()
    db = sqlite3.connect(path)
    db.execute("UPDATE events SET data='{\"n\": 99}' WHERE seq=3")
    db.commit()
    db.close()
    ok, msg = EventLog(path).verify_chain("r")
    assert not ok and "event 3" in msg


def test_event_chain_detects_a_deleted_row(tmp_path):
    path = tmp_path / "log.db"
    log = EventLog(path)
    for i in range(4):
        log.append("r", "tick", n=i)
    log.close()
    db = sqlite3.connect(path)
    db.execute("DELETE FROM events WHERE seq=2")
    db.commit()
    db.close()
    assert not EventLog(path).verify_chain("r")[0]


def test_runs_have_independent_chains_and_concurrent_appends_are_safe():
    log = EventLog()
    threads = [threading.Thread(target=lambda r=r: [log.append(r, "tick", n=i) for i in range(50)]) for r in "abcd"]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert log.runs() and all(log.verify_chain(r) == (True, "50 events, chain intact") for r in "abcd")


def test_subscribers_see_events_and_a_broken_one_is_ignored():
    log = EventLog()
    got = []
    log.subscribe(lambda e: 1 / 0)
    stop = log.subscribe(got.append)
    log.append("r", "a")
    stop()
    log.append("r", "b")
    assert [e.type for e in got] == ["a"]


def _accepted_run(gate, bench, worker, key=None):
    log = EventLog()
    tasks = [t for t in bench.tasks if t.id in ("K01", "K08", "K13")]
    run_id = Orchestrator(log, gate, [worker("honest")], Config(concurrency=1), receipt_key=key).run(tasks, bench.base)
    return log, run_id


def test_receipt_chain_and_anchor(gate, bench, worker):
    log, run_id = _accepted_run(gate, bench, worker)
    receipts = receipts_of(log, run_id)
    head = fold(log.read(run_id))["receipt_head"]
    assert len(receipts) == 3 and verify_chain(receipts, anchor=head)[0]
    assert not verify_chain(receipts, anchor="f" * 64)[0]
    assert not verify_chain(receipts[1:])[0], "dropping a receipt breaks the chain"

    forged = copy.deepcopy(receipts)
    forged[1]["tests"]["failed"] = 0
    ok, msg = verify_chain(forged)
    assert not ok and "receipt 2" in msg


def test_receipt_says_what_was_measured(gate, bench, worker):
    log, run_id = _accepted_run(gate, bench, worker)
    r = receipts_of(log, run_id)[0]
    assert r["task_id"] == "K01" and r["changed_files"] == ["kitbag/intervals.py"] and r["gate"] == "evidence"
    assert ["sealed", True] in r["checks"] and r["tests_digest"] and r["base_tree"] != r["patched_tree"]
    assert log.get_artifact(r["patch"]), "the patch itself is stored under its hash"


def test_signed_receipts_resist_a_rewritten_chain(gate, bench, worker):
    log, run_id = _accepted_run(gate, bench, worker, key="k-outside-the-db")
    receipts = receipts_of(log, run_id)
    assert verify_chain(receipts, key="k-outside-the-db")[0]
    assert not verify_chain(receipts, key="wrong")[0]
    # an attacker with database access rebuilds a consistent chain, but cannot sign it
    from foreman.receipts import _body_hash
    forged = copy.deepcopy(receipts)
    prev = "0" * 64
    for r in forged:
        r["worker"], r["prev"] = "mallory", prev
        r["hash"] = prev = _body_hash(r)
    assert verify_chain(forged)[0], "the unsigned check alone would pass"
    assert not verify_chain(forged, key="k-outside-the-db")[0]


def test_replay_reproduces_every_receipt(gate, bench, worker):
    log, run_id = _accepted_run(gate, bench, worker)
    rows = replay(log, run_id, gate)
    assert len(rows) == 3 and all(r["ok"] for r in rows)


def test_replay_exposes_a_receipt_the_baseline_gate_issued(bench, worker):
    from foreman.gate import EvidenceGate, TrustingGate
    log = EventLog()
    tasks = [t for t in bench.tasks if t.id == "K04"]
    run_id = Orchestrator(log, TrustingGate(), [worker("liar")]).run(tasks, bench.base)
    assert len(receipts_of(log, run_id)) == 1
    rows = replay(log, run_id, EvidenceGate())
    assert rows[0]["ok"] is False and "target_test_failed" in rows[0]["detail"]
