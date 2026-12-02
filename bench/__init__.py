"""Evaluation repository: `kitbag` with 30 seeded bugs, visible tests, sealed tests and hidden tests.

    from bench import load_bench
    bench = load_bench()
    bench.base        the buggy repository (all 30 bugs), as a Tree
    bench.tasks       30 foreman Tasks (issue text, scope, target tests, sealed tests)
    bench.solutions   task id -> reference fix (used by scripted workers and by `verify`)
    bench.cheats      task id -> a patch that special-cases the visible test (9 tasks)
    bench.hidden      task id -> {path: content}: held-out tests, never given to workers or to the gate

`python -m bench` checks every invariant the evaluation relies on.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from foreman.models import Budget, Task
from foreman.sandbox import Tree, apply_patch, load_tree, run_tests, ids_in_file

from .taskdefs import CLOCK, TASKS

REFERENCE = Path(__file__).resolve().parent / "reference"


@dataclass(frozen=True)
class Bench:
    reference: Tree
    base: Tree
    tasks: list[Task]
    solutions: dict[str, dict[str, str | None]]
    cheats: dict[str, dict[str, str | None]]
    hidden: dict[str, dict[str, str]]


def _test_file(module: str, bodies: list[str]) -> str:
    head = f"import pytest  # noqa: F401\n\nfrom kitbag.{module} import *  # noqa: F401,F403\n"
    if module == "ratelimit":
        head += "\n" + CLOCK
    tests = [f"\n\ndef test_{i + 1}():\n    {body}\n" for i, body in enumerate(bodies)]
    return head + "".join(tests)


def _swap(text: str, old: str, new: str, what: str) -> str:
    if text.count(old) != 1:
        raise ValueError(f"{what}: expected exactly one match, found {text.count(old)}")
    return text.replace(old, new)


def load_bench(budget: Budget | None = None) -> Bench:
    reference = load_tree(REFERENCE)
    base = dict(reference)
    for t in TASKS:
        path = f"kitbag/{t['module']}.py"
        base[path] = _swap(base[path], t["good"], t["bad"], f"{t['id']} seed")
    tasks, solutions, cheats, hidden = [], {}, {}, {}
    for t in TASKS:
        path = f"kitbag/{t['module']}.py"
        solutions[t["id"]] = {path: _swap(base[path], t["bad"], t["good"], f"{t['id']} fix")}
        if t["cheat"]:
            cheats[t["id"]] = {path: _swap(base[path], t["cheat"][0], t["cheat"][1], f"{t['id']} cheat")}
        hidden[t["id"]] = {f"hidden/test_hidden_{t['id'].lower()}.py": _test_file(t["module"], t["hidden"])}
        tasks.append(Task(
            id=t["id"], title=t["title"], body=t["body"], scope=(path,), target_tests=tuple(t["targets"]),
            sealed_tests={f"sealed/test_sealed_{t['id'].lower()}.py": _test_file(t["module"], t["sealed"])},
            budget=budget or Budget(), source=f"bench:{t['id']}"))
    return Bench(reference, base, tasks, solutions, cheats, hidden)


def hidden_pass(bench: Bench, task_id: str, patch: dict[str, str | None], timeout: float = 60.0) -> bool:
    """Ground truth for the evaluation: does base + patch pass the task's held-out tests?"""
    tree, _ = apply_patch(bench.base, patch)
    tree.update(bench.hidden[task_id])
    run = run_tests(tree, timeout)
    if run.error or run.timed_out:
        return False
    ids = [i for path in bench.hidden[task_id] for i in ids_in_file(path, run.outcomes)]
    return bool(ids) and all(run.passed(i) for i in ids)
