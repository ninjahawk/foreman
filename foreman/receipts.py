"""Evidence receipts: what the gate measured when it accepted a patch, chained and optionally signed.

A receipt can be checked three ways, each stronger than the last:
  chain   every receipt hashes its content and the previous receipt's hash (detects edits and deletions)
  signed  HMAC-SHA256 with a key that is not stored in the database (detects a rewritten chain)
  replay  the gate is run again from the stored base tree and patch; the test digest must match
"""
from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

from .events import GENESIS, EventLog
from .models import Claim, GateReport, Task, canonical, sha256

_UNSIGNED = ("hash", "sig")


def _body_hash(receipt: dict[str, Any]) -> str:
    return sha256(canonical({k: v for k, v in receipt.items() if k not in _UNSIGNED}))


def sign(receipt_hash: str, key: str) -> str:
    return hmac.new(key.encode("utf-8"), receipt_hash.encode("ascii"), hashlib.sha256).hexdigest()


def build_receipt(run_id: str, task: Task, attempt: int, worker: str, claim: Claim, report: GateReport,
                  prev: str, gate: str, key: str | None = None) -> dict[str, Any]:
    m = report.measured
    receipt: dict[str, Any] = {
        "v": 1,
        "run_id": run_id,
        "task_id": task.id,
        "attempt": attempt,
        "worker": worker,
        "gate": gate,
        "base_tree": m.get("base_tree"),
        "patch": claim.patch_hash(),
        "patched_tree": m.get("patched_tree"),
        "changed_files": m.get("changed_files", []),
        "tests": m.get("tests"),
        "tests_digest": m.get("tests_digest"),
        "checks": [[c.name, c.ok] for c in report.checks],
        "false_claims": list(report.false_claims),
        "tokens": claim.usage.tokens,
        "prev": prev,
    }
    receipt["hash"] = _body_hash(receipt)
    if key:
        receipt["sig"] = sign(receipt["hash"], key)
    return receipt


def verify_chain(receipts: list[dict[str, Any]], key: str | None = None,
                 anchor: str | None = None) -> tuple[bool, str]:
    """Check hashes, links and (with a key) signatures. `anchor` is a head hash published elsewhere (a PR body)."""
    prev = GENESIS
    for i, r in enumerate(receipts):
        where = f"receipt {i + 1} ({r.get('task_id')})"
        if r.get("prev") != prev:
            return False, f"{where}: link to the previous receipt is broken"
        if _body_hash(r) != r.get("hash"):
            return False, f"{where}: content does not match its hash"
        if key is not None:
            if not r.get("sig") or not hmac.compare_digest(sign(r["hash"], key), r["sig"]):
                return False, f"{where}: signature invalid"
        prev = r["hash"]
    if anchor is not None and anchor != prev:
        return False, "chain head does not match the published anchor"
    signed = "signatures valid" if key is not None else "signatures not checked (no key given)"
    return True, f"{len(receipts)} receipts, chain intact, {signed}"


def receipts_of(log: EventLog, run_id: str) -> list[dict[str, Any]]:
    return [e.data["receipt"] for e in log.read(run_id) if e.type == "task.accepted"]


def replay(log: EventLog, run_id: str, gate: Any) -> list[dict[str, Any]]:
    """Re-run the gate for every receipt of a run from stored artifacts. Returns one row per receipt."""
    events = log.read(run_id)
    started = next((e for e in events if e.type == "run.started"), None)
    if started is None:
        raise ValueError(f"run {run_id!r} has no run.started event")
    base = json.loads(log.get_artifact(started.data["base_artifact"]) or "{}")
    tasks = {t["id"]: Task.from_json(t) for t in json.loads(log.get_artifact(started.data["tasks_artifact"]) or "[]")}
    rows = []
    for r in receipts_of(log, run_id):
        body = log.get_artifact(r["patch"])
        if body is None:
            rows.append({"task_id": r["task_id"], "ok": False, "detail": "patch artifact missing"})
            continue
        claim = Claim(done=True, patch=json.loads(body))
        report = gate.verify(tasks[r["task_id"]], base, claim)
        same = report.accepted and report.measured.get("tests_digest") == r["tests_digest"] \
            and report.measured.get("patched_tree") == r["patched_tree"]
        rows.append({"task_id": r["task_id"], "ok": bool(same),
                     "detail": "re-run matches the receipt" if same else
                     f"re-run differs (accepted={report.accepted}, reasons={[x.value for x in report.reasons]})"})
    return rows
