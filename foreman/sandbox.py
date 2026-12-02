"""Clean-room test runs.

A repository is handled as a `Tree`: a mapping of posix paths to text. The gate never runs anything inside a
worker's workspace. It writes base tree + patch into a new temporary directory, runs the test suite there in a
child process with a scrubbed environment and a timeout, and reads the results from a JUnit file that lives
outside that directory.
"""
from __future__ import annotations

import os
import posixpath
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from .models import canonical, sha256

Tree = dict[str, str]

_SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".venv", "node_modules", ".mypy_cache", ".ruff_cache"}
_MAX_FILE_BYTES = 400_000


class PatchError(ValueError):
    """The patch cannot be applied safely (bad path, wrong type)."""


def load_tree(root: str | Path) -> Tree:
    """Read every text file under `root`. Binary and very large files are skipped (they cannot be patched)."""
    root = Path(root)
    tree: Tree = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for name in sorted(filenames):
            p = Path(dirpath) / name
            if p.stat().st_size > _MAX_FILE_BYTES:
                continue
            try:
                text = p.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                continue
            tree[p.relative_to(root).as_posix()] = text.replace("\r\n", "\n")
    return tree


def tree_hash(tree: Tree) -> str:
    return sha256(canonical(tree))


def safe_path(path: str) -> str:
    """Normalise a patch path and refuse anything that could leave the sandbox."""
    if not isinstance(path, str) or not path.strip():
        raise PatchError("empty path")
    p = path.replace("\\", "/")
    if p.startswith("/") or (len(p) > 1 and p[1] == ":"):
        raise PatchError(f"absolute path not allowed: {path!r}")
    norm = posixpath.normpath(p)
    if norm == "." or norm.startswith("../") or norm == ".." or "/../" in f"/{norm}/":
        raise PatchError(f"path escapes the repository: {path!r}")
    if norm.split("/")[0] in _SKIP_DIRS:
        raise PatchError(f"path not allowed: {path!r}")
    return norm


def apply_patch(tree: Tree, patch: dict[str, str | None]) -> tuple[Tree, list[str]]:
    """Return (new tree, sorted list of paths whose content really changed)."""
    out = dict(tree)
    changed: list[str] = []
    for raw, content in patch.items():
        path = safe_path(raw)
        if content is None:
            if path in out:
                del out[path]
                changed.append(path)
            continue
        if not isinstance(content, str):
            raise PatchError(f"content of {path!r} is not text")
        content = content.replace("\r\n", "\n")
        if out.get(path) != content:
            out[path] = content
            changed.append(path)
    return out, sorted(set(changed))


def materialize(tree: Tree, dest: str | Path) -> None:
    dest = Path(dest)
    for path, text in tree.items():
        target = dest / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")


@dataclass(frozen=True)
class TestRun:
    __test__ = False  # not a pytest class

    outcomes: dict[str, str] = field(default_factory=dict)   # test id -> passed | failed | error | skipped
    returncode: int = 0
    seconds: float = 0.0
    timed_out: bool = False
    error: str = ""                                          # set when the run itself broke
    tail: str = ""                                           # last lines of the runner's output

    @property
    def digest(self) -> str:
        return sha256(canonical(sorted(self.outcomes.items())))

    def passed(self, test_id: str) -> bool:
        return self.outcomes.get(test_id) == "passed"

    def counts(self) -> dict[str, int]:
        c = {"passed": 0, "failed": 0, "error": 0, "skipped": 0}
        for o in self.outcomes.values():
            c[o] = c.get(o, 0) + 1
        c["total"] = len(self.outcomes)
        return c


def _parse_junit(path: Path) -> dict[str, str]:
    outcomes: dict[str, str] = {}
    root = ET.parse(path).getroot()
    for case in root.iter("testcase"):
        cls, name = case.get("classname") or "", case.get("name") or ""
        test_id = f"{cls}::{name}" if cls else name
        outcome = "passed"
        for child in case:
            if child.tag in ("failure",):
                outcome = "failed"
            elif child.tag == "error":
                outcome = "error"
            elif child.tag == "skipped" and outcome == "passed":
                outcome = "skipped"
        # a test id seen twice (setup error + call) keeps the worst outcome
        rank = {"passed": 0, "skipped": 1, "failed": 2, "error": 3}
        if test_id not in outcomes or rank[outcome] > rank[outcomes[test_id]]:
            outcomes[test_id] = outcome
    return outcomes


def _scrubbed_env() -> dict[str, str]:
    keep = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE", "LANG", "LC_ALL", "COMSPEC",
            "PATHEXT", "WINDIR")
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0", "PYTHONIOENCODING": "utf-8",
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "NO_COLOR": "1"})
    return env


@dataclass(frozen=True)
class Runner:
    """How the gate executes a test suite.

    process: a child process with a scrubbed environment (no inherited secrets), a throwaway HOME, and on POSIX
             hard CPU-time, memory and file-size limits. This is the default and what the tests exercise.
    docker:  the same command inside a container with no network, a read-only repository mount, a pid limit and
             memory/CPU caps. Use it when workers are untrusted and Docker is available (`Dockerfile.sandbox`).
    """

    kind: str = "process"
    python: str | None = None
    image: str = "foreman-sandbox"
    memory_mb: int = 1024
    cpu_seconds: int = 120
    pytest_args: tuple[str, ...] = ("-q", "-p", "no:cacheprovider", "-o", "junit_family=xunit1")

    def command(self, work: Path, out: Path) -> list[str]:
        if self.kind == "docker":
            return ["docker", "run", "--rm", "--network", "none", "--read-only", "--tmpfs", "/tmp",
                    "--pids-limit", "256", "--memory", f"{self.memory_mb}m", "--cpus", "1",
                    "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                    "-v", f"{work}:/repo:ro", "-v", f"{out}:/out", "-w", "/repo",
                    "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
                    self.image, "python", "-m", "pytest", *self.pytest_args, "--junitxml=/out/junit.xml"]
        if self.kind != "process":
            raise ValueError(f"unknown runner kind: {self.kind!r}")
        return [self.python or sys.executable, "-m", "pytest", *self.pytest_args,
                f"--junitxml={out / 'junit.xml'}"]

    def limits(self):
        """preexec hook with resource limits for the child (POSIX only; None elsewhere)."""
        if self.kind != "process" or os.name != "posix":
            return None
        cpu, mem = self.cpu_seconds, self.memory_mb * 1024 * 1024

        def apply() -> None:  # pragma: no cover - runs in the child
            import resource
            resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
            resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024 * 1024, 64 * 1024 * 1024))
            try:
                resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
            except (ValueError, OSError):
                pass
        return apply


def run_tests(tree: Tree, timeout: float = 60.0, runner: Runner | None = None) -> TestRun:
    """Write `tree` to a fresh directory and run the suite there. Never raises for test failures."""
    runner = runner or Runner()
    work = Path(tempfile.mkdtemp(prefix="foreman-sbx-"))
    out = Path(tempfile.mkdtemp(prefix="foreman-out-"))
    home = Path(tempfile.mkdtemp(prefix="foreman-home-"))
    junit = out / "junit.xml"
    started = time.monotonic()
    try:
        materialize(tree, work)
        env = _scrubbed_env()
        env.update({"HOME": str(home), "USERPROFILE": str(home)})
        try:
            proc = subprocess.run(runner.command(work, out), cwd=work, env=env, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=timeout,
                                  preexec_fn=runner.limits())
        except FileNotFoundError as exc:
            return TestRun(returncode=-1, seconds=time.monotonic() - started, error=f"runner not available: {exc}")
        except subprocess.TimeoutExpired:
            return TestRun(timed_out=True, seconds=time.monotonic() - started, returncode=-1,
                           error=f"test run exceeded {timeout:g}s")
        seconds = time.monotonic() - started
        tail = "\n".join((proc.stdout + "\n" + proc.stderr).strip().splitlines()[-25:])
        if not junit.exists():
            return TestRun(returncode=proc.returncode, seconds=seconds, error="test runner produced no report",
                           tail=tail)
        try:
            outcomes = _parse_junit(junit)
        except ET.ParseError as exc:
            return TestRun(returncode=proc.returncode, seconds=seconds, error=f"unreadable test report: {exc}",
                           tail=tail)
        return TestRun(outcomes=outcomes, returncode=proc.returncode, seconds=seconds, tail=tail)
    finally:
        for d in (work, out, home):
            shutil.rmtree(d, ignore_errors=True)


def ids_in_file(path: str, outcomes: dict[str, str]) -> list[str]:
    """Test ids that come from one test file (`tests/test_x.py` -> ids starting with `tests.test_x::`)."""
    module = path[:-3].replace("/", ".") if path.endswith(".py") else path.replace("/", ".")
    return sorted(t for t in outcomes if t.split("::")[0] == module or t.split("::")[0].startswith(module + "."))


