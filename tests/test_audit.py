from __future__ import annotations

import dataclasses
import itertools
import sqlite3
from pathlib import Path

import pytest

import magister
from magister import (
    AuditIntegrityError,
    AuditLog,
    MemoryAuditStore,
    SimClock,
    SqliteAuditStore,
    verify_records,
)
from magister.audit import GENESIS_HASH
from magister.cli import main


def build(
    store: MemoryAuditStore | SqliteAuditStore, run_id: str = "r1", *, seal: bool = True
) -> AuditLog:
    log = AuditLog(run_id, store, clock=SimClock())
    log.append("run.started", "bob", line="x")
    log.append("station.started", "agent:a", station="a")
    if seal:
        log.append("run.completed", "magister", status="completed")
    return log


def test_chain_verifies_and_links_to_genesis() -> None:
    log = build(MemoryAuditStore())
    records = log.records()
    assert records[0].prev_hash == GENESIS_HASH
    assert all(b.prev_hash == a.hash for a, b in itertools.pairwise(records))
    assert log.verify() == log.head


def test_altering_a_record_is_detected() -> None:
    store = MemoryAuditStore()
    log = build(store)
    store.records("r1")[1].data["station"] = "evil"
    with pytest.raises(AuditIntegrityError, match="altered"):
        log.verify()


def test_deleting_or_reordering_is_detected() -> None:
    records = build(MemoryAuditStore()).records()
    with pytest.raises(AuditIntegrityError):
        verify_records([records[0], records[2]])
    with pytest.raises(AuditIntegrityError):
        verify_records([records[1], records[0], records[2]])


def test_forged_record_with_recomputed_hash_breaks_the_next_link() -> None:
    records = build(MemoryAuditStore()).records()
    forged = dataclasses.replace(records[1], actor="someone-else")
    forged = dataclasses.replace(forged, hash=forged.expected_hash())
    with pytest.raises(AuditIntegrityError, match="broken chain"):
        verify_records([records[0], forged, records[2]])


def test_a_log_resumes_from_an_existing_chain() -> None:
    store = MemoryAuditStore()
    build(store, seal=False)
    again = AuditLog("r1", store, clock=SimClock())
    again.append("andon.released", "bob")
    assert len(again.records()) == 3
    assert again.verify() == again.head


def test_payload_must_be_json_serialisable() -> None:
    log = AuditLog("r1", MemoryAuditStore())
    with pytest.raises(TypeError):
        log.append("x", "a", bad=object())


def test_sqlite_store_persists_and_is_append_only(tmp_path: Path) -> None:
    db = tmp_path / "audit.db"
    store = SqliteAuditStore(db)
    build(store)
    store.close()

    reopened = SqliteAuditStore(db)
    assert verify_records(reopened.records("r1"))
    assert reopened.run_ids() == ["r1"]
    reopened.close()

    raw = sqlite3.connect(db)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        raw.execute("UPDATE audit SET record = '{}' WHERE seq = 0")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        raw.execute("DELETE FROM audit")
    raw.close()


def test_cli_verify_ok_and_fail(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "audit.db"
    store = SqliteAuditStore(db)
    build(store, "good")
    store.close()
    assert main(["audit", "verify", "--db", str(db)]) == 0
    assert "OK" in capsys.readouterr().out

    # An attacker with raw file access drops the triggers and edits a record.
    raw = sqlite3.connect(db)
    raw.executescript("DROP TRIGGER audit_no_update;")
    raw.execute("UPDATE audit SET record = replace(record, 'agent:a', 'agent:b') WHERE seq = 1")
    raw.commit()
    raw.close()
    assert main(["audit", "verify", "--db", str(db), "--run", "good"]) == 2
    assert "FAIL" in capsys.readouterr().out


def test_cli_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["version"]) == 0
    # the CLI prints the package's one version string, the same one the wheel's metadata carries
    assert capsys.readouterr().out.strip() == magister.__version__ == "0.1.0b1"
