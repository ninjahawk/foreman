"""The one interface every worker implements, scripted or model-backed."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..models import Claim
from ..sandbox import Tree


class RateLimited(Exception):
    """The worker's backend asked us to slow down. The scheduler backs off and tries again."""

    def __init__(self, retry_after: float = 1.0, detail: str = "") -> None:
        super().__init__(detail or f"rate limited, retry after {retry_after:g}s")
        self.retry_after = retry_after


class WorkerError(Exception):
    """The worker failed in a way a retry might fix (bad model output, transport error)."""


@dataclass
class WorkerContext:
    task: dict[str, Any]                # Task.public(): id, title, body, scope, target_tests. No sealed tests.
    tree: Tree                          # a private copy of the base tree
    attempt: int = 1
    feedback: str | None = None         # the gate's findings on the previous attempt
    seed: int = 0
    cancel: threading.Event = field(default_factory=threading.Event)  # set on kill or timeout

    def cancelled(self) -> bool:
        return self.cancel.is_set()


class Worker(Protocol):
    name: str

    def run(self, ctx: WorkerContext) -> Claim: ...
