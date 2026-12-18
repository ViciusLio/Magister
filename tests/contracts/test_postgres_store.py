"""What the Postgres audit store adds beyond the shared contract: least privilege (migrate as
the owner, open as a role that may only SELECT and INSERT), refusal of unknown schemas, and
refusal to open when its guards were tampered with. Runs only where Postgres is available (the
`store-contracts` workflow, which fails instead of skipping)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from magister import AuditLog, SimClock, verify_records
from magister.errors import AuditIntegrityError

from .backends import APPEND_ONLY, PostgresAdmin, new_schema, postgres_admin


@pytest.fixture
def admin() -> PostgresAdmin:
    return postgres_admin()


@pytest.fixture
def schema(admin: PostgresAdmin) -> Iterator[str]:
    name = new_schema()
    yield name
    admin.drop_schema(name)


def _store_cls() -> Any:
    from magister.postgres import PostgresAuditStore

    return PostgresAuditStore


def _unsupported() -> type[Exception]:
    from magister.postgres import UnsupportedSchemaError

    return UnsupportedSchemaError


def test_the_application_role_can_append_but_not_migrate_or_disable_guards(
    admin: PostgresAdmin, schema: str
) -> None:
    store_cls = _store_cls()
    store_cls.migrate(admin.url, schema=schema)
    app_url, drop_role = admin.restricted_role(schema)
    try:
        store = store_cls(app_url, schema=schema)
        try:
            log = AuditLog("r1", store, clock=SimClock())
            log.append("run.started", "bob")
            assert verify_records(store.records("r1"), expect_head=log.head) == log.head
        finally:
            store.close()
        with pytest.raises(admin.psycopg.Error):  # DDL needs the owner
            store_cls.migrate(app_url, schema=schema)
        with admin.psycopg.connect(app_url, autocommit=True) as conn:
            conn.execute(
                admin.sql.SQL("SET search_path TO {}").format(admin.sql.Identifier(schema))
            )
            for statement in (
                "ALTER TABLE audit DISABLE TRIGGER audit_sequence",
                "DROP TRIGGER audit_no_rewrite ON audit",
                "SET session_replication_role = replica",
                "UPDATE audit SET record = record",
                "DELETE FROM audit",
            ):
                with pytest.raises(admin.psycopg.errors.InsufficientPrivilege):
                    conn.execute(statement)
        store_cls(app_url, schema=schema).close()  # guards still intact
    finally:
        drop_role()


def test_guards_fire_even_in_replica_mode(admin: PostgresAdmin, schema: str) -> None:
    store_cls = _store_cls()
    store_cls.migrate(admin.url, schema=schema)
    store = store_cls(admin.url, schema=schema)
    try:
        AuditLog("r1", store, clock=SimClock()).append("run.started", "bob")
    finally:
        store.close()
    with admin.psycopg.connect(admin.url, autocommit=True) as conn:
        conn.execute(admin.sql.SQL("SET search_path TO {}").format(admin.sql.Identifier(schema)))
        conn.execute("SET session_replication_role = replica")  # superuser only
        with pytest.raises(admin.psycopg.Error, match=APPEND_ONLY):
            conn.execute("DELETE FROM audit")


def test_opening_refuses_a_schema_that_was_never_migrated(
    admin: PostgresAdmin, schema: str
) -> None:
    with pytest.raises(_unsupported(), match="migrate"):
        _store_cls()(admin.url, schema=schema)


def test_opening_and_migrating_refuse_a_newer_schema_version(
    admin: PostgresAdmin, schema: str
) -> None:
    store_cls = _store_cls()
    store_cls.migrate(admin.url, schema=schema)
    admin.run(schema, "UPDATE magister_schema SET version = version + 1 WHERE component = 'audit'")
    with pytest.raises(_unsupported(), match="version 2"):
        store_cls(admin.url, schema=schema)
    with pytest.raises(_unsupported(), match="version 2"):
        store_cls.migrate(admin.url, schema=schema)


@pytest.mark.parametrize(
    ("tampering", "found"),
    [
        ("ALTER TABLE audit DISABLE TRIGGER audit_sequence", "audit_sequence is not ENABLE ALWAYS"),
        (
            "ALTER TABLE audit ENABLE TRIGGER audit_no_rewrite",
            "audit_no_rewrite is not ENABLE ALWAYS",
        ),
        ("ALTER TABLE audit ENABLE REPLICA TRIGGER audit_no_truncate", "audit_no_truncate is not"),
        ("DROP TRIGGER audit_no_truncate ON audit", "audit_no_truncate is missing"),
        (
            "CREATE OR REPLACE FUNCTION magister_audit_sequence() RETURNS trigger "
            "LANGUAGE plpgsql AS $$BEGIN RETURN NEW; END$$",
            "magister_audit_sequence was changed",
        ),
        (
            "CREATE TRIGGER zz_rewrite BEFORE INSERT ON audit "
            "FOR EACH ROW EXECUTE FUNCTION magister_audit_sequence()",
            "unexpected trigger zz_rewrite",
        ),
        ("CREATE RULE drop_all AS ON INSERT TO audit DO INSTEAD NOTHING", "a rule"),
        ("ALTER TABLE audit ENABLE ROW LEVEL SECURITY", "row-level security"),
    ],
    ids=[
        "disabled",
        "origin-only",
        "replica-only",
        "dropped",
        "function-replaced",
        "extra-trigger",
        "rule",
        "row-security",
    ],
)
def test_opening_refuses_tampered_guards(
    admin: PostgresAdmin, schema: str, tampering: str, found: str
) -> None:
    store_cls = _store_cls()
    store_cls.migrate(admin.url, schema=schema)
    already_open = store_cls(admin.url, schema=schema)
    try:
        admin.run(schema, tampering)  # the owner can do this; the store must notice
        with pytest.raises(AuditIntegrityError, match=found):
            store_cls(admin.url, schema=schema)
        with pytest.raises(AuditIntegrityError, match=found):
            already_open.verify_guards()  # a host can re-check at any time
    finally:
        already_open.close()


def test_migrate_restores_disabled_guards(admin: PostgresAdmin, schema: str) -> None:
    store_cls = _store_cls()
    store_cls.migrate(admin.url, schema=schema)
    admin.run(schema, "ALTER TABLE audit DISABLE TRIGGER ALL")
    with pytest.raises(AuditIntegrityError):
        store_cls(admin.url, schema=schema)
    store_cls.migrate(admin.url, schema=schema)
    store_cls(admin.url, schema=schema).close()


def test_a_bad_schema_name_is_refused_before_connecting() -> None:
    pytest.importorskip("psycopg")
    store_cls = _store_cls()
    for bad in ("Public", "1abc", "a-b", "x" * 64, 'a"; DROP TABLE audit; --'):
        with pytest.raises(ValueError, match="schema"):
            store_cls("postgresql://unused", schema=bad)
        with pytest.raises(ValueError, match="schema"):
            store_cls.migrate("postgresql://unused", schema=bad)
