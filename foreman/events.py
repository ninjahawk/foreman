"""Append-only, hash-chained event log in SQLite. It is the only state the orchestrator has.

The scheduler writes events; the dashboard, crash recovery and receipt verification all read the same rows.
Each event stores the hash of the previous event of its run, so an edited or deleted row is detectable.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .models import canonical, sha256

GENESIS = "0" * 64

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    seq      INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id   TEXT NOT NULL,
    ts       REAL NOT NULL,
    type     TEXT NOT NULL,
    task_id  TEXT,
    data     TEXT NOT NULL,
    prev     TEXT NOT NULL,
    hash     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_run ON events(run_id, seq);
CREATE TABLE IF NOT EXISTS artifacts (
    hash     TEXT PRIMARY KEY,
    body     TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class Event:
    seq: int
    run_id: str
    ts: float
    type: str
    task_id: str | None
    data: dict[str, Any]
    prev: str
    hash: str

    def to_json(self) -> dict[str, Any]:
        return {"seq": self.seq, "run_id": self.run_id, "ts": self.ts, "type": self.type,
                "task_id": self.task_id, "data": self.data, "hash": self.hash}


def event_hash(run_id: str, ts: float, type_: str, task_id: str | None, data: dict[str, Any], prev: str) -> str:
    return sha256(canonical([run_id, ts, type_, task_id, data, prev]))


class EventLog:
    """Thread-safe: worker threads, the gate and the HTTP layer all share one instance."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self.path = str(path)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.executescript(_SCHEMA)
        self._lock = threading.Lock()
        self._subscribers: list[Callable[[Event], None]] = []

    # -- writing ---------------------------------------------------------------------------------------------
    def append(self, run_id: str, type_: str, task_id: str | None = None, **data: Any) -> Event:
        data = json.loads(json.dumps(data))  # normalise (tuples -> lists) so the stored row hashes the same
        with self._lock:
            row = self._db.execute("SELECT hash FROM events WHERE run_id=? ORDER BY seq DESC LIMIT 1",
                                   (run_id,)).fetchone()
            prev = row[0] if row else GENESIS
            ts = round(time.time(), 6)
            h = event_hash(run_id, ts, type_, task_id, data, prev)
            cur = self._db.execute(
                "INSERT INTO events(run_id, ts, type, task_id, data, prev, hash) VALUES (?,?,?,?,?,?,?)",
                (run_id, ts, type_, task_id, json.dumps(data, sort_keys=True), prev, h))
            ev = Event(int(cur.lastrowid or 0), run_id, ts, type_, task_id, data, prev, h)
            subscribers = list(self._subscribers)
        for fn in subscribers:
            try:
                fn(ev)
            except Exception:  # a broken dashboard connection must never stop the scheduler
                pass
        return ev

    def put_artifact(self, body: str) -> str:
        h = sha256(body)
        with self._lock:
            self._db.execute("INSERT OR IGNORE INTO artifacts(hash, body) VALUES (?,?)", (h, body))
        return h

    # -- reading ---------------------------------------------------------------------------------------------
    def get_artifact(self, h: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT body FROM artifacts WHERE hash=?", (h,)).fetchone()
        return row[0] if row else None

    def read(self, run_id: str, after: int = 0) -> list[Event]:
        with self._lock:
            rows = self._db.execute(
                "SELECT seq, run_id, ts, type, task_id, data, prev, hash FROM events WHERE run_id=? AND seq>? "
                "ORDER BY seq", (run_id, after)).fetchall()
        return [Event(r[0], r[1], r[2], r[3], r[4], json.loads(r[5]), r[6], r[7]) for r in rows]

    def runs(self) -> list[str]:
        with self._lock:
            return [r[0] for r in self._db.execute("SELECT run_id FROM events GROUP BY run_id ORDER BY MIN(seq)")]

    def subscribe(self, fn: Callable[[Event], None]) -> Callable[[], None]:
        with self._lock:
            self._subscribers.append(fn)

        def unsubscribe() -> None:
            with self._lock:
                if fn in self._subscribers:
                    self._subscribers.remove(fn)
        return unsubscribe

    # -- integrity -------------------------------------------------------------------------------------------
    def verify_chain(self, run_id: str) -> tuple[bool, str]:
        """Recompute every hash of a run. Returns (ok, message)."""
        prev = GENESIS
        n = 0
        for ev in self.read(run_id):
            if ev.prev != prev:
                return False, f"event {ev.seq}: previous-hash link broken"
            if event_hash(ev.run_id, ev.ts, ev.type, ev.task_id, ev.data, ev.prev) != ev.hash:
                return False, f"event {ev.seq}: content does not match its hash"
            prev = ev.hash
            n += 1
        return True, f"{n} events, chain intact"

    def close(self) -> None:
        with self._lock:
            self._db.close()
