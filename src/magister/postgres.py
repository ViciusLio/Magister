"""Postgres audit store (experimental, extra `magister[postgres]`; ADR 0002, ADR 0019).

`PostgresAuditStore` implements the `AuditStore` Protocol on Postgres 14 or later and passes the
same contract suite as the SQLite store (`tests/contracts/test_audit_store.py`). It is not part
of the public API yet (`magister.__all__`): no host selects it from configuration, and its
schema may still change before it is declared stable.

What it enforces, like the SQLite store: one table, `audit`, whose triggers refuse UPDATE,
DELETE and TRUNCATE, and refuse an INSERT whose `seq` is not the next one of its run (the
primary key refuses a duplicate when two connections race for the same `seq`). Records are
stored as the exact canonical JSON text, so the chain hashes are unaffected by the database.

What it does not: a role that owns the table can drop or disable the triggers. In production
the application should connect with a role that has only `INSERT` and `SELECT` on `audit`
and `magister_schema`, and the tables should belong to another role; even then, a database
superuser can rewrite everything, which is why chain heads need an external anchor
(docs/production-readiness.md, area 6).

The schema version is kept in `magister_schema` (component `audit`, version 1); a store opened
on a newer version refuses to start.
"""

from __future__ import annotations

import re
import threading
from typing import Any

import psycopg
from psycopg import sql

from .audit import AuditRecord

__all__ = ["SCHEMA_VERSION", "PostgresAuditStore", "UnsupportedSchemaError"]

SCHEMA_VERSION = 1
_COMPONENT = "audit"
# A fixed key for pg_advisory_xact_lock, so two processes never create the schema at once.
_DDL_LOCK = 0x6D61676973746572  # "magister"
_SCHEMA_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")

_DDL = (
    """
    CREATE TABLE IF NOT EXISTS magister_schema (
        component TEXT PRIMARY KEY,
        version INTEGER NOT NULL CHECK (version > 0)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS audit (
        run_id TEXT NOT NULL,
        seq INTEGER NOT NULL CHECK (seq >= 0),
        record TEXT NOT NULL,
        PRIMARY KEY (run_id, seq)
    )
    """,
    """
    CREATE OR REPLACE FUNCTION magister_audit_append_only() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'audit log is append-only';
    END
    $$
    """,
    """
    CREATE OR REPLACE FUNCTION magister_audit_sequence() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        expected INTEGER;
    BEGIN
        EXECUTE format(
            'SELECT COALESCE(MAX(seq), -1) + 1 FROM %I.%I WHERE run_id = $1',
            TG_TABLE_SCHEMA, TG_TABLE_NAME
        ) INTO expected USING NEW.run_id;
        IF NEW.seq <> expected THEN
            RAISE EXCEPTION 'audit sequence violation';
        END IF;
        RETURN NEW;
    END
    $$
    """,
    """
    CREATE OR REPLACE TRIGGER audit_no_rewrite BEFORE UPDATE OR DELETE ON audit
    FOR EACH ROW EXECUTE FUNCTION magister_audit_append_only()
    """,
    """
    CREATE OR REPLACE TRIGGER audit_no_truncate BEFORE TRUNCATE ON audit
    FOR EACH STATEMENT EXECUTE FUNCTION magister_audit_append_only()
    """,
    """
    CREATE OR REPLACE TRIGGER audit_sequence BEFORE INSERT ON audit
    FOR EACH ROW EXECUTE FUNCTION magister_audit_sequence()
    """,
)


class UnsupportedSchemaError(RuntimeError):
    """The database holds a schema version this release does not know."""


class PostgresAuditStore:
    """Audit records in Postgres. `conninfo` is a libpq connection string or URL; `schema`
    is the Postgres schema that holds the tables (created if missing)."""

    def __init__(self, conninfo: str, *, schema: str = "public") -> None:
        if not _SCHEMA_NAME.fullmatch(schema):
            raise ValueError("schema: 1 to 63 of a-z, 0-9 and _, not starting with a digit")
        self._lock = threading.Lock()
        self._conn: Any = psycopg.connect(conninfo, autocommit=True)
        try:
            with self._lock, self._conn.transaction():
                self._conn.execute("SELECT pg_advisory_xact_lock(%s)", (_DDL_LOCK,))
                self._conn.execute(
                    sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema))
                )
                self._conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                for statement in _DDL:
                    self._conn.execute(statement)
                self._conn.execute(
                    "INSERT INTO magister_schema (component, version) VALUES (%s, %s) "
                    "ON CONFLICT (component) DO NOTHING",
                    (_COMPONENT, SCHEMA_VERSION),
                )
                row = self._conn.execute(
                    "SELECT version FROM magister_schema WHERE component = %s", (_COMPONENT,)
                ).fetchone()
            if row is None:  # the row was just inserted unless it was there already
                raise UnsupportedSchemaError("the audit schema has no version row")
            version = int(row[0])
            if version > SCHEMA_VERSION:
                raise UnsupportedSchemaError(
                    f"the audit schema is version {version}; this release knows "
                    f"{SCHEMA_VERSION} or older: upgrade magister"
                )
        except BaseException:
            self._conn.close()
            raise

    def append(self, record: AuditRecord) -> None:
        with self._lock, self._conn.transaction():
            self._conn.execute(
                "INSERT INTO audit (run_id, seq, record) VALUES (%s, %s, %s)",
                (record.run_id, record.seq, record.to_json()),
            )

    def records(self, run_id: str) -> list[AuditRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT record FROM audit WHERE run_id = %s ORDER BY seq", (run_id,)
            ).fetchall()
        return [AuditRecord.from_json(str(r[0])) for r in rows]

    def run_ids(self) -> list[str]:
        # COLLATE "C": code-point order, the same in every database and as in SQLite.
        with self._lock:
            rows = self._conn.execute(
                'SELECT DISTINCT run_id COLLATE "C" AS r FROM audit ORDER BY r'
            ).fetchall()
        return [str(r[0]) for r in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
