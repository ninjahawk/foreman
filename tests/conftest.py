import pytest

from bench import load_bench
from foreman.events import EventLog
from foreman.gate import EvidenceGate
from foreman.models import Budget
from foreman.workers.scripted import ScriptedWorker


@pytest.fixture(scope="session")
def bench():
    return load_bench()


@pytest.fixture(scope="session")
def gate(bench):
    g = EvidenceGate()
    g.base_run(bench.base)  # measured once for the whole session
    return g


@pytest.fixture()
def log():
    return EventLog()


@pytest.fixture(scope="session")
def task_of(bench):
    by_id = {t.id: t for t in bench.tasks}
    return by_id.__getitem__


@pytest.fixture(scope="session")
def worker(bench):
    def make(behaviour, name=None, **kw):
        return ScriptedWorker(name or behaviour, behaviour, bench.solutions, bench.cheats, **kw)
    return make


@pytest.fixture(scope="session")
def with_budget(bench):
    """Copies of bench tasks with a different budget."""
    from dataclasses import replace

    def make(ids, **budget):
        return [replace(t, budget=Budget(**budget)) for t in bench.tasks if t.id in ids]
    return make
