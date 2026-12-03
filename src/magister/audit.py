"""Tamper-evident audit trail: an append-only SHA-256 hash chain per run."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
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

    def body(self) -> dict[str, Any]:
        body = asdict(self)
        del body["hash"]
        return body

    def expected_hash(self) -> str:
        return sha256_hex(self.body())

    def to_json(self) -> str:
        return canonical_json(asdict(self)).decode("utf-8")

    @classmethod
    def from_json(cls, text: str) -> AuditRecord:
        return cls(**json.loads(text))


class AuditStore(Protocol):
    """Where records live. Implementations must be append-only."""

    def append(self, record: AuditRecord) -> None: ...

    def records(self, run_id: str) -> list[AuditRecord]: ...

    def run_ids(self) -> list[str]: ...


class MemoryAuditStore:
    def __init__(self) -> None:
        self._records: dict[str, list[AuditRecord]] = {}

    def append(self, record: AuditRecord) -> None:
        self._records.setdefault(record.run_id, []).append(record)

    def records(self, run_id: str) -> list[AuditRecord]:
        return list(self._records.get(run_id, []))

    def run_ids(self) -> list[str]:
        return list(self._records)


class SqliteAuditStore:
    """SQLite store whose triggers refuse any UPDATE or DELETE on the audit table."""

    def __init__(self, path: str | Path) -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        with self._lock:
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
                """
            )

    def append(self, record: AuditRecord) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO audit (run_id, seq, record) VALUES (?, ?, ?)",
                (record.run_id, record.seq, record.to_json()),
            )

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


def verify_records(records: Sequence[AuditRecord]) -> str:
    """Recompute the whole chain. Returns the head hash or raises AuditIntegrityError."""
    prev = GENESIS_HASH
    for expected_seq, rec in enumerate(records):
        if rec.seq != expected_seq:
            raise AuditIntegrityError(f"gap or reordering at position {expected_seq}")
        if rec.prev_hash != prev:
            raise AuditIntegrityError(f"broken chain at seq {rec.seq}")
        if rec.expected_hash() != rec.hash:
            raise AuditIntegrityError(f"record {rec.seq} ({rec.type}) was altered")
        prev = rec.hash
    return prev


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
    ) -> None:
        self.run_id = run_id
        self._store = store
        self._clock = clock
        self._simulated = simulated
        self._lock = threading.Lock()
        existing = store.records(run_id)
        self._seq = len(existing)
        self._head = existing[-1].hash if existing else GENESIS_HASH

    @property
    def head(self) -> str:
        return self._head

    def append(self, type: str, actor: str, **data: Any) -> AuditRecord:
        with self._lock:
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
            record = AuditRecord(**body, hash=sha256_hex(body))
            self._store.append(record)
            self._seq += 1
            self._head = record.hash
            return record

    def records(self) -> list[AuditRecord]:
        return self._store.records(self.run_id)

    def verify(self) -> str:
        return verify_records(self.records())
