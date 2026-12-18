"""The spend `Ledger` contract (ADR 0019 rule 7, ADR 0007 section 4, ADR 0010 section 2):
what an adapter relies on: the same rules within one process for every implementation. To put
a new implementation under contract, add one entry to `REGISTRY`.

Not the same, and not tested here: only the SQLite ledger locks across processes and recovers
reservations left open by a process that is gone (owners, `flock`); those cases stay in
`tests/test_spend_ledger.py` and `tests/live/test_persistent_ledger.py`.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from magister.live import ledger as ledger_module
from magister.live.ledger import (
    BudgetExceededError,
    Ledger,
    Reservation,
    SpendLedger,
    SqliteLedgerStore,
)


class Entry(NamedTuple):
    durable: bool
    # tmp_path -> (open a ledger for (provider, cap) on one store location, close everything)
    factory: Callable[[Path], tuple[Callable[[str, Any], Ledger], Callable[[], None]]]


def _memory(_: Path) -> tuple[Callable[[str, Any], Ledger], Callable[[], None]]:
    return (lambda _provider, cap: SpendLedger(cap)), (lambda: None)


def _sqlite(tmp_path: Path) -> tuple[Callable[[str, Any], Ledger], Callable[[], None]]:
    stores: list[SqliteLedgerStore] = []

    def open_ledger(provider: str, cap: Any) -> Ledger:
        store = SqliteLedgerStore(tmp_path / "ledger.db")
        stores.append(store)
        return store.ledger(provider, cap)

    def close() -> None:
        for store in stores:
            store.close()

    return open_ledger, close


REGISTRY: dict[str, Entry] = {
    "memory": Entry(False, _memory),
    "sqlite": Entry(True, _sqlite),
}
ALL = list(REGISTRY)
DURABLE = [name for name, entry in REGISTRY.items() if entry.durable]
BAD_AMOUNTS: list[Any] = [-0.01, math.nan, math.inf, True, "1"]


@pytest.fixture(params=ALL)
def new(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Callable[[str, Any], Ledger]]:
    open_ledger, close = REGISTRY[request.param].factory(tmp_path)
    yield open_ledger
    close()


@pytest.fixture(params=DURABLE)
def durable(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[Callable[[str, Any], Ledger]]:
    open_ledger, close = REGISTRY[request.param].factory(tmp_path)
    yield open_ledger
    close()


def test_without_a_cap_nothing_is_refused(new: Callable[[str, Any], Ledger]) -> None:
    ledger = new("p", None)
    assert ledger.cap_usd is None and ledger.remaining() is None
    held = ledger.reserve_attempt(1_000_000.0)
    ledger.settle_attempt(held, 2.5)
    assert ledger.spent_usd == 2.5 and ledger.remaining() is None


def test_a_reservation_counts_against_the_cap_but_is_not_spent(
    new: Callable[[str, Any], Ledger],
) -> None:
    ledger = new("p", 1.0)
    held = ledger.reserve_attempt(0.4)
    assert held.amount_usd == 0.4
    assert ledger.spent_usd == 0.0
    assert ledger.remaining() == pytest.approx(0.6)


def test_up_to_the_cap_is_allowed_and_beyond_it_is_refused_without_reserving(
    new: Callable[[str, Any], Ledger],
) -> None:
    ledger = new("p", 1.0)
    ledger.reserve_attempt(0.75)
    with pytest.raises(BudgetExceededError, match="budget cap reached"):
        ledger.reserve_attempt(0.5)
    assert ledger.remaining() == pytest.approx(0.25)
    ledger.reserve_attempt(0.25)  # exactly the cap
    assert ledger.remaining() == pytest.approx(0.0)


def test_settle_charges_what_it_cost_and_frees_the_reservation(
    new: Callable[[str, Any], Ledger],
) -> None:
    ledger = new("p", 1.0)
    held = ledger.reserve_attempt(0.5)
    ledger.settle_attempt(held, 0.125)
    assert ledger.spent_usd == 0.125
    assert ledger.remaining() == pytest.approx(0.875)


def test_an_overrun_is_charged_in_full_and_blocks_later_reservations(
    new: Callable[[str, Any], Ledger],
) -> None:
    ledger = new("p", 1.0)
    held = ledger.reserve_attempt(0.5)
    ledger.settle_attempt(held, 1.5)
    assert ledger.spent_usd == 1.5
    remaining = ledger.remaining()
    assert remaining is not None and remaining < 0
    with pytest.raises(BudgetExceededError):
        ledger.reserve_attempt(0.01)


def test_release_charges_nothing(new: Callable[[str, Any], Ledger]) -> None:
    ledger = new("p", 1.0)
    held = ledger.reserve_attempt(0.5)
    ledger.release_attempt(held)
    assert ledger.spent_usd == 0.0
    assert ledger.remaining() == pytest.approx(1.0)


def test_a_reservation_is_settled_at_most_once(new: Callable[[str, Any], Ledger]) -> None:
    ledger = new("p", 1.0)
    held = ledger.reserve_attempt(0.5)
    ledger.settle_attempt(held, 0.25)
    ledger.settle_attempt(held, 0.25)
    ledger.release_attempt(held)
    assert ledger.spent_usd == 0.25
    assert ledger.remaining() == pytest.approx(0.75)


def test_a_reservation_settles_only_what_its_ledger_reserved(
    new: Callable[[str, Any], Ledger],
) -> None:
    """A reservation this ledger did not make (another provider's, or never issued) frees
    nothing, and what it cost is still charged: spend is never under-counted. The amount
    written on a reservation is never trusted."""
    ledger, other = new("p", 1.0), new("q", 1.0)
    held = ledger.reserve_attempt(0.5)
    theirs = other.reserve_attempt(0.5)
    ledger.settle_attempt(theirs, 0.25)
    ledger.settle_attempt(Reservation(100.0, "never-issued"), 0.125)
    ledger.release_attempt(Reservation(100.0, "never-issued-either"))  # costs nothing
    assert ledger.spent_usd == pytest.approx(0.375)
    assert ledger.remaining() == pytest.approx(0.125)  # `held` is still open
    ledger.release_attempt(Reservation(100.0, held.id))  # by id, for the amount it recorded
    assert ledger.remaining() == pytest.approx(0.625)
    assert other.remaining() == pytest.approx(0.5)  # `theirs` is untouched


def test_settled_ids_are_remembered_up_to_a_bound(
    new: Callable[[str, Any], Ledger], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repeat settle is ignored while its id is among the last SETTLED_IDS_KEPT; an older
    one is charged again (over-counting, never under-counting)."""
    monkeypatch.setattr(ledger_module, "SETTLED_IDS_KEPT", 3)
    ledger = new("p", None)
    first = ledger.reserve_attempt(1.0)
    ledger.settle_attempt(first, 0.5)
    ledger.settle_attempt(first, 0.5)  # remembered: ignored
    assert ledger.spent_usd == pytest.approx(0.5)
    for _ in range(3):
        ledger.settle_attempt(ledger.reserve_attempt(1.0), 0.0)
    ledger.settle_attempt(first, 0.5)  # forgotten: charged as a reservation never issued
    assert ledger.spent_usd == pytest.approx(1.0)


@pytest.mark.parametrize("bad", BAD_AMOUNTS, ids=repr)
def test_bad_amounts_are_refused_and_change_nothing(
    new: Callable[[str, Any], Ledger], bad: Any
) -> None:
    ledger = new("p", 1.0)
    with pytest.raises(ValueError):
        ledger.reserve_attempt(bad)
    held = ledger.reserve_attempt(0.5)
    with pytest.raises(ValueError):
        ledger.settle_attempt(held, bad)
    assert ledger.spent_usd == 0.0
    assert ledger.remaining() == pytest.approx(0.5)
    ledger.settle_attempt(held, 0.1)  # the reservation is still open after the refusal
    assert ledger.spent_usd == pytest.approx(0.1)


@pytest.mark.parametrize("bad", BAD_AMOUNTS, ids=repr)
def test_bad_caps_are_refused(new: Callable[[str, Any], Ledger], bad: Any) -> None:
    with pytest.raises(ValueError, match="provider cap"):
        new("p", bad)


def test_tiny_charges_are_not_rounded_away(new: Callable[[str, Any], Ledger]) -> None:
    ledger = new("p", None)
    for _ in range(3):
        ledger.settle_attempt(ledger.reserve_attempt(1e-9), 1e-12)
    assert ledger.spent_usd == pytest.approx(3e-12, rel=1e-9)


def test_concurrent_reservations_never_overshoot_the_cap(
    new: Callable[[str, Any], Ledger],
) -> None:
    ledger = new("p", 10.0)
    won: list[Reservation] = []
    refused: list[BaseException] = []
    lock = threading.Lock()
    start = threading.Barrier(20)

    def attempt() -> None:
        start.wait()
        try:
            held = ledger.reserve_attempt(1.0)
        except BudgetExceededError as exc:
            with lock:
                refused.append(exc)
        else:
            with lock:
                won.append(held)

    threads = [threading.Thread(target=attempt) for _ in range(20)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert (len(won), len(refused)) == (10, 10)
    assert ledger.remaining() == pytest.approx(0.0)


def test_interleaved_reserve_settle_and_release_from_threads_add_up(
    new: Callable[[str, Any], Ledger],
) -> None:
    """Every thread reserves twice, settles one, releases the other and leaves a third open:
    at the end, spent and reserved are exactly what was settled and what is still open."""
    cap, threads, rounds = 1000.0, 8, 25
    ledger = new("p", cap)
    errors: list[BaseException] = []
    start = threading.Barrier(threads)

    def work() -> None:
        try:
            start.wait()
            for _ in range(rounds):
                settled = ledger.reserve_attempt(0.25)
                released = ledger.reserve_attempt(0.5)
                ledger.settle_attempt(settled, 0.125)
                ledger.release_attempt(released)
                ledger.reserve_attempt(0.0625)  # still open at the end
        except BaseException as exc:
            errors.append(exc)

    pool = [threading.Thread(target=work) for _ in range(threads)]
    for th in pool:
        th.start()
    for th in pool:
        th.join()
    assert errors == []
    spent, still_open = threads * rounds * 0.125, threads * rounds * 0.0625
    assert ledger.spent_usd == pytest.approx(spent)
    remaining = ledger.remaining()
    assert remaining is not None
    assert cap - remaining == pytest.approx(spent + still_open)  # spent + reserved


def test_spend_survives_a_new_handle(durable: Callable[[str, Any], Ledger]) -> None:
    first = durable("p", 1.0)
    first.settle_attempt(first.reserve_attempt(0.5), 0.3)
    assert durable("p", 1.0).spent_usd == pytest.approx(0.3)


def test_open_reservations_count_across_handles(durable: Callable[[str, Any], Ledger]) -> None:
    first, second = durable("p", 1.0), durable("p", 1.0)
    first.reserve_attempt(0.75)
    with pytest.raises(BudgetExceededError):
        second.reserve_attempt(0.5)
    assert second.remaining() == pytest.approx(0.25)


def test_providers_are_kept_apart(durable: Callable[[str, Any], Ledger]) -> None:
    a, b = durable("a", 1.0), durable("b", 1.0)
    a.settle_attempt(a.reserve_attempt(0.9), 0.9)
    b.reserve_attempt(1.0)
    assert a.spent_usd == pytest.approx(0.9)
    assert b.spent_usd == 0.0
