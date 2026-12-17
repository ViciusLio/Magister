"""Where the state of live runs is kept between processes (ADR 0013).

The audit chain holds hashes, never payloads, so it cannot rebuild a run by itself. A run-state
store keeps one document per run that has not ended (its artifacts with payloads, cursor,
pending gate, Andon...) and a few engine-level values. The engine authenticates each document
with its audit key and cross-checks it with the chain when it restores the run: the chain stays
the authority.
"""

from __future__ import annotations

import hashlib
import hmac
import sqlite3
import threading
from pathlib import Path
from typing import Protocol

# Domain separation: a state MAC can never be confused with an audit record MAC.
_MAC_PREFIX = b"magister.run-state.v1\x00"
STATE_FORMAT = 1


class RunStateStore(Protocol):
    """One opaque document per live run, plus named engine-level values."""

    def put(self, run_id: str, blob: str) -> None: ...

    def remove(self, run_id: str) -> None: ...

    def items(self) -> list[tuple[str, str]]: ...

    def get_value(self, name: str) -> str | None: ...

    def set_value(self, name: str, value: str) -> None: ...


class MemoryRunStateStore:
    """For tests: survives an engine, not a process."""

    def __init__(self) -> None:
        self._runs: dict[str, str] = {}
        self._values: dict[str, str] = {}
        self._lock = threading.Lock()

    def put(self, run_id: str, blob: str) -> None:
        with self._lock:
            self._runs[run_id] = blob

    def remove(self, run_id: str) -> None:
        with self._lock:
            self._runs.pop(run_id, None)

    def items(self) -> list[tuple[str, str]]:
        with self._lock:
            return sorted(self._runs.items())

    def get_value(self, name: str) -> str | None:
        with self._lock:
            return self._values.get(name)

    def set_value(self, name: str, value: str) -> None:
        with self._lock:
            self._values[name] = value


class SqliteRunStateStore:
    """Two tables in a SQLite file (usually the audit database), never part of the audit chain.
    A locked database is waited for up to `timeout_s` seconds."""

    def __init__(self, path: str | Path, *, timeout_s: float = 30.0) -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, timeout=timeout_s)
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS run_state (
                    run_id TEXT PRIMARY KEY,
                    state TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS engine_state (
                    name TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )

    def put(self, run_id: str, blob: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO run_state (run_id, state) VALUES (?, ?) "
                "ON CONFLICT(run_id) DO UPDATE SET state = excluded.state",
                (run_id, blob),
            )

    def remove(self, run_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM run_state WHERE run_id = ?", (run_id,))

    def items(self) -> list[tuple[str, str]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT run_id, state FROM run_state ORDER BY run_id"
            ).fetchall()
        return [(str(r[0]), str(r[1])) for r in rows]

    def get_value(self, name: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM engine_state WHERE name = ?", (name,)
            ).fetchone()
        return None if row is None else str(row[0])

    def set_value(self, name: str, value: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO engine_state (name, value) VALUES (?, ?) "
                "ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                (name, value),
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def state_mac(key: bytes, document: bytes) -> str:
    """HMAC-SHA256 of a canonical state document, domain-separated from audit MACs."""
    return hmac.new(key, _MAC_PREFIX + document, hashlib.sha256).hexdigest()
