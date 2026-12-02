"""Issues in, pull requests out: the whole path for one GitHub repository."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Sequence

from .events import EventLog
from .gate import Gate
from .github import GitHub, GitHubError, pr_body
from .models import Budget
from .orchestrator import Config, Orchestrator
from .planner import Unplannable, plan
from .state import fold
from .workers.base import RateLimited, Worker


@dataclass
class PipelineResult:
    run_id: str | None
    view: dict[str, Any] = field(default_factory=dict)
    pull_requests: list[dict[str, Any]] = field(default_factory=list)   # {task_id, url | error | dry_run}
    unplannable: list[Unplannable] = field(default_factory=list)


def run_repository(gh: GitHub, repo: str, workers: Sequence[Worker], gate: Gate, log: EventLog,
                   label: str | None = "foreman", ref: str | None = None, dry_run: bool = True,
                   config: Config | None = None, budget: Budget | None = None,
                   receipt_key: str | None = None, limit: int = 20) -> PipelineResult:
    """Plan the open issues of `repo`, run them, and open one pull request per accepted task.

    With `dry_run` (the default) nothing is written to GitHub; the pull request texts are returned instead.
    A failure to open one pull request does not affect the others: the patch and its receipt stay in the log.
    """
    base_branch = ref or gh.default_branch(repo)
    tree = gh.tree(repo, base_branch)
    tasks, unplannable = plan(gh.issues(repo, label=label, limit=limit), tree, budget)
    if not tasks:
        return PipelineResult(run_id=None, unplannable=unplannable)
    run_id = Orchestrator(log, gate, workers, config, receipt_key=receipt_key).run(tasks, tree)
    view = fold(log.read(run_id))
    by_id = {t.id: t for t in tasks}
    result = PipelineResult(run_id=run_id, view=view, unplannable=unplannable)
    for task_id, state in view["tasks"].items():
        receipt = state["receipt"]
        if not receipt:
            continue
        task = by_id[task_id]
        body = pr_body(task.source, receipt, receipt["hash"])
        entry: dict[str, Any] = {"task_id": task_id, "title": task.title, "body": body}
        if dry_run:
            entry["dry_run"] = True
        else:
            patch = json.loads(log.get_artifact(receipt["patch"]) or "{}")
            try:
                pr = gh.open_pull_request(repo, base_branch, f"foreman/{task_id}-{receipt['hash'][:8]}", task.title,
                                          body, patch)
                entry["url"] = pr.get("html_url")
                log.append(run_id, "pr.opened", task_id, url=entry["url"], receipt=receipt["hash"])
            except (GitHubError, RateLimited) as exc:
                entry["error"] = str(exc)
                log.append(run_id, "pr.failed", task_id, error=str(exc)[:300])
        result.pull_requests.append(entry)
    return result
