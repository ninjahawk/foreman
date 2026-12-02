"""Budgets and the kill switch. The scheduler checks both before every step that costs something."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from .models import Budget, Usage


class BudgetExceeded(Exception):
    def __init__(self, what: str, used: float, limit: float) -> None:
        super().__init__(f"{what}: used {used:g} of {limit:g}")
        self.what, self.used, self.limit = what, used, limit


@dataclass
class TaskLedger:
    """Spend of one task across all its attempts."""

    budget: Budget
    attempts: int = 0
    usage: Usage = Usage()
    started: float = field(default_factory=time.monotonic)

    def charge(self, usage: Usage) -> None:
        self.usage = self.usage + usage

    def check(self) -> None:
        if self.usage.tokens > self.budget.max_tokens:
            raise BudgetExceeded("task tokens", self.usage.tokens, self.budget.max_tokens)
        elapsed = time.monotonic() - self.started
        if elapsed > self.budget.max_seconds:
            raise BudgetExceeded("task seconds", round(elapsed, 1), self.budget.max_seconds)

    def can_attempt(self) -> bool:
        return self.attempts < self.budget.max_attempts

    def seconds_left(self) -> float:
        return max(0.0, self.budget.max_seconds - (time.monotonic() - self.started))


class RunLedger:
    """Ceiling for the whole run. Thread-safe: workers charge it concurrently."""

    def __init__(self, max_tokens: int = 2_000_000, max_seconds: float = 3600.0) -> None:
        self.max_tokens, self.max_seconds = max_tokens, max_seconds
        self._usage = Usage()
        self._lock = threading.Lock()
        self._started = time.monotonic()

    def charge(self, usage: Usage) -> None:
        with self._lock:
            self._usage = self._usage + usage

    @property
    def usage(self) -> Usage:
        with self._lock:
            return self._usage

    def check(self) -> None:
        used = self.usage.tokens
        if used > self.max_tokens:
            raise BudgetExceeded("run tokens", used, self.max_tokens)
        elapsed = time.monotonic() - self._started
        if elapsed > self.max_seconds:
            raise BudgetExceeded("run seconds", round(elapsed, 1), self.max_seconds)


class KillSwitch:
    """One flag every worker and the scheduler poll. Tripping is idempotent and cannot be undone for a run."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self.reason = ""

    def trip(self, reason: str = "operator") -> None:
        if not self._event.is_set():
            self.reason = reason
            self._event.set()

    @property
    def tripped(self) -> bool:
        return self._event.is_set()

    def wait(self, seconds: float) -> bool:
        """Sleep that ends early when the switch trips. Returns True if tripped."""
        return self._event.wait(seconds)
