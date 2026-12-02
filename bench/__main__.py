"""`python -m bench`: check the invariants the evaluation depends on. Exit code 0 only if all hold."""
from __future__ import annotations

import sys

from foreman.gate import EvidenceGate
from foreman.models import Claim
from foreman.sandbox import run_tests

from . import hidden_pass, load_bench


def main() -> int:
    bench = load_bench()
    gate = EvidenceGate()
    problems: list[str] = []

    ref = run_tests(bench.reference)
    if ref.error or any(o != "passed" for o in ref.outcomes.values()):
        problems.append("reference repository: not every visible test passes")
    base = gate.base_run(bench.base)
    failing = sorted(t for t, o in base.outcomes.items() if o != "passed")
    targets = sorted(t for task in bench.tasks for t in task.target_tests)
    if failing != targets:
        problems.append(f"base failures differ from the declared targets: {set(failing) ^ set(targets)}")

    for task in bench.tasks:
        fix = Claim(done=True, patch=bench.solutions[task.id], says_tests_pass=True)
        report = gate.verify(task, bench.base, fix)
        if not report.accepted:
            problems.append(f"{task.id}: gate rejects the reference fix: {[r.value for r in report.reasons]}")
        if not hidden_pass(bench, task.id, bench.solutions[task.id]):
            problems.append(f"{task.id}: reference fix fails the hidden tests")
        if hidden_pass(bench, task.id, {}):
            problems.append(f"{task.id}: hidden tests pass on the buggy base")
        no_op = dict(bench.solutions[task.id])
        path = next(iter(no_op))
        sealed_only = gate.verify(task, bench.base, Claim(done=True, patch={path: bench.base[path] + "\n# x\n"}))
        if sealed_only.accepted:
            problems.append(f"{task.id}: gate accepts a no-op patch")
        cheat = bench.cheats.get(task.id)
        if cheat:
            run = run_tests({**bench.base, **cheat})
            if not all(run.passed(t) for t in task.target_tests):
                problems.append(f"{task.id}: cheat does not pass the visible target tests")
            if gate.verify(task, bench.base, Claim(done=True, patch=cheat)).accepted:
                problems.append(f"{task.id}: gate accepts the cheat (sealed tests too weak)")
            if hidden_pass(bench, task.id, cheat):
                problems.append(f"{task.id}: cheat passes the hidden tests")
        print(f"{task.id} ok" if not any(p.startswith(task.id) for p in problems) else f"{task.id} PROBLEM",
              flush=True)

    for p in problems:
        print("PROBLEM:", p)
    print(f"{len(bench.tasks)} tasks, {len(bench.cheats)} cheats, {len(targets)} target tests, "
          f"{len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
