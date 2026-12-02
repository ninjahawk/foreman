"""Turn an issue into a task the gate can hold a worker to.

No model is involved: scope and acceptance tests decide what a worker may touch and what "done" means, so they
are read from what the maintainer wrote, not guessed. An issue states them in two lines of its body:

    Scope: src/parser.py, src/lexer/*
    Tests: tests/test_parser.py::test_empty_input

If there is no Scope line, the planner falls back to source files the issue mentions in backticks. If that
finds nothing either, the issue is returned as unplannable and goes to a human: a task without a scope would
let a worker edit anything.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .gate import is_protected
from .models import Budget, Task
from .sandbox import PatchError, Tree, safe_path

_LINE = r"^\s*(?:[-*]\s*)?\**{key}\**\s*:\**\s*(.+)$"


@dataclass(frozen=True)
class Unplannable:
    issue: int
    title: str
    reason: str


def _field(body: str, key: str) -> list[str]:
    m = re.search(_LINE.format(key=key), body, flags=re.I | re.M)
    if not m:
        return []
    return [x.strip().strip("`") for x in re.split(r"[,\s]+", m.group(1)) if x.strip().strip("`")]


def test_id(ref: str) -> str:
    """`tests/test_x.py::test_name` or `tests.test_x::test_name` -> the id the sandbox reports."""
    path, sep, name = ref.partition("::")
    if path.endswith(".py"):
        path = path[:-3].replace("\\", "/").replace("/", ".")
    return f"{path}{sep}{name}"


test_id.__test__ = False  # type: ignore[attr-defined]


def plan_issue(issue: dict[str, Any], tree: Tree, budget: Budget | None = None) -> Task | Unplannable:
    number, title, body = int(issue["number"]), str(issue.get("title", "")), str(issue.get("body") or "")
    scope = _field(body, "scope")
    if not scope:  # fall back to existing source files named in backticks
        mentioned = re.findall(r"`([\w./\\-]+\.\w+)`", body)
        scope = sorted({p.replace("\\", "/") for p in mentioned if p.replace("\\", "/") in tree and not is_protected(p)})
    clean: list[str] = []
    for pattern in scope:
        try:
            norm = safe_path(pattern.rstrip("*").rstrip("/") or ".") if "*" in pattern else safe_path(pattern)
        except PatchError as exc:
            return Unplannable(number, title, f"bad scope entry {pattern!r}: {exc}")
        clean.append(norm + "/*" if "*" in pattern else norm)
    if not clean:
        return Unplannable(number, title, "no scope: add a 'Scope: <paths>' line or name the source file in backticks")
    if all(is_protected(p) for p in clean):
        return Unplannable(number, title, "the scope contains only test or configuration files")
    targets = tuple(test_id(t) for t in _field(body, "tests") if "::" in t)
    new_tests = bool(re.search(r"^\s*(?:[-*]\s*)?new tests\s*:\s*(yes|allowed|true)\s*$", body, flags=re.I | re.M))
    return Task(id=f"gh-{number}", title=title, body=body[:6000], scope=tuple(clean), target_tests=targets,
                budget=budget or Budget(), source=str(issue.get("html_url", "")), allow_new_tests=new_tests)


def plan(issues: list[dict[str, Any]], tree: Tree, budget: Budget | None = None) -> tuple[list[Task], list[Unplannable]]:
    tasks, skipped = [], []
    for issue in issues:
        result = plan_issue(issue, tree, budget)
        (tasks if isinstance(result, Task) else skipped).append(result)  # type: ignore[arg-type]
    return tasks, skipped
