"""Tamper-evident audit trail: an append-only SHA-256 hash chain per run."""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from .errors import AuditIntegrityError

GENESIS_HASH = "0" * 64


def canonical_json(obj: Any) -> bytes:
    """Deterministic JSON encoding used for every hash in Magister."""
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def sha256_hex(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj)).hexdigest()


@dataclass(frozen=True)
class AuditRecord:
    seq: int
    ts: str
    run_id: str
    type: str
    actor: str
    data: dict[str, Any]
    simulated: bool
    prev_hash: str
    hash: str
    mac: str = ""  # HMAC of the hash when the log is keyed

    def body(self) -> dict[str, Any]:
        body = asdict(self)
        del body["hash"]
        del body["mac"]
        return body

    def expected_hash(self) -> str:
        return sha256_hex(self.body())

    def to_json(self) -> str:
        return canonical_json(asdict(self)).decode("utf-8")

    @classmethod
    def from_json(cls, text: str) -> AuditRecord:
        return cls(**json.loads(text))


class AuditStore(Protocol):
    """Where records live. Implementations must be append-only.

    The contract every implementation must pass is `tests/contracts/test_audit_store.py`
    (ADR 0019): records come back exactly as appended, in `seq` order; an append whose `seq`
    is not the next one of its run (a duplicate, a gap, a negative number, or a seq another
    handle took first) is refused with `AuditIntegrityError` ("audit sequence violation"),
    whatever the backend, and changes nothing; `run_ids` lists each run once, in ascending
    code-point order; durable stores also refuse rewrites made directly in their backend and
    keep one chain per run when several handles append to it. Other backend failures (a lost
    connection, a full disk) keep their own exception types."""

    def append(self, record: AuditRecord) -> None: ...

    def records(self, run_id: str) -> list[AuditRecord]: ...

    def run_ids(self) -> list[str]: ...


class MemoryAuditStore:
    """In-process store for tests, demos and simulations; nothing survives the process."""

    def __init__(self) -> None:
        self._records: dict[str, list[AuditRecord]] = {}
        self._lock = threading.Lock()

    def append(self, record: AuditRecord) -> None:
        with self._lock:
            chain = self._records.setdefault(record.run_id, [])
            if record.seq != len(chain):  # the same rule as the SQLite trigger
                if not chain:
                    del self._records[record.run_id]  # a refused first record leaves no run
                raise AuditIntegrityError("audit sequence violation")
            chain.append(record)

    def records(self, run_id: str) -> list[AuditRecord]:
        with self._lock:
            return list(self._records.get(run_id, []))

    def run_ids(self) -> list[str]:
        with self._lock:
            return sorted(self._records)


class SqliteAuditStore:
    """SQLite store whose triggers refuse any UPDATE or DELETE on the audit table.

    An append that finds the database locked or busy (another connection or process is
    writing) is retried for up to `lock_retry_s` seconds before it fails, so a short lock
    cannot cost a run its audit records."""

    def __init__(self, path: str | Path, *, lock_retry_s: float = 30.0) -> None:
        self.lock_retry_s = lock_retry_s
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        with self._lock:
            self._conn.execute("PRAGMA recursive_triggers = ON")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS audit (
                    run_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    record TEXT NOT NULL,
                    PRIMARY KEY (run_id, seq)
                );
                CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
                BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
                BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS audit_sequence BEFORE INSERT ON audit
                WHEN NEW.seq != (
                    SELECT COALESCE(MAX(seq), -1) + 1 FROM audit WHERE run_id = NEW.run_id
                )
                BEGIN SELECT RAISE(ABORT, 'audit sequence violation'); END;
                """
            )

    def append(self, record: AuditRecord) -> None:
        deadline = time.monotonic() + self.lock_retry_s
        wait = 0.05
        while True:
            try:
                with self._lock, self._conn:
                    self._conn.execute(
                        "INSERT INTO audit (run_id, seq, record) VALUES (?, ?, ?)",
                        (record.run_id, record.seq, record.to_json()),
                    )
                return
            except sqlite3.IntegrityError as exc:  # the sequence trigger or the primary key
                raise AuditIntegrityError("audit sequence violation") from exc
            except sqlite3.OperationalError as exc:
                text = str(exc).lower()
                if ("locked" not in text and "busy" not in text) or time.monotonic() > deadline:
                    raise
            time.sleep(wait)  # outside the lock: readers are not blocked meanwhile
            wait = min(wait * 2, 1.0)

    def records(self, run_id: str) -> list[AuditRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT record FROM audit WHERE run_id = ? ORDER BY seq", (run_id,)
            ).fetchall()
        return [AuditRecord.from_json(r[0]) for r in rows]

    def run_ids(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT run_id FROM audit ORDER BY run_id"
            ).fetchall()
        return [r[0] for r in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()


SEALING_TYPES = frozenset({"run.completed", "run.ended"})


def compute_mac(key: bytes, record_hash: str) -> str:
    return hmac.new(key, record_hash.encode("ascii"), hashlib.sha256).hexdigest()


def verify_records(
    records: Sequence[AuditRecord],
    *,
    key: bytes | None = None,
    expect_head: str | None = None,
    require_sealed: bool = False,
) -> str:
    """Recompute the whole chain. Returns the head hash or raises AuditIntegrityError.

    Without `key` and an externally stored `expect_head`, an attacker with write access
    to the store can rewrite or truncate the chain consistently; see docs/security.
    """
    if not records:
        raise AuditIntegrityError("empty chain")
    if records[0].type != "run.started":
        raise AuditIntegrityError("a chain must begin with run.started")
    prev = GENESIS_HASH
    for expected_seq, rec in enumerate(records):
        if rec.run_id != records[0].run_id:
            raise AuditIntegrityError(f"record {rec.seq} belongs to another run")
        if rec.seq != expected_seq:
            raise AuditIntegrityError(f"gap or reordering at position {expected_seq}")
        if rec.prev_hash != prev:
            raise AuditIntegrityError(f"broken chain at seq {rec.seq}")
        if rec.expected_hash() != rec.hash:
            raise AuditIntegrityError(f"record {rec.seq} ({rec.type}) was altered")
        if key is not None and not hmac.compare_digest(rec.mac, compute_mac(key, rec.hash)):
            raise AuditIntegrityError(f"record {rec.seq} has no valid signature")
        if rec.type in SEALING_TYPES and expected_seq != len(records) - 1:
            raise AuditIntegrityError(f"records follow the end of the run at seq {rec.seq}")
        prev = rec.hash
    if expect_head is not None and prev != expect_head:
        raise AuditIntegrityError("chain head differs from the expected (anchored) head")
    if require_sealed and records[-1].type not in SEALING_TYPES:
        raise AuditIntegrityError("the run has no closing record (truncated or still open)")
    return prev


@dataclass(frozen=True)
class Provenance:
    """Whether a run's model and its people were simulated (ADR 0008).

    `declared` is True when `run.started` states both facts. Otherwise they are read from the
    record flag `simulated`, which before ADR 0008 was also set on runs with a real model
    (`--live`) or real people (Control Room); see `run_provenance`. `consistent` is False when
    the chain contradicts itself (flags that differ between records or are not booleans, fields
    that disagree with the flag, a "simulated" model with calls to a real provider): such a run
    is never a rehearsal.
    """

    model_simulated: bool
    people_simulated: bool
    declared: bool
    consistent: bool = True

    @property
    def rehearsal(self) -> bool:
        """Nothing real happened: no real spend, no real human decision."""
        return self.consistent and self.model_simulated and self.people_simulated

    def label(self) -> str:
        if self.rehearsal:
            text = "rehearsal (simulated model and people)"
        else:
            model = "simulated" if self.model_simulated else "live"
            people = "simulated" if self.people_simulated else "real"
            text = f"model {model}, people {people}"
        if not self.consistent:
            text = f"inconsistent provenance, treat as real ({text})"
        return text if self.declared else f"{text} (flag only)"


# The `provider` the engine's simulator writes in `llm.call` (simulation.SimulatedLLM). Real
# providers may not use it (models config, engine).
SIMULATED_PROVIDER = "simulated"
_SPEND_TYPES = frozenset({"llm.call", "llm.call_failed"})


def run_provenance(records: Sequence[AuditRecord]) -> Provenance:
    """Read a run's provenance from its chain (verify the chain first). Never raises on odd
    record contents: anything unexpected makes the result inconsistent, never a rehearsal.

    - `run.started` with boolean `model_simulated` and `people_simulated` (written whenever the
      record flag is false since ADR 0008): those values.
    - Otherwise (a full rehearsal, or a chain written before ADR 0008): both equal the record
      flag of every record.
    - In both cases the model counts as real if any `llm.call` or `llm.call_failed` names a
      provider other than `simulated` (old `--live` chains). This only moves a run towards
      "real".
    """
    if not records:
        raise AuditIntegrityError("empty chain")
    first = records[0]
    data = first.data if isinstance(first.data, dict) else {}
    flags = [r.simulated for r in records]
    uniform = all(f is True for f in flags) or all(f is False for f in flags)
    flag = uniform and flags[0] is True
    live_call = any(
        r.type in _SPEND_TYPES
        and (not isinstance(r.data, dict) or r.data.get("provider") != SIMULATED_PROVIDER)
        for r in records
    )
    consistent = uniform and isinstance(first.data, dict)
    field_model, field_people = data.get("model_simulated"), data.get("people_simulated")
    if (
        first.type == "run.started"
        and isinstance(field_model, bool)
        and isinstance(field_people, bool)
    ):
        if flag != (field_model and field_people) or (field_model and live_call):
            consistent = False
        return Provenance(field_model and not live_call, field_people, True, consistent)
    return Provenance(flag and not live_call, flag, False, consistent)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class AuditLog:
    """The audit chain of one run. Payloads are never stored here, only ids and hashes."""

    def __init__(
        self,
        run_id: str,
        store: AuditStore,
        *,
        clock: Callable[[], datetime] = _utc_now,
        simulated: bool = False,
        key: bytes | None = None,
    ) -> None:
        self.run_id = run_id
        self._key = key
        self._store = store
        self._clock = clock
        self._simulated = simulated
        self._lock = threading.Lock()
        existing = store.records(run_id)
        self._seq = len(existing)
        self._head = existing[-1].hash if existing else GENESIS_HASH
        self._sealed = bool(existing) and existing[-1].type in SEALING_TYPES

    @property
    def head(self) -> str:
        return self._head

    @property
    def length(self) -> int:
        """Records in the chain as this log knows it (the next record's seq)."""
        return self._seq

    def append(self, type: str, actor: str, **data: Any) -> AuditRecord:
        with self._lock:
            if self._sealed:
                raise AuditIntegrityError(f"run {self.run_id} is sealed; nothing can be appended")
            clean = json.loads(canonical_json(data))
            body = {
                "seq": self._seq,
                "ts": self._clock().isoformat(),
                "run_id": self.run_id,
                "type": type,
                "actor": actor,
                "data": clean,
                "simulated": self._simulated,
                "prev_hash": self._head,
            }
            digest = sha256_hex(body)
            mac = compute_mac(self._key, digest) if self._key is not None else ""
            record = AuditRecord(**body, hash=digest, mac=mac)
            self._store.append(record)
            self._seq += 1
            self._head = record.hash
            self._sealed = type in SEALING_TYPES
            return record

    def records(self) -> list[AuditRecord]:
        return self._store.records(self.run_id)

    def snapshot(self) -> tuple[list[AuditRecord], str]:
        """The stored records and the head this log wrote, read together under the append
        lock, so a concurrent append cannot make them disagree."""
        with self._lock:
            return self._store.records(self.run_id), self._head

    def verify(self) -> str:
        """Verify against the head this process wrote, which also catches truncation."""
        return verify_records(self.records(), key=self._key, expect_head=self._head)
