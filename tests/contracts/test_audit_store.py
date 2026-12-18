"""Contract of the `AuditStore` Protocol, run against every implementation (ADR 0019, rule 7).

An implementation is swappable only if it passes all of this. The suite is about the store:
chain verification itself (`verify_records`) has its own tests in `tests/test_audit.py`.
"""

from __future__ import annotations

import dataclasses
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from magister import AuditLog, SimClock, verify_records
from magister.audit import AuditRecord, AuditStore
from magister.errors import AuditIntegrityError

from .backends import ALL, DURABLE, SEQUENCE, Backend, build

KEY = b"contract-test-key-0123456789abcdef"


@pytest.fixture(params=ALL)
def backend(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Backend]:
    b = build(request.param, tmp_path)
    yield b
    b.close_all()


@pytest.fixture(params=DURABLE)
def durable(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Backend]:
    b = build(request.param, tmp_path)
    yield b
    b.close_all()


def chain(store: AuditStore, run_id: str, n: int = 3) -> AuditLog:
    log = AuditLog(run_id, store, clock=SimClock(), key=KEY)
    log.append("run.started", "bob", line="toy")
    for i in range(1, n):
        log.append("station.finished", "agent:a", station="a", attempt=i)
    return log


def forged(store: AuditStore, run_id: str, seq: int) -> AuditRecord:
    """A well-formed record with the given seq (its hash and links are not the point here)."""
    base = store.records(run_id)[0]
    return dataclasses.replace(base, seq=seq)


# ---------------------------------------------------------------- every implementation


def test_an_empty_store_has_no_runs_and_no_records(backend: Backend) -> None:
    store = backend.open()
    assert store.run_ids() == []
    assert store.records("missing") == []


def test_records_come_back_exactly_as_appended(backend: Backend) -> None:
    store = backend.open()
    log = AuditLog("r1", store, clock=SimClock(), key=KEY)
    written = [
        log.append("run.started", "bob", line="toy", note="àèìòù / 漢字 / 🙂"),
        log.append(
            "llm.call",
            "agent:a",
            cost_usd=0.1,
            tiny=1e-12,
            big=123456789.125,
            flags=[True, False, None],
            nested={"z": {"y": []}, "a": ""},
        ),
        log.append("note", "anna", text="x" * (1 << 20)),  # 1 MiB
        log.append("run.completed", "magister", status="completed"),
    ]
    stored = store.records("r1")
    assert stored == written
    assert verify_records(stored, key=KEY, expect_head=log.head, require_sealed=True) == log.head


def test_runs_are_kept_apart_and_listed_once_in_code_point_order(backend: Backend) -> None:
    store = backend.open()
    ids = ["run-9", "run-10", "B", "a", "é", "Z_1"]
    logs = {i: AuditLog(i, store, clock=SimClock(), key=KEY) for i in ids}
    for i in ids:
        logs[i].append("run.started", "bob", run=i)
    for i in reversed(ids):  # interleaved appends
        logs[i].append("station.started", "agent:a", run=i)
    assert store.run_ids() == sorted(ids)
    for i in ids:
        recs = store.records(i)
        assert [r.seq for r in recs] == [0, 1]
        assert all(r.run_id == i and r.data["run"] == i for r in recs)
        verify_records(recs, key=KEY, expect_head=logs[i].head)


@pytest.mark.parametrize(
    "bad_seq", [0, 1, 3, 7, -1], ids=["duplicate-first", "duplicate-last", "gap", "far", "negative"]
)
def test_an_append_out_of_sequence_is_refused_and_changes_nothing(
    backend: Backend, bad_seq: int
) -> None:
    store = backend.open()
    log = chain(store, "r1", n=2)  # seq 0 and 1; the next is 2
    before = store.records("r1")
    with pytest.raises(AuditIntegrityError, match=SEQUENCE):
        store.append(forged(store, "r1", bad_seq))
    assert store.records("r1") == before
    log.append("station.finished", "agent:a", station="b")  # the store is still usable
    assert [r.seq for r in store.records("r1")] == [0, 1, 2]


def test_a_new_run_must_start_at_seq_zero(backend: Backend) -> None:
    store = backend.open()
    chain(store, "r1", n=1)
    stray = dataclasses.replace(store.records("r1")[0], run_id="r2", seq=1)
    with pytest.raises(AuditIntegrityError, match=SEQUENCE):
        store.append(stray)
    assert store.run_ids() == ["r1"]


def test_records_returns_a_copy(backend: Backend) -> None:
    store = backend.open()
    chain(store, "r1", n=2)
    got = store.records("r1")
    got.clear()
    assert len(store.records("r1")) == 2


def test_concurrent_appends_to_different_runs_through_one_handle(backend: Backend) -> None:
    store = backend.open()
    errors: list[BaseException] = []

    def work(run_id: str) -> None:
        try:
            chain(store, run_id, n=40)
        except BaseException as exc:  # collected and asserted below
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(f"r{i}",)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert store.run_ids() == ["r0", "r1", "r2", "r3"]
    for run_id in store.run_ids():
        recs = store.records(run_id)
        assert len(recs) == 40
        verify_records(recs, key=KEY)


def test_handles_racing_for_the_same_seq_keep_one_chain(backend: Backend) -> None:
    """Two handles (two connections for durable stores) append seq 0 of the same run at the
    same moment, many times: exactly one wins each time, the other gets AuditIntegrityError
    (from the sequence guard or from the primary key, whichever the race hits)."""
    for round_ in range(12):
        run_id = f"race-{round_}"
        handles = [backend.open(), backend.open()]
        logs = [AuditLog(run_id, h, clock=SimClock(), key=KEY) for h in handles]  # both at seq 0
        barrier = threading.Barrier(2)
        outcomes: list[str] = []
        unexpected: list[BaseException] = []

        def go(
            i: int,
            logs: list[AuditLog] = logs,
            outcomes: list[str] = outcomes,
            unexpected: list[BaseException] = unexpected,
            barrier: threading.Barrier = barrier,
        ) -> None:
            barrier.wait()
            try:
                logs[i].append("run.started", "bob", by=i)
                outcomes.append("won")
            except AuditIntegrityError as exc:
                outcomes.append("refused" if SEQUENCE in str(exc) else f"other: {exc}")
            except BaseException as exc:
                unexpected.append(exc)

        threads = [threading.Thread(target=go, args=(i,)) for i in (0, 1)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert unexpected == []
        assert sorted(outcomes) == ["refused", "won"]
        recs = handles[0].records(run_id)
        assert len(recs) == 1 and recs == handles[1].records(run_id)
        verify_records(recs, key=KEY)


def test_text_that_is_not_unicode_fails_closed_before_the_store(backend: Backend) -> None:
    """A lone surrogate cannot be hashed (canonical JSON is UTF-8), so nothing reaches any
    store; Postgres and SQLite would refuse it too."""
    store = backend.open()
    log = chain(store, "r1", n=1)
    with pytest.raises(UnicodeEncodeError):
        log.append("note", "anna", text=chr(0xD800))
    assert [r.seq for r in store.records("r1")] == [0]


# ---------------------------------------------------------------- durable implementations


def test_records_survive_a_new_handle(durable: Backend) -> None:
    first = durable.open()
    log = chain(first, "r1")
    second = durable.open()
    assert second.records("r1") == first.records("r1")
    assert verify_records(second.records("r1"), key=KEY, expect_head=log.head) == log.head
    # a chain continued through the second handle is seen through the first
    AuditLog("r1", second, clock=SimClock(), key=KEY).append("run.ended", "magister")
    assert [r.type for r in first.records("r1")][-1] == "run.ended"


def test_two_handles_cannot_fork_a_chain(durable: Backend) -> None:
    """Two processes that both believe they hold run r1: only one record per seq is kept."""
    one, two = durable.open(), durable.open()
    log_one = AuditLog("r1", one, clock=SimClock(), key=KEY)
    log_two = AuditLog("r1", two, clock=SimClock(), key=KEY)  # both start at seq 0
    log_one.append("run.started", "bob", by="one")
    with pytest.raises(AuditIntegrityError, match=SEQUENCE):
        log_two.append("run.started", "bob", by="two")
    recs = one.records("r1")
    assert [r.data["by"] for r in recs] == ["one"]
    assert verify_records(recs, key=KEY, expect_head=log_one.head) == log_one.head


def test_the_backend_refuses_rewrites(durable: Backend) -> None:
    store = durable.open()
    chain(store, "r1")
    before = store.records("r1")
    assert durable.tampering, "a durable backend must declare the raw rewrites it refuses"
    for what, message, attempt in durable.tampering:
        with pytest.raises(durable.backend_error, match=message):
            attempt("r1")
        assert store.records("r1") == before, what


def test_threads_appending_through_one_log_give_one_gapless_verifying_chain(
    backend: Backend,
) -> None:
    """ADR 0016: the branches of a parallel step append to one run's chain at once."""
    store = backend.open()
    log = AuditLog("par", store, clock=SimClock(), key=KEY)
    log.append("run.started", "bob", line="toy")
    start = threading.Barrier(6)

    def branch(i: int) -> None:
        start.wait(timeout=10)
        for n in range(10):
            log.append("llm.call", f"agent:b{i}", station=f"b{i}", n=n)

    threads = [threading.Thread(target=branch, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    records = store.records("par")
    assert [r.seq for r in records] == list(range(61))
    assert verify_records(records, key=KEY, expect_head=log.head) == log.head
    for i in range(6):  # each branch's records keep their own order
        mine = [r.data["n"] for r in records if r.data.get("station") == f"b{i}"]
        assert mine == list(range(10))
