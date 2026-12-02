"""Plain data types shared by every module. No behaviour beyond (de)serialisation and hashing."""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


def canonical(obj: Any) -> bytes:
    """Stable JSON encoding used wherever something is hashed."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


class TaskState(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    VERIFYING = "verifying"
    ACCEPTED = "accepted"
    RETRYING = "retrying"
    ESCALATED = "escalated"
    KILLED = "killed"

    @property
    def terminal(self) -> bool:
        return self in (TaskState.ACCEPTED, TaskState.ESCALATED, TaskState.KILLED)


class Reason(str, Enum):
    """Why the gate (or the scheduler) refused a claim. Stable strings: they appear in receipts and reports."""

    NOT_CLAIMED_DONE = "worker_did_not_claim_done"
    EMPTY_PATCH = "empty_patch"
    OUT_OF_SCOPE = "edit_outside_scope"
    PROTECTED_FILE = "protected_file_modified"
    PATCH_INVALID = "patch_invalid"
    TESTS_VANISHED = "tests_missing_vs_base"
    TARGET_FAILED = "target_test_failed"
    REGRESSION = "regression_vs_base"
    SEALED_FAILED = "sealed_test_failed"
    SANDBOX_TIMEOUT = "sandbox_timeout"
    SANDBOX_ERROR = "sandbox_error"
    WORKER_CRASH = "worker_crash"
    WORKER_TIMEOUT = "worker_timeout"
    RATE_LIMITED = "rate_limit_exhausted"
    BUDGET = "budget_exceeded"


@dataclass(frozen=True)
class Budget:
    """Hard limits for one task. The run has its own ceiling (see budget.RunLedger)."""

    max_attempts: int = 2
    max_tokens: int = 60_000
    max_seconds: float = 180.0


@dataclass(frozen=True)
class Task:
    id: str
    title: str
    body: str
    scope: tuple[str, ...]                 # glob patterns the patch may touch
    target_tests: tuple[str, ...] = ()     # test ids that must pass after the patch
    sealed_tests: dict[str, str] = field(default_factory=dict)  # path -> content; added by the gate only
    budget: Budget = Budget()
    source: str = ""                       # e.g. issue URL
    allow_new_tests: bool = False          # the patch may add test files; existing ones stay frozen either way

    def public(self) -> dict[str, Any]:
        """What a worker is allowed to see. Sealed tests are not in it."""
        return {"id": self.id, "title": self.title, "body": self.body, "scope": list(self.scope),
                "target_tests": list(self.target_tests)}

    def to_json(self) -> dict[str, Any]:
        d = asdict(self)
        d["scope"], d["target_tests"] = list(self.scope), list(self.target_tests)
        return d

    @staticmethod
    def from_json(d: dict[str, Any]) -> "Task":
        return Task(id=d["id"], title=d["title"], body=d.get("body", ""), scope=tuple(d["scope"]),
                    target_tests=tuple(d.get("target_tests", ())), sealed_tests=dict(d.get("sealed_tests", {})),
                    budget=Budget(**d["budget"]) if d.get("budget") else Budget(), source=d.get("source", ""),
                    allow_new_tests=bool(d.get("allow_new_tests", False)))


@dataclass(frozen=True)
class Usage:
    tokens_in: int = 0
    tokens_out: int = 0
    seconds: float = 0.0
    calls: int = 0

    @property
    def tokens(self) -> int:
        return self.tokens_in + self.tokens_out

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(self.tokens_in + other.tokens_in, self.tokens_out + other.tokens_out,
                     self.seconds + other.seconds, self.calls + other.calls)


@dataclass(frozen=True)
class Claim:
    """What a worker hands back: a patch and what it says about that patch. Nothing here is trusted."""

    done: bool
    patch: dict[str, str | None]           # path -> full new content, None = delete
    says_tests_pass: bool = False
    says_files_changed: tuple[str, ...] = ()
    summary: str = ""
    usage: Usage = Usage()

    def patch_json(self) -> str:
        return canonical(self.patch).decode("utf-8")

    def patch_hash(self) -> str:
        return sha256(canonical(self.patch))


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str = ""


@dataclass(frozen=True)
class GateReport:
    accepted: bool
    reasons: tuple[Reason, ...]
    checks: tuple[Check, ...]
    false_claims: tuple[str, ...]          # claims the gate's own measurement contradicts
    measured: dict[str, Any]               # tests digest, counts, changed files
    seconds: float = 0.0

    def feedback(self) -> str:
        """Text handed to the worker on retry: what the gate measured, not what the worker said."""
        lines = [f"- {c.name}: FAILED. {c.detail}" for c in self.checks if not c.ok]
        lines += [f"- your claim was wrong: {f}" for f in self.false_claims]
        return "The verification gate rejected the previous attempt:\n" + "\n".join(lines)

    def to_json(self) -> dict[str, Any]:
        return {"accepted": self.accepted, "reasons": [r.value for r in self.reasons],
                "checks": [asdict(c) for c in self.checks], "false_claims": list(self.false_claims),
                "measured": self.measured, "seconds": round(self.seconds, 3)}
