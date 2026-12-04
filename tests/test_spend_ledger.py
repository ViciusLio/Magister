"""ADR 0010 section 2: the persistent per-provider spend ledger. No httpx needed."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from magister import AuditLog, SqliteAuditStore, verify_records
from magister.live.ledger import (
    BudgetExceededError,
    Reservation,
    SpendLedger,
    SqliteLedgerStore,
)


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "magister.db"


def test_reserve_settle_release_and_cap(db: Path) -> None:
    store = SqliteLedgerStore(db)
    ledger = store.ledger("groq", 1.0)
    first = ledger.reserve_attempt(0.6)
    with pytest.raises(BudgetExceededError, match="budget cap reached"):
        ledger.reserve_attempt(0.5)  # 0.6 reserved + 0.5 > 1.0, although nothing is spent yet
    ledger.settle_attempt(first, 0.3)
    assert ledger.remaining() == pytest.approx(0.7)
    second = ledger.reserve_attempt(0.7)
    ledger.release_attempt(second)
    assert ledger.spent_usd == pytest.approx(0.3)
    assert ledger.remaining() == pytest.approx(0.7)
    assert store.ledger("other", None).remaining() is None  # no cap: no limit, still recorded
    store.close()


def test_usage_above_the_reservation_is_charged_in_full(db: Path) -> None:
    store = SqliteLedgerStore(db)
    ledger = store.ledger("groq", 1.0)
    ledger.settle_attempt(ledger.reserve_attempt(0.1), 1.5)  # the provider reported more
    assert ledger.spent_usd == pytest.approx(1.5)
    with pytest.raises(BudgetExceededError):
        ledger.reserve_attempt(0.0001)  # an overrun blocks every later reservation
    store.close()


def test_spend_persists_across_restarts(db: Path) -> None:
    store = SqliteLedgerStore(db)
    ledger = store.ledger("groq", 1.0)
    ledger.settle_attempt(ledger.reserve_attempt(0.5), 0.4)
    store.close()
    again = SqliteLedgerStore(db)
    assert again.recovered == []
    ledger = again.ledger("groq", 1.0)
    assert ledger.spent_usd == pytest.approx(0.4)
    with pytest.raises(BudgetExceededError):
        ledger.reserve_attempt(0.61)
    again.close()


def test_a_reservation_open_at_a_crash_is_charged_as_worst_case(
    db: Path, caplog: pytest.LogCaptureFixture
) -> None:
    crashed = SqliteLedgerStore(db)
    crashed.ledger("groq", 1.0).reserve_attempt(0.25)  # the process dies mid-call
    crashed.ledger("mistral", None).reserve_attempt(0.1)
    crashed.close()
    with caplog.at_level("WARNING", logger="magister.live"):
        recovered = SqliteLedgerStore(db)
    assert [(r.provider, r.count, r.amount_usd) for r in recovered.recovered] == [
        ("groq", 1, 0.25),
        ("mistral", 1, 0.1),
    ]
    assert "charged as worst case" in caplog.text
    assert recovered.ledger("groq", 1.0).spent_usd == pytest.approx(0.25)
    assert recovered.ledger("groq", 1.0).remaining() == pytest.approx(0.75)
    recovered.close()
    third = SqliteLedgerStore(db)  # charged once, not at every restart
    assert third.recovered == [] and third.spent("groq") == pytest.approx(0.25)
    third.close()


def test_a_late_settle_of_a_recovered_reservation_never_counts_twice(db: Path) -> None:
    """A second process opening the same file recovers the first one's open reservation; when
    the first one settles it afterwards, only what exceeds the worst case is added, and a
    release refunds nothing. The ledger may over-count, never under-count."""
    first = SqliteLedgerStore(db)
    ledger = first.ledger("groq", 10.0)
    a = ledger.reserve_attempt(0.5)
    b = ledger.reserve_attempt(0.5)
    c = ledger.reserve_attempt(0.5)
    second = SqliteLedgerStore(db)
    assert second.spent("groq") == pytest.approx(1.5)
    ledger.settle_attempt(a, 0.2)  # cheaper than the worst case: no refund
    ledger.settle_attempt(b, 0.8)  # dearer: the 0.3 over the worst case is added
    ledger.release_attempt(c)  # nothing sent after all: no refund
    assert second.spent("groq") == pytest.approx(1.8)
    assert second.reserved("groq") == 0
    first.close()
    second.close()


def test_reservations_are_atomic_across_threads_and_connections(db: Path) -> None:
    stores = [SqliteLedgerStore(db) for _ in range(2)]
    ledgers = [s.ledger("groq", 1.0) for s in stores]
    granted: list[Reservation] = []
    refused: list[Exception] = []
    lock = threading.Lock()
    barrier = threading.Barrier(20)

    def worker(i: int) -> None:
        barrier.wait()
        try:
            r = ledgers[i % 2].reserve_attempt(0.1)
        except BudgetExceededError as exc:
            with lock:
                refused.append(exc)
            return
        with lock:
            granted.append(r)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(granted) == 10 and len(refused) == 10  # never more than the cap
    assert stores[0].reserved("groq") == pytest.approx(1.0)
    for s in stores:
        s.close()


def test_the_ledger_tables_are_not_the_audit_tables(db: Path) -> None:
    audit = SqliteAuditStore(db)
    log = AuditLog("run-1", audit, key=b"k" * 32)
    log.append("run.started", "anna", line="x")
    ledger_store = SqliteLedgerStore(db)
    ledger = ledger_store.ledger("groq", 1.0)
    ledger.settle_attempt(ledger.reserve_attempt(0.2), 0.1)
    log.append("run.ended", "magister", status="completed")
    verify_records(audit.records("run-1"), key=b"k" * 32, require_sealed=True)
    assert audit.run_ids() == ["run-1"]
    conn = sqlite3.connect(db)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables == {"audit", "spend_ledger", "spend_reservations"}
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):  # audit triggers intact
        conn.execute("DELETE FROM audit")
    conn.close()
    ledger_store.close()
    audit.close()


def test_amounts_must_be_finite(db: Path) -> None:
    store = SqliteLedgerStore(db)
    with pytest.raises(ValueError, match="finite"):
        store.ledger("groq", 1.0).reserve_attempt(float("nan"))
    store.close()
    with pytest.raises(ValueError, match="finite"):
        SpendLedger(1.0).reserve_attempt(float("inf"))


def test_the_in_memory_ledger_keeps_its_float_api_and_the_attempt_api() -> None:
    ledger = SpendLedger(1.0)
    r = ledger.reserve_attempt(0.4)
    assert r.amount_usd == pytest.approx(0.4) and r.id == ""
    ledger.settle_attempt(r, 0.1)
    ledger.release_attempt(ledger.reserve_attempt(0.5))
    assert ledger.spent_usd == pytest.approx(0.1) and ledger.remaining() == pytest.approx(0.9)
