"""The `RunStateStore` contract (ADR 0019 rule 7, ADR 0013): every implementation passes the
same cases. To put a new implementation under contract, add one entry to `REGISTRY`.

The store keeps opaque documents: integrity (the MAC, the chain cross-checks) is checked above
it, by restore (`tests/test_run_state.py`), not here.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import NamedTuple

import pytest

from magister.state import MemoryRunStateStore, RunStateStore, SqliteRunStateStore


class Entry(NamedTuple):
    durable: bool
    # tmp_path -> a function opening a new handle on one store location
    factory: Callable[[Path], Callable[[], RunStateStore]]


def _memory(_: Path) -> Callable[[], RunStateStore]:
    store = MemoryRunStateStore()
    return lambda: store  # one process: every "handle" is the same object


def _sqlite(tmp_path: Path) -> Callable[[], RunStateStore]:
    path = tmp_path / "state.db"
    return lambda: SqliteRunStateStore(path)


REGISTRY: dict[str, Entry] = {
    "memory": Entry(False, _memory),
    "sqlite": Entry(True, _sqlite),
}
ALL = list(REGISTRY)
DURABLE = [name for name, entry in REGISTRY.items() if entry.durable]


class Handles:
    def __init__(self, opener: Callable[[], RunStateStore]) -> None:
        self._opener = opener
        self._opened: list[RunStateStore] = []

    def open(self) -> RunStateStore:
        store = self._opener()
        self._opened.append(store)
        return store

    def close_all(self) -> None:
        for store in self._opened:
            close = getattr(store, "close", None)
            if callable(close):
                close()


@pytest.fixture(params=ALL)
def handles(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Handles]:
    h = Handles(REGISTRY[request.param].factory(tmp_path))
    yield h
    h.close_all()


@pytest.fixture(params=DURABLE)
def durable(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Handles]:
    h = Handles(REGISTRY[request.param].factory(tmp_path))
    yield h
    h.close_all()


def test_an_empty_store_has_no_runs_and_no_values(handles: Handles) -> None:
    store = handles.open()
    assert store.items() == []
    assert store.get_value("global_andon") is None


def test_documents_come_back_exactly_and_in_code_point_order(handles: Handles) -> None:
    store = handles.open()
    docs = {
        "run-b": '{"k":"v"}',
        "run-a": "",
        "Run-z": "x" * 100_000,
        "run-é": '{"name":"café ☃"}',
    }
    for run_id, blob in docs.items():
        store.put(run_id, blob)
    assert store.items() == sorted(docs.items())
    assert [k for k, _ in store.items()] == ["Run-z", "run-a", "run-b", "run-é"]


def test_put_replaces_the_document_of_a_run(handles: Handles) -> None:
    store = handles.open()
    store.put("r", "one")
    store.put("r", "two")
    assert store.items() == [("r", "two")]


def test_remove_drops_one_run_and_ignores_an_unknown_one(handles: Handles) -> None:
    store = handles.open()
    store.put("a", "1")
    store.put("b", "2")
    store.remove("a")
    store.remove("never-there")
    assert store.items() == [("b", "2")]


def test_values_and_runs_are_separate_namespaces(handles: Handles) -> None:
    store = handles.open()
    store.set_value("x", "value")
    store.put("y", "doc")
    assert store.items() == [("y", "doc")]
    assert store.get_value("y") is None
    store.remove("x")
    assert store.get_value("x") == "value"


def test_set_value_replaces(handles: Handles) -> None:
    store = handles.open()
    store.set_value("global_andon", "pulled")
    store.set_value("global_andon", "")
    assert store.get_value("global_andon") == ""


def test_items_returns_a_copy(handles: Handles) -> None:
    store = handles.open()
    store.put("a", "1")
    listed = store.items()
    listed.append(("b", "2"))
    assert store.items() == [("a", "1")]


def test_concurrent_puts_through_one_handle_are_all_kept(handles: Handles) -> None:
    store = handles.open()
    errors: list[BaseException] = []

    def worker(t: int) -> None:
        try:
            for i in range(25):
                store.put(f"t{t}-{i:02d}", f"doc {t} {i}")
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert errors == []
    assert len(store.items()) == 8 * 25


def test_documents_and_values_survive_a_new_handle(durable: Handles) -> None:
    first = durable.open()
    first.put("a", "1")
    first.put("b", "2")
    first.remove("a")
    first.set_value("global_andon", "pulled")
    second = durable.open()
    assert second.items() == [("b", "2")]
    assert second.get_value("global_andon") == "pulled"


def test_the_last_write_from_any_handle_wins(durable: Handles) -> None:
    first, second = durable.open(), durable.open()
    first.put("r", "from first")
    second.put("r", "from second")
    assert first.items() == [("r", "from second")]
    second.remove("r")
    assert first.items() == []
