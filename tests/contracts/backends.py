"""Implementations under contract test (ADR 0019, rule 7).

Each backend gives the contract suite a way to open handles on one store location, and the raw
rewrites someone with the backend's own access could try (each must be refused by the store's
guards, with the guard's own message). Refusals through the `AuditStore` Protocol are always
`AuditIntegrityError`, whatever the backend.

To put a new implementation under the contract, add one entry to `REGISTRY`: `ALL` and `DURABLE`
are derived from it, so a durable backend cannot be left out of the durable cases.

Postgres runs only when `MAGISTER_TEST_POSTGRES_URL` is set (the `store-contracts` workflow
starts a Postgres service). With `MAGISTER_REQUIRE_POSTGRES=1` a missing URL fails the run
instead of skipping, so that workflow cannot pass without testing Postgres. The URL's role must
be able to create roles and schemas (the CI service's superuser): each test migrates its own
schema as that role, then opens the store as a fresh role that may only SELECT and INSERT.
"""

from __future__ import annotations

import dataclasses
import os
import secrets
import sqlite3
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from magister.audit import AuditStore, MemoryAuditStore, SqliteAuditStore

POSTGRES_URL_ENV = "MAGISTER_TEST_POSTGRES_URL"
REQUIRE_POSTGRES_ENV = "MAGISTER_REQUIRE_POSTGRES"

APPEND_ONLY = "audit log is append-only"
SEQUENCE = "audit sequence violation"


@dataclass
class Backend:
    name: str
    _open: Callable[[], AuditStore]
    backend_error: tuple[type[BaseException], ...] = ()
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


def _memory(_: Path) -> Backend:
    store = MemoryAuditStore()
    return Backend("memory", lambda: store)


def _sqlite(tmp_path: Path) -> Backend:
    path = tmp_path / "audit.db"

    def raw(statement: str) -> Callable[[str], None]:
        def attempt(run_id: str) -> None:
            conn = sqlite3.connect(str(path))
            try:
                with conn:
                    conn.execute(statement, (run_id,))
            finally:
                conn.close()

        return attempt

    return Backend(
        "sqlite",
        lambda: SqliteAuditStore(path),
        (sqlite3.Error,),
        [
            ("UPDATE", APPEND_ONLY, raw("UPDATE audit SET record = record WHERE run_id = ?")),
            ("DELETE", APPEND_ONLY, raw("DELETE FROM audit WHERE run_id = ?")),
            (
                "INSERT OR REPLACE of seq 0",
                SEQUENCE,
                raw("INSERT OR REPLACE INTO audit (run_id, seq, record) VALUES (?, 0, '{}')"),
            ),
        ],
    )


def _anchored_sqlite(tmp_path: Path) -> Backend:
    """`AnchoredAuditStore` (ADR 0022) is a store too: it must pass the same contract around a
    durable backend, checkpointing every record to a file anchor."""
    from magister.anchoring import AnchoredAuditStore, FileAnchorSink

    inner = _sqlite(tmp_path)
    sink = FileAnchorSink(tmp_path / "anchors.jsonl")
    return dataclasses.replace(
        inner,
        name="anchored-sqlite",
        _open=lambda: AnchoredAuditStore(inner._open(), sink, every=1),
        _closers=[],
    )


class PostgresAdmin(NamedTuple):
    url: str
    psycopg: Any
    sql: Any
    make_conninfo: Callable[..., str]

    def run(self, schema: str, statement: str, params: tuple[Any, ...] | None = None) -> None:
        with self.psycopg.connect(self.url, autocommit=True) as conn:
            conn.execute(self.sql.SQL("SET search_path TO {}").format(self.sql.Identifier(schema)))
            conn.execute(statement, params)

    def drop_schema(self, schema: str) -> None:
        with self.psycopg.connect(self.url, autocommit=True) as conn:
            conn.execute(
                self.sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(self.sql.Identifier(schema))
            )

    def restricted_role(self, schema: str) -> tuple[str, Callable[[], None]]:
        """A new login role with USAGE on the schema, SELECT/INSERT on audit and SELECT on
        magister_schema only. Returns its conninfo and a cleanup."""
        role = "r_" + uuid.uuid4().hex[:16]
        password = secrets.token_hex(16)
        ident = self.sql.Identifier
        with self.psycopg.connect(self.url, autocommit=True) as conn:
            conn.execute(
                self.sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    ident(role), self.sql.Literal(password)
                )
            )
            conn.execute(
                self.sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(ident(schema), ident(role))
            )
            conn.execute(
                self.sql.SQL("GRANT SELECT, INSERT ON {}.audit TO {}").format(
                    ident(schema), ident(role)
                )
            )
            conn.execute(
                self.sql.SQL("GRANT SELECT ON {}.magister_schema TO {}").format(
                    ident(schema), ident(role)
                )
            )

        def cleanup() -> None:
            with self.psycopg.connect(self.url, autocommit=True) as conn:
                conn.execute(self.sql.SQL("DROP OWNED BY {}").format(ident(role)))
                conn.execute(self.sql.SQL("DROP ROLE IF EXISTS {}").format(ident(role)))

        conninfo = self.make_conninfo(self.url, user=role, password=password)
        return conninfo, cleanup


def postgres_admin() -> PostgresAdmin:
    url = os.environ.get(POSTGRES_URL_ENV)
    if not url:
        if os.environ.get(REQUIRE_POSTGRES_ENV) == "1":
            pytest.fail(f"{REQUIRE_POSTGRES_ENV}=1 but {POSTGRES_URL_ENV} is not set")
        pytest.skip(f"{POSTGRES_URL_ENV} not set (the store-contracts workflow sets it)")
    psycopg = pytest.importorskip("psycopg")
    conninfo = pytest.importorskip("psycopg.conninfo")
    from psycopg import sql

    return PostgresAdmin(url, psycopg, sql, conninfo.make_conninfo)


def new_schema() -> str:
    return "t_" + uuid.uuid4().hex[:20]


def _postgres(_: Path) -> Backend:
    admin = postgres_admin()
    from magister.postgres import PostgresAuditStore

    schema = new_schema()
    PostgresAuditStore.migrate(admin.url, schema=schema)  # the owner migrates
    app_url, drop_role = admin.restricted_role(schema)  # the application only reads and inserts

    def raw(statement: str, with_run: bool) -> Callable[[str], None]:
        def attempt(run_id: str) -> None:  # as the owner: only the guards can stop it
            admin.run(schema, statement, (run_id,) if with_run else None)

        return attempt

    backend = Backend(
        "postgres",
        lambda: PostgresAuditStore(app_url, schema=schema),
        (admin.psycopg.Error,),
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
        admin.drop_schema(schema)
        drop_role()

    backend._closers.insert(0, drop)  # runs last: after every handle is closed
    return backend


class Entry(NamedTuple):
    durable: bool
    build: Callable[[Path], Backend]


REGISTRY: dict[str, Entry] = {
    "memory": Entry(durable=False, build=_memory),
    "sqlite": Entry(durable=True, build=_sqlite),
    "anchored-sqlite": Entry(durable=True, build=_anchored_sqlite),
    "postgres": Entry(durable=True, build=_postgres),
}
ALL = tuple(REGISTRY)
DURABLE = tuple(name for name, entry in REGISTRY.items() if entry.durable)


def build(name: str, tmp_path: Path) -> Backend:
    return REGISTRY[name].build(tmp_path)
