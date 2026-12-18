"""Per-provider spend ledgers (ADR 0007 section 4, ADR 0010 section 2). No httpx needed.

Every attempt of a model call **reserves** its worst case before it is sent and **settles** it
afterwards (what it cost) or **releases** it (nothing was sent or processed). A reservation
that would take spent + reserved above the provider's cap is refused.

- `SpendLedger`: in memory, per process (the default for the CLI and the demo).
- `SqliteLedgerStore` / `SqliteSpendLedger`: persistent, in an SQLite file (the Control Room's
  database, or `--ledger PATH`). Two tables of their own, never the audit tables. Every
  operation is one `BEGIN IMMEDIATE` transaction, so reservations are atomic across threads and
  processes.

Crash recovery (review 2026-12-04): each writing store holds an exclusive advisory lock
(`flock`) on a file of its own next to the database (`<db>.owners/<owner>.lock`) for as long as
it is open; the kernel drops the lock when the process dies. When a store is opened for
writing, reservations whose owner's lock can be taken (the owner is gone) are charged as their
worst case. Reservations of owners that are still alive are never touched, and a read-only
store (`read_only=True`, e.g. `magister models list --ledger`) never recovers anything. Where
`flock` is not available (not POSIX), nothing is recovered automatically: open reservations
keep counting against the cap (over-counting, never under-counting).
"""

from __future__ import annotations

import contextlib
import logging
import math
import sqlite3
import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import IO, Protocol

from ..errors import ModelBudgetExceeded, ModelCallError

try:  # POSIX only
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

log = logging.getLogger("magister.live")
TOMBSTONE_DAYS = 2  # rows marked 'recovered' (late settle allowed) are purged after this


class ProviderError(ModelCallError):
    """A provider call failed. The message is redacted and short; it never holds the key."""


class BudgetExceededError(ProviderError, ModelBudgetExceeded):
    """The provider's own budget cap (`budget_usd` in the models config) would be exceeded."""


# How many settled reservation ids a ledger remembers, so that a repeat settle is ignored.
# Older ids fall out: a repeat settle of one of those charges again (over-counting, never
# under-counting).
SETTLED_IDS_KEPT = 10_000


@dataclass(frozen=True)
class Reservation:
    """One attempt's reserved worst case. Ledgers settle it by `id`, once, using the amount
    they recorded: the amount written here is never trusted.

    Settling (the same rules per process in every ledger, see the contract suite):
    - a reservation this ledger made: its recorded amount is freed and `actual` is charged;
    - a repeat settle of an id this ledger settled (among the last `SETTLED_IDS_KEPT`):
      ignored;
    - any other id (never issued here, another provider's, made up): `actual` is charged and
      nothing is freed, so spend is never under-counted."""

    amount_usd: float
    id: str = ""


class Ledger(Protocol):
    """What an adapter needs from a ledger."""

    cap_usd: float | None

    @property
    def spent_usd(self) -> float: ...

    def reserve_attempt(self, usd: float) -> Reservation: ...

    def settle_attempt(self, reservation: Reservation, actual_usd: float) -> None: ...

    def release_attempt(self, reservation: Reservation) -> None: ...

    def remaining(self) -> float | None: ...


def _amount(usd: object) -> float:
    """A finite, non-negative number of USD (not a bool, not a string)."""
    if isinstance(usd, bool) or not isinstance(usd, (int, float)):
        raise ValueError("a ledger amount must be a number of USD")
    value = float(usd)
    if not math.isfinite(value):
        raise ValueError("a ledger amount must be a finite number")
    if value < 0:
        raise ValueError("a ledger amount cannot be negative")
    return value


def _cap(cap: object) -> float | None:
    """A provider cap: None (no cap) or a finite, non-negative number of USD."""
    if cap is None:
        return None
    try:
        return _amount(cap)
    except ValueError:
        raise ValueError("a provider cap must be a finite, non-negative number of USD") from None


def _log_unmatched(repeat: bool, actual: float) -> None:
    if repeat:
        log.warning("spend ledger: repeat settle of a reservation already settled; ignored")
    else:
        log.warning(
            "spend ledger: settle of a reservation this ledger did not make; charged its "
            "actual cost $%.6f, nothing freed",
            actual,
        )


def _refused(usd: float, left: float, cap: float) -> BudgetExceededError:
    return BudgetExceededError(
        f"budget cap reached (next attempt up to ${usd:.6f}, ${max(left, 0.0):.6f} left of "
        f"${cap:.4f})"
    )


class SpendLedger:
    """What one provider has spent (and has reserved for calls in flight) in this process,
    against its optional cap. Reservations are atomic: concurrent calls cannot overshoot."""

    def __init__(self, cap_usd: float | None) -> None:
        self.cap_usd = _cap(cap_usd)
        self._spent = 0.0
        self._reserved = 0.0
        self._open: dict[str, float] = {}  # reservation id -> amount, for the attempt API
        self._settled: OrderedDict[str, None] = OrderedDict()  # bounded: SETTLED_IDS_KEPT
        self._lock = threading.Lock()

    @property
    def spent_usd(self) -> float:
        with self._lock:
            return self._spent

    def reserve(self, usd: float) -> float:
        """Reserve `usd` or raise BudgetExceededError. Returns the amount reserved."""
        usd = _amount(usd)
        with self._lock:
            if self.cap_usd is not None and self._spent + self._reserved + usd > self.cap_usd:
                raise _refused(usd, self.cap_usd - self._spent - self._reserved, self.cap_usd)
            self._reserved += usd
        return usd

    def settle(self, reserved: float, actual: float) -> None:
        """The attempt is over: drop its reservation and charge what it cost (never less than
        that, even beyond the cap: an overrun then blocks every later reservation). Amounts
        are kept at full float precision: tiny charges are never rounded away."""
        reserved, actual = _amount(reserved), _amount(actual)
        with self._lock:
            self._reserved = max(self._reserved - reserved, 0.0)
            self._spent += actual

    def release(self, reserved: float) -> None:
        """Nothing was sent (or nothing processed): drop the reservation, charge nothing."""
        self.settle(reserved, 0.0)

    def charge(self, usd: float) -> None:
        self.settle(0.0, usd)

    def remaining(self) -> float | None:
        if self.cap_usd is None:
            return None
        with self._lock:
            return self.cap_usd - self._spent - self._reserved

    # The attempt-level interface shared with the persistent ledger: the same settle rules
    # (see `Reservation`) within one process. What only SqliteSpendLedger does: it locks
    # across processes (BEGIN IMMEDIATE) and charges, as their worst case, reservations left
    # open by a process that is gone (recovery).
    def reserve_attempt(self, usd: float) -> Reservation:
        rid = uuid.uuid4().hex
        amount = _amount(usd)
        with self._lock:
            if self.cap_usd is not None and self._spent + self._reserved + amount > self.cap_usd:
                raise _refused(amount, self.cap_usd - self._spent - self._reserved, self.cap_usd)
            self._reserved += amount
            self._open[rid] = amount
        return Reservation(amount, rid)

    def settle_attempt(self, reservation: Reservation, actual_usd: float) -> None:
        actual = _amount(actual_usd)
        with self._lock:
            amount = self._open.pop(reservation.id, None)
            if amount is not None:
                self._reserved = max(self._reserved - amount, 0.0)
                self._spent += actual
                self._settled[reservation.id] = None
                if len(self._settled) > SETTLED_IDS_KEPT:
                    self._settled.popitem(last=False)
                return
            repeat = reservation.id in self._settled
            if not repeat:
                self._spent += actual
        _log_unmatched(repeat, actual)

    def release_attempt(self, reservation: Reservation) -> None:
        self.settle_attempt(reservation, 0.0)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS spend_ledger (
    provider TEXT PRIMARY KEY,
    spent_usd REAL NOT NULL CHECK (typeof(spent_usd) = 'real' AND spent_usd >= 0)
);
CREATE TABLE IF NOT EXISTS spend_reservations (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    amount_usd REAL NOT NULL CHECK (typeof(amount_usd) = 'real' AND amount_usd >= 0),
    owner TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('open', 'recovered')),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS spend_settled (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class Recovered:
    """Reservations of one provider charged as worst case when a store was opened."""

    provider: str
    count: int
    amount_usd: float


def _owner_dir(path: Path) -> Path:
    return path.with_name(path.name + ".owners")


class SqliteLedgerStore:
    """Persistent ledgers of every provider in one SQLite file (see the module docstring).

    `read_only`: look at spend without becoming an owner: no lock file, no recovery, and
    reservations are refused."""

    def __init__(
        self, path: str | Path, *, timeout_s: float = 30.0, read_only: bool = False
    ) -> None:
        self.path = Path(path)
        self.read_only = read_only
        self.owner = uuid.uuid4().hex
        self._lock = threading.Lock()
        self._owner_file: IO[bytes] | None = None
        self._conn = sqlite3.connect(
            str(self.path), timeout=timeout_s, isolation_level=None, check_same_thread=False
        )
        self.recovered: list[Recovered] = []
        try:
            with self._lock:
                self._conn.executescript(_SCHEMA)
            if not read_only:
                self._claim_owner()
                self.recovered = self._recover()
        except BaseException:
            self.close()
            raise
        for item in self.recovered:
            log.warning(
                "spend ledger: %d reservation(s) of provider %s were left open by a process "
                "that is gone (stopped mid-call); charged as worst case: $%.6f",
                item.count,
                item.provider,
                item.amount_usd,
            )

    # ------------------------------------------------------------------ owners
    def _claim_owner(self) -> None:
        if fcntl is None:  # pragma: no cover - not POSIX
            return
        folder = _owner_dir(self.path)
        folder.mkdir(mode=0o700, exist_ok=True)
        handle = (folder / f"{self.owner}.lock").open("wb")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            handle.close()
            raise
        self._owner_file = handle

    def _owner_gone(self, owner: str) -> bool:
        """True only when we can prove the owner is gone: its lock file can be locked (the
        kernel released its lock) or no longer exists. Unknown means alive."""
        if fcntl is None or owner == self.owner or not owner.isalnum():
            return False
        lock = _owner_dir(self.path) / f"{owner}.lock"
        try:
            handle = lock.open("rb")
        except FileNotFoundError:
            return True
        except OSError:
            return False
        with handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return False  # held: the owner is alive
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return True

    # ------------------------------------------------------------------ helpers
    def _tx(self) -> _Tx:
        return _Tx(self)

    @staticmethod
    def _spent(cur: sqlite3.Cursor, provider: str) -> float:
        row = cur.execute(
            "SELECT spent_usd FROM spend_ledger WHERE provider = ?", (provider,)
        ).fetchone()
        return float(row[0]) if row else 0.0

    @staticmethod
    def _add(cur: sqlite3.Cursor, provider: str, usd: float) -> None:
        if usd <= 0:
            return
        cur.execute(
            "INSERT INTO spend_ledger (provider, spent_usd) VALUES (?, ?) "
            "ON CONFLICT(provider) DO UPDATE SET spent_usd = spent_usd + excluded.spent_usd",
            (provider, float(usd)),
        )

    @staticmethod
    def _open_reserved(cur: sqlite3.Cursor, provider: str) -> float:
        row = cur.execute(
            "SELECT COALESCE(SUM(amount_usd), 0) FROM spend_reservations "
            "WHERE provider = ? AND state = 'open'",
            (provider,),
        ).fetchone()
        return float(row[0])

    def _recover(self) -> list[Recovered]:
        """Charge the open reservations of owners that are gone; purge old tombstones."""
        with self._lock:
            owners = [
                r[0]
                for r in self._conn.execute(
                    "SELECT DISTINCT owner FROM spend_reservations WHERE state = 'open'"
                ).fetchall()
            ]
        gone = [o for o in owners if self._owner_gone(o)]
        found: dict[str, list[float]] = {}
        cutoff = (datetime.now(timezone.utc) - timedelta(days=TOMBSTONE_DAYS)).isoformat()
        with self._tx() as cur:
            for owner in gone:
                rows = cur.execute(
                    "SELECT provider, amount_usd FROM spend_reservations "
                    "WHERE owner = ? AND state = 'open'",
                    (owner,),
                ).fetchall()
                for provider, amount in rows:
                    self._add(cur, provider, float(amount))
                    found.setdefault(provider, []).append(float(amount))
                # The owner is gone, so nothing can settle these any more: charged, then purged.
                cur.execute(
                    "DELETE FROM spend_reservations WHERE owner = ? AND state = 'open'", (owner,)
                )
            cur.execute(  # rows a former version marked 'recovered' (kept for a late settle)
                "DELETE FROM spend_reservations WHERE state = 'recovered' AND created_at < ?",
                (cutoff,),
            )
        for owner in gone:
            with contextlib.suppress(OSError):
                (_owner_dir(self.path) / f"{owner}.lock").unlink()
        return [Recovered(p, len(a), sum(a)) for p, a in sorted(found.items())]

    # --------------------------------------------------------------- operations
    def ledger(self, provider: str, cap_usd: float | None) -> SqliteSpendLedger:
        return SqliteSpendLedger(self, provider, cap_usd)

    def providers(self) -> list[str]:
        """Providers with recorded spend (a provider renamed in the models config starts from
        zero under its new name: hosts warn about names found here and not configured)."""
        with self._lock:
            rows = self._conn.execute("SELECT provider FROM spend_ledger ORDER BY 1").fetchall()
        return [r[0] for r in rows]

    def spent(self, provider: str) -> float:
        with self._lock:
            row = self._conn.execute(
                "SELECT spent_usd FROM spend_ledger WHERE provider = ?", (provider,)
            ).fetchone()
        return float(row[0]) if row else 0.0

    def reserved(self, provider: str) -> float:
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(amount_usd), 0) FROM spend_reservations "
                "WHERE provider = ? AND state = 'open'",
                (provider,),
            ).fetchone()
        return float(row[0])

    def committed(self, provider: str) -> float:
        """Spent plus open reservations, read in one statement."""
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE((SELECT spent_usd FROM spend_ledger WHERE provider = ?), 0) + "
                "(SELECT COALESCE(SUM(amount_usd), 0) FROM spend_reservations "
                "WHERE provider = ? AND state = 'open')",
                (provider, provider),
            ).fetchone()
        return float(row[0])

    def reserve(self, provider: str, cap: float | None, usd: float) -> Reservation:
        if self.read_only:
            raise ValueError("a read-only spend ledger cannot reserve")
        usd = _amount(usd)
        rid = uuid.uuid4().hex
        with self._tx() as cur:
            if cap is not None:
                spent = self._spent(cur, provider)
                reserved = self._open_reserved(cur, provider)
                if spent + reserved + usd > cap:
                    raise _refused(usd, cap - spent - reserved, cap)
            cur.execute(
                "INSERT INTO spend_reservations "
                "(id, provider, amount_usd, owner, state, created_at) "
                "VALUES (?, ?, ?, ?, 'open', ?)",
                (rid, provider, usd, self.owner, datetime.now(timezone.utc).isoformat()),
            )
        return Reservation(usd, rid)

    def settle(self, provider: str, reservation: Reservation, actual: float) -> None:
        """Drop the reservation (matched by id **and** provider) and charge `actual`. A
        reservation already charged by a recovery adds only what exceeds its amount. A repeat
        settle of an id settled here (one of the last `SETTLED_IDS_KEPT`) is ignored. Any
        other id (never issued, another provider's) charges `actual` to `provider` and frees
        nothing: spend is never under-counted, and the other provider's reservation stays
        open (counted) until it is settled."""
        actual = _amount(actual)
        with self._tx() as cur:
            row = cur.execute(
                "SELECT state, amount_usd FROM spend_reservations WHERE id = ? AND provider = ?",
                (reservation.id, provider),
            ).fetchone()
            if row is not None:
                charge = max(actual - float(row[1]), 0.0) if row[0] == "recovered" else actual
                cur.execute(
                    "DELETE FROM spend_reservations WHERE id = ? AND provider = ?",
                    (reservation.id, provider),
                )
                cur.execute(
                    "INSERT OR IGNORE INTO spend_settled (id, provider) VALUES (?, ?)",
                    (reservation.id, provider),
                )
                cur.execute(
                    "DELETE FROM spend_settled WHERE rowid <= "
                    "(SELECT MAX(rowid) FROM spend_settled) - ?",
                    (SETTLED_IDS_KEPT,),
                )
                self._add(cur, provider, charge)
                return
            repeat = (
                cur.execute(
                    "SELECT 1 FROM spend_settled WHERE id = ?", (reservation.id,)
                ).fetchone()
                is not None
            )
            if not repeat:
                self._add(cur, provider, actual)
        _log_unmatched(repeat, actual)

    def close(self) -> None:
        with self._lock:
            self._conn.close()
        handle, self._owner_file = self._owner_file, None
        if handle is not None:
            # a clean close: the lock file goes away (nothing of ours is left in flight)
            with contextlib.suppress(OSError):
                (_owner_dir(self.path) / f"{self.owner}.lock").unlink()
            handle.close()


class _Tx:
    """`with store._tx() as cur`: BEGIN IMMEDIATE ... COMMIT, or ROLLBACK on any error."""

    def __init__(self, store: SqliteLedgerStore) -> None:
        self._store = store

    def __enter__(self) -> sqlite3.Cursor:
        self._store._lock.acquire()
        try:
            self._cur = self._store._conn.cursor()
            self._cur.execute("BEGIN IMMEDIATE")
        except BaseException:
            self._store._lock.release()
            raise
        return self._cur

    def __exit__(self, kind: object, value: object, tb: object) -> None:
        try:
            if kind is None:
                try:
                    self._cur.execute("COMMIT")
                except BaseException:
                    with contextlib.suppress(sqlite3.Error):
                        self._cur.execute("ROLLBACK")
                    raise
            else:
                with contextlib.suppress(sqlite3.Error):
                    self._cur.execute("ROLLBACK")
        finally:
            self._store._lock.release()


class SqliteSpendLedger:
    """One provider's ledger in a `SqliteLedgerStore`."""

    def __init__(self, store: SqliteLedgerStore, provider: str, cap_usd: float | None) -> None:
        self._store = store
        self.provider = provider
        self.cap_usd = _cap(cap_usd)

    @property
    def spent_usd(self) -> float:
        return self._store.spent(self.provider)

    def reserve_attempt(self, usd: float) -> Reservation:
        return self._store.reserve(self.provider, self.cap_usd, usd)

    def settle_attempt(self, reservation: Reservation, actual_usd: float) -> None:
        self._store.settle(self.provider, reservation, actual_usd)

    def release_attempt(self, reservation: Reservation) -> None:
        self._store.settle(self.provider, reservation, 0.0)

    def remaining(self) -> float | None:
        if self.cap_usd is None:
            return None
        return self.cap_usd - self._store.committed(self.provider)
