"""Regression tests for the second-model review of ADR 0010 (2026-12-04), core part.

R1: a billed call, or the closing record, must not vanish when the audit store is locked.
R3: refused real-model starts cannot flood the control chain and their counts are not lost.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from magister import (
    AuditRecord,
    Engine,
    LineDef,
    MemoryAuditStore,
    PermissionDenied,
    Principal,
    Role,
    RunStatus,
    SqliteAuditStore,
)

from .conftest import TOY_LINE, draft, publish
from .test_live_start_permission import MANAGER, VALIDATOR, RealModel


class FlakyStore(MemoryAuditStore):
    """Refuses appends of the given record types (a locked database, as the store sees it)."""

    def __init__(self, refuse: set[str]) -> None:
        super().__init__()
        self.refuse = refuse

    def append(self, record: AuditRecord) -> None:
        if record.type in self.refuse or "*" in self.refuse:
            raise sqlite3.OperationalError("database is locked")
        super().append(record)


def _types(store: MemoryAuditStore, run_id: str) -> list[str]:
    return [r.type for r in store.records(run_id)]


# ---------------------------------------------------------------------------------- R1
def test_r1_a_billed_call_whose_record_cannot_be_written_is_charged_in_station_failed() -> None:
    store = FlakyStore({"llm.call"})
    engine = Engine({"draft": draft, "publish": publish}, llm=RealModel(), audit_store=store)
    run = engine.start(LineDef.from_yaml(TOY_LINE), triggered_by=MANAGER, initial={"topic": "t"})
    assert run.status is RunStatus.FAILED
    records = store.records(run.id)
    failed = next(r for r in records if r.type == "station.failed")
    assert failed.data["charged_usd"] == pytest.approx(0.001)
    assert "billed model call could not be written" in failed.data["error"]
    assert records[-1].type == "run.ended"
    assert records[-1].data["cost_usd"] == pytest.approx(0.001)


def test_r1_the_closing_record_is_attempted_even_if_station_failed_is_not_written() -> None:
    store = FlakyStore({"llm.call", "station.failed"})
    engine = Engine({"draft": draft, "publish": publish}, llm=RealModel(), audit_store=store)
    run = engine.start(LineDef.from_yaml(TOY_LINE), triggered_by=MANAGER, initial={"topic": "t"})
    assert run.status is RunStatus.FAILED
    assert _types(store, run.id)[-1] == "run.ended"
    assert store.records(run.id)[-1].data["cost_usd"] == pytest.approx(0.001)


def test_r1_if_nothing_can_be_written_the_run_still_ends_failed_and_says_so() -> None:
    store = FlakyStore(set())
    engine = Engine({"draft": draft, "publish": publish}, llm=RealModel(), audit_store=store)
    run = engine.start(LineDef.from_yaml(TOY_LINE), triggered_by=MANAGER, initial={"topic": "t"})
    assert run.status is RunStatus.AWAITING_GATE
    store.refuse = {"*"}
    pending = run.pending_gate
    assert pending is not None
    with pytest.raises(sqlite3.OperationalError):  # the decision itself is not recorded
        engine.decide(run, pending.id, principal=Principal.human("val", Role.VALIDATOR),
                      decision="reject", note="redo")  # fmt: skip
    assert run.status is RunStatus.AWAITING_GATE  # nothing changed (audit first, ADR 0006)
    # a station that fails while the store is down: no exception escapes, the run says why
    store.refuse = {"llm.call", "station.failed", "run.ended", "llm.call_failed"}
    run2 = engine.start(LineDef.from_yaml(TOY_LINE), triggered_by=MANAGER, initial={"topic": "t"})
    assert run2.status is RunStatus.FAILED
    assert run2.end_reason is not None and "closing audit record could not be written" in (
        run2.end_reason
    )


def test_r1_the_sqlite_audit_store_waits_out_a_lock(tmp_path: Path) -> None:
    db = tmp_path / "a.db"
    store = SqliteAuditStore(db)
    store._conn.execute("PRAGMA busy_timeout = 100")  # as short as the review's probe
    blocker = sqlite3.connect(db, isolation_level=None, check_same_thread=False)
    blocker.execute("BEGIN IMMEDIATE")
    threading.Timer(0.8, _unlock, args=(blocker,)).start()
    engine = Engine({"draft": draft, "publish": publish}, llm=RealModel(), audit_store=store)
    run = engine.start(LineDef.from_yaml(TOY_LINE), triggered_by=MANAGER, initial={"topic": "t"})
    assert run.status is RunStatus.AWAITING_GATE
    assert [r.type for r in store.records(run.id)][-1] == "gate.requested"
    store.close()


def test_r1_a_store_gives_up_after_its_retry_budget(tmp_path: Path) -> None:
    db = tmp_path / "a.db"
    store = SqliteAuditStore(db, lock_retry_s=0.2)
    store._conn.execute("PRAGMA busy_timeout = 50")
    blocker = sqlite3.connect(db, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    engine = Engine({}, audit_store=store)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        engine.control_log()
    blocker.execute("ROLLBACK")
    blocker.close()
    store.close()


# ---------------------------------------------------------------------------------- R3
class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 4, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now


def _denials(store: MemoryAuditStore) -> list[Any]:
    return [
        r
        for rid in store.run_ids()
        if rid.startswith("control-")
        for r in store.records(rid)
        if r.type == "run.start_denied" or r.data.get("coalesced")
    ]


def test_r3_unregistered_identities_of_any_kind_write_nothing() -> None:
    store = MemoryAuditStore()
    engine = Engine({}, audit_store=store, directory={VALIDATOR.id: VALIDATOR})
    for i in range(50):
        for p in (Principal.agent(f"ghost-{i}"), Principal.system(f"sys-{i}"),
                  Principal.human(f"h-{i}", Role.MANAGER)):  # fmt: skip
            with pytest.raises(PermissionDenied, match="not a registered identity"):
                engine.check_can_start(p, real_model=True, line="paid")
    with pytest.raises(PermissionDenied, match="not a registered identity"):
        engine.check_can_start(Principal.agent("A" * 100_000), real_model=True, line="paid")
    assert store.run_ids() == [] and engine._denials == {}


def test_r3_actor_and_line_are_capped_and_coalescing_is_per_principal() -> None:
    store = MemoryAuditStore()
    engine = Engine({}, audit_store=store)  # no directory: the Python API
    with pytest.raises(PermissionDenied):
        engine.check_can_start(Principal.agent("A" * 100_000), real_model=True, line="x" * 500)
    (first,) = _denials(store)
    assert len(first.actor) == 64 and first.data["line"] == "?"
    for i in range(200):  # one validator, 200 line names: one record
        with pytest.raises(PermissionDenied):
            engine.check_can_start(VALIDATOR, real_model=True, line=f"line-{i}")
    records = [r for r in _denials(store) if r.actor == VALIDATOR.id]
    assert len(records) == 1 and records[0].data["line"] == "line-0"


def test_r3_expired_windows_are_evicted_with_their_counts_written() -> None:
    store = MemoryAuditStore()
    clock = Clock()
    engine = Engine({}, audit_store=store, clock=clock)
    for _ in range(5):
        with pytest.raises(PermissionDenied):
            engine.check_can_start(VALIDATOR, real_model=True, line="paid")
    assert len(engine._denials) == 1
    clock.now += timedelta(seconds=61)
    other = Principal.human("nora")
    with pytest.raises(PermissionDenied):
        engine.check_can_start(other, real_model=True, line="paid")
    assert list(engine._denials) == [(engine.control_chain_id, "nora", "run.start_denied",
                                      "only a manager or an architect can start a run with a "
                                      "real model")]  # fmt: skip
    pending = [r for r in _denials(store) if r.data.get("coalesced")]
    assert [(r.actor, r.data["repeats_not_recorded"]) for r in pending] == [("val", 4)]


def test_r3_flush_denials_writes_pending_counts_at_shutdown() -> None:
    store = MemoryAuditStore()
    engine = Engine({}, audit_store=store)
    for _ in range(50):
        with pytest.raises(PermissionDenied):
            engine.check_can_start(VALIDATOR, real_model=True, line="paid")
    engine.flush_denials()
    counts = [r.data["repeats_not_recorded"] for r in _denials(store)]
    assert counts == [0, 49] and engine._denials == {}
    engine.flush_denials()  # nothing pending: nothing written
    assert len(_denials(store)) == 2


def _unlock(conn: sqlite3.Connection) -> None:
    conn.execute("ROLLBACK")
    conn.close()
