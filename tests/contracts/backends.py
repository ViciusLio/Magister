"""Implementations under contract test (ADR 0019, rule 7).

Each backend gives the contract suite a way to open handles on one store location, the error
types it raises when it refuses a write, and the raw rewrites someone with the application's
own database access could try (each must be refused). To put a new implementation under the
contract, add a builder here and its name to `ALL` (and to `DURABLE` if it outlives the
process).

Postgres runs only when `MAGISTER_TEST_POSTGRES_URL` is set (the `store-contracts` workflow
starts a Postgres service). With `MAGISTER_REQUIRE_POSTGRES=1` a missing URL fails the run
instead of skipping, so that workflow cannot pass without testing Postgres.
"""

from __future__ import annotations

import os
import sqlite3
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from magister.audit import AuditStore, MemoryAuditStore, SqliteAuditStore
from magister.errors import AuditIntegrityError

ALL = ("memory", "sqlite", "postgres")
APPEND_ONLY = "audit log is append-only"
SEQUENCE = "audit sequence violation"
DURABLE = ("sqlite", "postgres")

POSTGRES_URL_ENV = "MAGISTER_TEST_POSTGRES_URL"
REQUIRE_POSTGRES_ENV = "MAGISTER_REQUIRE_POSTGRES"


@dataclass
class Backend:
    name: str
    _open: Callable[[], AuditStore]
    refusal: tuple[type[BaseException], ...]
    # Raw rewrites through the backend itself: (description, expected refusal message,
    # attempt(run_id)). The message proves the store's own guard refused, not a typo.
    tampering: list[tuple[str, str, Callable[[str], None]]] = field(default_factory=list)
    _closers: list[Callable[[], None]] = field(default_factory=list)

    def open(self) -> AuditStore:
        """A new handle on the same store (a second connection, for durable backends)."""
        store = self._open()
        close = getattr(store, "close", None)
        if callable(close):
            self._closers.append(close)
        return store

    def close_all(self) -> None:
        for close in reversed(self._closers):
            close()
        self._closers.clear()


def _memory() -> Backend:
    store = MemoryAuditStore()
    return Backend("memory", lambda: store, (AuditIntegrityError,))


def _sqlite(tmp_path: Path) -> Backend:
    path = tmp_path / "audit.db"

    def raw(statement: str, params: tuple[Any, ...]) -> Callable[[str], None]:
        def attempt(run_id: str) -> None:
            conn = sqlite3.connect(str(path))
            try:
                with conn:
                    conn.execute(statement, tuple(run_id if p is _RUN else p for p in params))
            finally:
                conn.close()

        return attempt

    return Backend(
        "sqlite",
        lambda: SqliteAuditStore(path),
        (sqlite3.Error,),
        [
            (
                "UPDATE",
                APPEND_ONLY,
                raw("UPDATE audit SET record = record WHERE run_id = ?", (_RUN,)),
            ),
            ("DELETE", APPEND_ONLY, raw("DELETE FROM audit WHERE run_id = ?", (_RUN,))),
            (
                "INSERT OR REPLACE of seq 0",
                SEQUENCE,
                raw(
                    "INSERT OR REPLACE INTO audit (run_id, seq, record) VALUES (?, 0, '{}')",
                    (_RUN,),
                ),
            ),
        ],
    )


def _postgres() -> Backend:
    url = os.environ.get(POSTGRES_URL_ENV)
    if not url:
        if os.environ.get(REQUIRE_POSTGRES_ENV) == "1":
            pytest.fail(f"{REQUIRE_POSTGRES_ENV}=1 but {POSTGRES_URL_ENV} is not set")
        pytest.skip(f"{POSTGRES_URL_ENV} not set (the store-contracts workflow sets it)")
    psycopg = pytest.importorskip("psycopg")
    from psycopg import sql

    from magister.postgres import PostgresAuditStore

    schema = "t_" + uuid.uuid4().hex[:20]

    def raw(statement: str, with_run: bool) -> Callable[[str], None]:
        def attempt(run_id: str) -> None:
            with psycopg.connect(url, autocommit=True) as conn:
                conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                conn.execute(statement, (run_id,) if with_run else None)

        return attempt

    backend = Backend(
        "postgres",
        lambda: PostgresAuditStore(url, schema=schema),
        (psycopg.Error,),
        [
            (
                "UPDATE",
                APPEND_ONLY,
                raw("UPDATE audit SET record = record WHERE run_id = %s", True),
            ),
            ("DELETE", APPEND_ONLY, raw("DELETE FROM audit WHERE run_id = %s", True)),
            ("TRUNCATE", APPEND_ONLY, raw("TRUNCATE audit", False)),
            (
                "upsert of seq 0",
                SEQUENCE,
                raw(
                    "INSERT INTO audit (run_id, seq, record) VALUES (%s, 0, '{}') "
                    "ON CONFLICT (run_id, seq) DO UPDATE SET record = EXCLUDED.record",
                    True,
                ),
            ),
        ],
    )

    def drop() -> None:
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))

    backend._closers.insert(0, drop)  # runs last: after every handle is closed
    return backend


class _RunMarker:
    """Stands for the run id in a raw SQLite statement's parameters."""


_RUN = _RunMarker()


def build(name: str, tmp_path: Path) -> Backend:
    if name == "memory":
        return _memory()
    if name == "sqlite":
        return _sqlite(tmp_path)
    if name == "postgres":
        return _postgres()
    raise ValueError(name)
