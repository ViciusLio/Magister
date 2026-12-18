"""Postgres audit store (experimental, extra `magister[postgres]`; ADR 0002, ADR 0019).

`PostgresAuditStore` implements the `AuditStore` Protocol on Postgres 14 or later and passes the
same contract suite as the SQLite store (`tests/contracts/test_audit_store.py`). It is not part
of the public API yet (`magister.__all__`). No host selects it from configuration, and its
schema may still change before it is declared stable.

Two steps, two roles (least privilege):

- `PostgresAuditStore.migrate(conninfo, schema=...)` creates or upgrades the schema: the tables,
  the guard functions and their triggers. Run it as the role that owns the tables, once per
  release, as a deployment step.
- `PostgresAuditStore(conninfo, schema=...)` opens the store for the application. It runs **no
  DDL**. It refuses to open unless the schema version is one this release knows and the guards
  are intact (see `verify_guards`). The application's role needs only `USAGE` on the schema,
  `SELECT, INSERT` on `audit` and `SELECT` on `magister_schema`. It must not own the tables.

What the guards enforce: triggers refuse UPDATE, DELETE and TRUNCATE on `audit`, and refuse an
INSERT whose `seq` is not the next one of its run. When two connections race for the same
`seq`, the primary key refuses the second. The triggers are `ENABLE ALWAYS`, so they also fire
under `session_replication_role = replica`. Records are stored as their exact canonical JSON
text, so the chain hashes do not depend on the database.

What they do not stop (they are detected, not prevented):

- the table owner (or a superuser) can `ALTER TABLE audit DISABLE TRIGGER ...`, `DROP TRIGGER`,
  replace a guard function, add a trigger or a rule that rewrites rows, enable row-level
  security, or drop the table. `verify_guards` refuses each of these when the store is opened,
  and a host can call it again at any time (for example from a readiness probe). It does not
  run before each statement, so a change made and undone between two checks is not seen;
- a superuser can do anything, including editing rows with the guards off and putting them
  back. Only signed and externally anchored chain heads detect that
  (docs/production-readiness.md, area 6);
- `OVERRIDING SYSTEM VALUE` does not apply: the table has no identity or generated columns.

Text that is not valid Unicode (a lone surrogate) cannot be stored: Postgres refuses it, and
`AuditLog` cannot hash it anyway (canonical JSON is encoded as UTF-8). It fails closed before
anything is written.
"""

from __future__ import annotations

import re
import threading
from typing import Any

import psycopg
from psycopg import errors as pg_errors
from psycopg import sql

from .audit import AuditRecord
from .errors import AuditIntegrityError

__all__ = ["SCHEMA_VERSION", "PostgresAuditStore", "UnsupportedSchemaError"]

SCHEMA_VERSION = 1
_COMPONENT = "audit"
# A fixed key for pg_advisory_xact_lock, so two migrations never run at once.
_DDL_LOCK = 0x6D61676973746572  # "magister"
_SCHEMA_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_SEQUENCE = "audit sequence violation"

# Bodies of the guard functions. `verify_guards` compares them with `pg_proc.prosrc`.
_APPEND_ONLY_BODY = """
BEGIN
    RAISE EXCEPTION 'audit log is append-only';
END
"""
_SEQUENCE_BODY = """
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
"""

# pg_trigger.tgtype bits: ROW 1, BEFORE 2, INSERT 4, DELETE 8, UPDATE 16, TRUNCATE 32.
_GUARDS = {
    "audit_no_rewrite": ("magister_audit_append_only", 1 | 2 | 8 | 16),
    "audit_no_truncate": ("magister_audit_append_only", 2 | 32),
    "audit_sequence": ("magister_audit_sequence", 1 | 2 | 4),
}
_BODIES = {
    "magister_audit_append_only": _APPEND_ONLY_BODY,
    "magister_audit_sequence": _SEQUENCE_BODY,
}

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
    "CREATE OR REPLACE FUNCTION magister_audit_append_only() RETURNS trigger "
    f"LANGUAGE plpgsql AS $${_APPEND_ONLY_BODY}$$",
    "CREATE OR REPLACE FUNCTION magister_audit_sequence() RETURNS trigger "
    f"LANGUAGE plpgsql AS $${_SEQUENCE_BODY}$$",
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
    # ALWAYS: fire also when session_replication_role is 'replica'.
    "ALTER TABLE audit ENABLE ALWAYS TRIGGER audit_no_rewrite",
    "ALTER TABLE audit ENABLE ALWAYS TRIGGER audit_no_truncate",
    "ALTER TABLE audit ENABLE ALWAYS TRIGGER audit_sequence",
)


class UnsupportedSchemaError(RuntimeError):
    """The database holds no audit schema, or a version this release does not know."""


def _check_schema_name(schema: str) -> None:
    if not _SCHEMA_NAME.fullmatch(schema):
        raise ValueError("schema: 1 to 63 of a-z, 0-9 and _, not starting with a digit")


def _version(conn: Any) -> int | None:
    row = conn.execute(
        "SELECT version FROM magister_schema WHERE component = %s", (_COMPONENT,)
    ).fetchone()
    return None if row is None else int(row[0])


class PostgresAuditStore:
    """Audit records in Postgres. `conninfo` is a libpq connection string or URL. `schema` is
    the Postgres schema that holds the tables: `migrate` creates it, and opening never does."""

    @staticmethod
    def migrate(conninfo: str, *, schema: str = "public") -> int:
        """Create or upgrade the schema (DDL; run it as the owning role). Returns the version.
        It is idempotent, and safe if two deployments run it at once."""
        _check_schema_name(schema)
        with psycopg.connect(conninfo, autocommit=True) as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_DDL_LOCK,))
            conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema)))
            conn.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(schema)))
            conn.execute(_DDL[0])
            found = _version(conn)
            if found is not None and found > SCHEMA_VERSION:
                raise UnsupportedSchemaError(
                    f"the audit schema is version {found}; this release knows up to "
                    f"{SCHEMA_VERSION}: upgrade magister"
                )
            for statement in _DDL[1:]:
                conn.execute(statement)
            conn.execute(
                "INSERT INTO magister_schema (component, version) VALUES (%s, %s) "
                "ON CONFLICT (component) DO NOTHING",
                (_COMPONENT, SCHEMA_VERSION),
            )
        return SCHEMA_VERSION

    def __init__(self, conninfo: str, *, schema: str = "public") -> None:
        _check_schema_name(schema)
        self._schema = schema
        self._lock = threading.Lock()
        self._conn: Any = psycopg.connect(conninfo, autocommit=True)
        try:
            self._conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            self.verify_guards()
        except BaseException:
            self._conn.close()
            raise

    def verify_guards(self) -> None:
        """Refuse unless the schema version is known and every guard is in place, enabled
        ALWAYS and running the expected code. Also refuse rules, extra triggers and row-level
        security on `audit`, which could rewrite or hide records. It only reads, so any role
        that can open the store can run it."""
        with self._lock:
            tables = self._conn.execute(
                "SELECT c.relname, c.oid, c.relrowsecurity FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = %s AND c.relname IN ('audit', 'magister_schema') "
                "AND c.relkind = 'r'",
                (self._schema,),
            ).fetchall()
            found = {str(r[0]): (int(r[1]), bool(r[2])) for r in tables}
            version = _version(self._conn) if "magister_schema" in found else None
            if version is None:
                raise UnsupportedSchemaError(
                    f"no audit schema in {self._schema!r}: run PostgresAuditStore.migrate "
                    "as the owning role first"
                )
            if version != SCHEMA_VERSION:
                raise UnsupportedSchemaError(
                    f"the audit schema is version {version}; this release knows "
                    f"{SCHEMA_VERSION}: upgrade magister or run its migration"
                )
            if "audit" not in found:
                raise AuditIntegrityError("audit guards: the audit table is missing")
            oid, row_security = found["audit"]
            problems: list[str] = []
            if row_security:
                problems.append("row-level security is enabled on audit")
            rules = self._conn.execute(
                "SELECT count(*) FROM pg_rewrite WHERE ev_class = %s", (oid,)
            ).fetchone()
            if rules is not None and int(rules[0]) > 0:
                problems.append("a rule is defined on audit")
            rows = self._conn.execute(
                "SELECT t.tgname, t.tgenabled, t.tgtype, p.proname, p.prosrc, pn.nspname "
                "FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid "
                "JOIN pg_namespace pn ON pn.oid = p.pronamespace "
                "WHERE t.tgrelid = %s AND NOT t.tgisinternal",
                (oid,),
            ).fetchall()
        seen = {str(r[0]): (str(r[1]), int(r[2]), str(r[3]), str(r[4]), str(r[5])) for r in rows}
        for name in sorted(set(seen) - set(_GUARDS)):
            problems.append(f"unexpected trigger {name}")
        for name, (function, tgtype) in _GUARDS.items():
            if name not in seen:
                problems.append(f"trigger {name} is missing")
                continue
            enabled, found_type, proname, source, namespace = seen[name]
            if enabled != "A":
                problems.append(f"trigger {name} is not ENABLE ALWAYS ({enabled})")
            if found_type != tgtype:
                problems.append(f"trigger {name} fires on the wrong events")
            if proname != function or namespace != self._schema:
                problems.append(f"trigger {name} runs another function")
            elif source != _BODIES[function]:
                problems.append(f"function {function} was changed")
        if problems:
            raise AuditIntegrityError("audit guards: " + "; ".join(problems))

    def append(self, record: AuditRecord) -> None:
        try:
            with self._lock, self._conn.transaction():
                self._conn.execute(
                    "INSERT INTO audit (run_id, seq, record) VALUES (%s, %s, %s)",
                    (record.run_id, record.seq, record.to_json()),
                )
        except pg_errors.RaiseException as exc:
            if _SEQUENCE in str(exc):
                raise AuditIntegrityError(_SEQUENCE) from exc
            raise
        except (pg_errors.UniqueViolation, pg_errors.CheckViolation) as exc:
            # A concurrent append took this seq first (or a negative seq): the same refusal.
            raise AuditIntegrityError(_SEQUENCE) from exc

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
