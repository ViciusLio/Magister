"""ADR 0010 section 2: the persistent per-provider spend ledger. No httpx needed."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

import magister.live.ledger as ledger_module
from magister import AuditLog, SqliteAuditStore, verify_records
from magister.live.ledger import (
    BudgetExceededError,
    Reservation,
    SpendLedger,
    SqliteLedgerStore,
)

needs_fcntl = pytest.mark.skipif(
    getattr(ledger_module, "fcntl", None) is None,
    reason="crash recovery needs POSIX advisory locks (fcntl); on Windows open reservations "
    "stay counted instead (see test_without_fcntl_*)",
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


@needs_fcntl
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
    """If a reservation was recovered (charged its worst case) and its attempt settles after
    all, only what exceeds the worst case is added, and a release refunds nothing. The ledger
    may over-count, never under-count."""
    first = SqliteLedgerStore(db)
    ledger = first.ledger("groq", 10.0)
    a, b, c = (ledger.reserve_attempt(0.5) for _ in range(3))
    # as a recovery would do, had this owner been found gone
    conn = sqlite3.connect(db, isolation_level=None)
    conn.execute("UPDATE spend_reservations SET state = 'recovered'")
    conn.execute("INSERT INTO spend_ledger VALUES ('groq', 1.5)")
    conn.close()
    ledger.settle_attempt(a, 0.2)  # cheaper than the worst case: no refund
    ledger.settle_attempt(b, 0.8)  # dearer: the 0.3 over the worst case is added
    ledger.release_attempt(c)  # nothing sent after all: no refund
    assert first.spent("groq") == pytest.approx(1.8)
    assert first.reserved("groq") == 0
    first.close()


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
    assert tables == {"audit", "spend_ledger", "spend_reservations", "spend_settled"}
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
    assert r.amount_usd == pytest.approx(0.4) and r.id  # settled by id (contract suite)
    ledger.settle_attempt(r, 0.1)
    ledger.release_attempt(ledger.reserve_attempt(0.5))
    assert ledger.spent_usd == pytest.approx(0.1) and ledger.remaining() == pytest.approx(0.9)


# ------------------------------------------------- review 2026-12-04 (items 2 and 7)
_CRASH = """
import sys
sys.path.insert(0, {src!r})
from magister.live.ledger import SqliteLedgerStore
SqliteLedgerStore({db!r}).ledger("groq", 10.0).reserve_attempt(0.25)
import os; os._exit(0)  # dies mid-call: no settle, no close
"""


def _crash_in_a_child(db: Path) -> None:
    import subprocess
    import sys

    src = str(Path(__file__).resolve().parents[1] / "src")
    code = _CRASH.format(src=src, db=str(db))
    subprocess.run([sys.executable, "-c", code], check=True)  # noqa: S603


@needs_fcntl
def test_r2_only_owners_that_are_gone_are_recovered(db: Path) -> None:
    alive = SqliteLedgerStore(db)
    held = alive.ledger("groq", 1.0).reserve_attempt(0.3)  # in flight in a live process
    _crash_in_a_child(db)  # another process died holding 0.25
    opened = SqliteLedgerStore(db)
    assert [(r.provider, r.count, r.amount_usd) for r in opened.recovered] == [("groq", 1, 0.25)]
    assert opened.spent("groq") == pytest.approx(0.25)
    assert opened.reserved("groq") == pytest.approx(0.3)  # the live owner's: untouched
    alive.ledger("groq", 1.0).settle_attempt(held, 0.1)
    assert opened.spent("groq") == pytest.approx(0.35)  # charged once, at its real cost
    opened.close()
    alive.close()


@needs_fcntl
def test_r2_a_read_only_store_never_recovers_or_reserves(db: Path) -> None:
    _crash_in_a_child(db)
    viewer = SqliteLedgerStore(db, read_only=True)
    assert viewer.recovered == [] and viewer.spent("groq") == 0
    assert viewer.reserved("groq") == pytest.approx(0.25)  # still open, still counted
    with pytest.raises(ValueError, match="read-only"):
        viewer.ledger("groq", 1.0).reserve_attempt(0.1)
    viewer.close()
    writer = SqliteLedgerStore(db)  # a writer recovers it
    assert writer.spent("groq") == pytest.approx(0.25)
    writer.close()


def test_r7_settle_matches_id_and_provider_and_never_twice(db: Path) -> None:
    store = SqliteLedgerStore(db)
    x, y = store.ledger("x", 1.0), store.ledger("y", 1.0)
    r = x.reserve_attempt(0.5)
    # the wrong provider: x stays reserved, and what was spent is charged where it was
    # reported (never under-counted; review of PR #43)
    y.settle_attempt(r, 0.01)
    assert store.spent("y") == pytest.approx(0.01) and store.reserved("x") == pytest.approx(0.5)
    y.settle_attempt(Reservation(0.1, "nope"), 0.2)  # an id never issued: charged too
    assert store.spent("y") == pytest.approx(0.21)
    x.settle_attempt(r, 0.2)
    x.settle_attempt(r, 0.2)  # twice: charged once
    x.release_attempt(r)
    assert store.spent("x") == pytest.approx(0.2) and store.reserved("x") == 0
    store.close()


@needs_fcntl
def test_r7_recovered_rows_are_purged(db: Path) -> None:
    for _ in range(5):
        _crash_in_a_child(db)
        SqliteLedgerStore(db).close()  # recovers the child's reservation, then purges it
    conn = sqlite3.connect(db, isolation_level=None)
    assert conn.execute("SELECT count(*) FROM spend_reservations").fetchone()[0] == 0
    # rows marked 'recovered' (allowed a late settle) are purged once old
    conn.execute(
        "INSERT INTO spend_reservations VALUES "
        "('old', 'groq', 0.5, 'x', 'recovered', '2000-01-01T00:00:00+00:00')"
    )
    conn.close()
    store = SqliteLedgerStore(db)
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT count(*) FROM spend_reservations").fetchone()[0] == 0
    conn.close()
    assert store.spent("groq") == pytest.approx(1.25)  # charged once each, kept
    assert len(list((db.parent / (db.name + ".owners")).iterdir())) == 1  # this owner only
    store.close()
    assert list((db.parent / (db.name + ".owners")).iterdir()) == []


def test_r7_tiny_charges_are_not_rounded_away(db: Path) -> None:
    store = SqliteLedgerStore(db)
    ledger = store.ledger("p", 1.0)
    memory = SpendLedger(1.0)
    for _ in range(1000):
        ledger.settle_attempt(ledger.reserve_attempt(4e-9), 4e-9)
        memory.settle_attempt(memory.reserve_attempt(4e-9), 4e-9)
    assert ledger.spent_usd == pytest.approx(4e-6, rel=1e-9)
    assert memory.spent_usd == pytest.approx(4e-6, rel=1e-9)
    store.close()


@pytest.mark.parametrize("cap", [float("nan"), float("inf"), -1.0, "1.0", True])
def test_r7_the_ledgers_refuse_invalid_caps(db: Path, cap: object) -> None:
    store = SqliteLedgerStore(db)
    with pytest.raises(ValueError, match="cap"):
        store.ledger("p", cap)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="cap"):
        SpendLedger(cap)  # type: ignore[arg-type]
    store.close()


@pytest.mark.parametrize("amount", [True, "0.2", None, -0.1])
def test_r7_amounts_must_be_numbers(db: Path, amount: object) -> None:
    store = SqliteLedgerStore(db)
    with pytest.raises(ValueError):
        store.ledger("p", 1.0).reserve_attempt(amount)  # type: ignore[arg-type]
    store.close()


def test_r7_a_renamed_provider_is_reported(db: Path, caplog: pytest.LogCaptureFixture) -> None:
    from magister.live import ModelRegistry
    from magister.live.config import ModelsConfig

    store = SqliteLedgerStore(db)
    store.ledger("oldname", 1.0).settle_attempt(
        store.ledger("oldname", 1.0).reserve_attempt(0.1), 0.1
    )
    store.close()
    config = ModelsConfig.model_validate({"providers": {"groq": {}}})
    with caplog.at_level("WARNING", logger="magister.live"):
        registry = ModelRegistry(config, {}, ledger=db)
    assert "provider oldname has recorded spend but is not in the models config" in caplog.text
    registry.close()


# ------------------------------------- hosts without fcntl (Windows): never under-count
@pytest.fixture
def no_fcntl(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger_module, "fcntl", None)


def test_without_fcntl_a_reservation_left_open_stays_counted(db: Path, no_fcntl: None) -> None:
    """No owner locks, so nothing can prove an owner is gone: nothing is recovered, and the
    open reservation keeps counting against the cap (over-counting, never under-counting)."""
    crashed = SqliteLedgerStore(db)
    crashed.ledger("groq", 1.0).reserve_attempt(0.25)  # the process dies mid-call
    crashed.close()
    reopened = SqliteLedgerStore(db)
    assert reopened.recovered == []
    assert reopened.spent("groq") == 0
    assert reopened.reserved("groq") == pytest.approx(0.25)  # still open, still counted
    ledger = reopened.ledger("groq", 1.0)
    assert ledger.remaining() == pytest.approx(0.75)  # spent + reserved is what the cap sees
    ledger.reserve_attempt(0.7)  # 0.25 + 0.7 fits
    with pytest.raises(BudgetExceededError):
        ledger.reserve_attempt(0.1)  # 0.25 + 0.7 + 0.1 does not: the open one still counts
    reopened.close()


def test_without_fcntl_no_reservation_is_ever_dropped_by_a_later_writer(
    db: Path, no_fcntl: None
) -> None:
    first = SqliteLedgerStore(db)
    held = first.ledger("groq", 1.0).reserve_attempt(0.3)
    second = SqliteLedgerStore(db)  # a second writer must not treat the first as gone
    assert second.recovered == []
    assert second.reserved("groq") == pytest.approx(0.3)
    first.ledger("groq", 1.0).settle_attempt(held, 0.1)  # the live owner settles normally
    assert second.spent("groq") == pytest.approx(0.1) and second.reserved("groq") == 0
    second.close()
    first.close()
