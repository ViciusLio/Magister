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
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

# Domain separation: a state MAC can never be confused with an audit record MAC.
_MAC_PREFIX = b"magister.run-state.v1\x00"
# Version of the saved run document. Every bump ships a migration from the previous version
# in STATE_MIGRATIONS (ADR 0013, decision 9), so live runs saved by the previous release are
# restored, not ended.
STATE_FORMAT = 5


def _one_to_two(document: dict[str, Any]) -> dict[str, Any]:
    """Format 2 (ADR 0016, question 12) adds `parallel` (the parallel step the run is in) and
    `station_bounds` (the per-station worst-case table); a format-1 run had neither."""
    return {**document, "format": 2, "parallel": None, "station_bounds": None}


def _two_to_three(document: dict[str, Any]) -> dict[str, Any]:
    """Format 3 (ADR 0025, section 6) adds `orchestrations` (per master station, where its
    orchestration is); a format-2 run had none."""
    return {**document, "format": 3, "orchestrations": {}}


def _three_to_four(document: dict[str, Any]) -> dict[str, Any]:
    """Format 4 (ADR 0027) adds `evaluations` (each evaluated station's automatic evaluation
    loop) and a pending gate's `evaluation` and `evaluation_sha256`; a format-3 run had none."""
    gate = document.get("pending_gate")
    if isinstance(gate, dict):
        gate = {**gate, "evaluation": [], "evaluation_sha256": {}}
    return {**document, "format": 4, "evaluations": {}, "pending_gate": gate}


def _four_to_five(document: dict[str, Any]) -> dict[str, Any]:
    """Format 5 (ADR 0031) adds a pending gate's `writes` (the files its approval would save
    through a connector); a format-4 run had none."""
    gate = document.get("pending_gate")
    if isinstance(gate, dict):
        gate = {**gate, "writes": []}
    return {**document, "format": 5, "pending_gate": gate}


# from_version -> function turning a document of that version into one of from_version + 1.
STATE_MIGRATIONS: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {
    1: _one_to_two,
    2: _two_to_three,
    3: _three_to_four,
    4: _four_to_five,
}
# Version of the run-state tables. A database written by a newer schema is refused (never
# guessed at); an older one is migrated in `SqliteRunStateStore.__init__`.
SCHEMA_VERSION = 1


class StateSchemaError(Exception):
    """The run-state tables were written by a newer, unknown schema."""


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
                CREATE TABLE IF NOT EXISTS run_state_schema (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    version INTEGER NOT NULL
                );
                """
            )
            row = self._conn.execute("SELECT version FROM run_state_schema").fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO run_state_schema (id, version) VALUES (1, ?)", (SCHEMA_VERSION,)
                )
            elif not isinstance(row[0], int) or row[0] > SCHEMA_VERSION:
                raise StateSchemaError(
                    f"the run-state tables have schema version {row[0]!r}; this version of "
                    f"Magister knows up to {SCHEMA_VERSION}: upgrade Magister"
                )
            # (row[0] < SCHEMA_VERSION: table migrations go here when the schema changes)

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

    def schema_version(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT version FROM run_state_schema").fetchone()
        return int(row[0])

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def state_mac(key: bytes, document: bytes) -> str:
    """HMAC-SHA256 of a canonical state document, domain-separated from audit MACs."""
    return hmac.new(key, _MAC_PREFIX + document, hashlib.sha256).hexdigest()
