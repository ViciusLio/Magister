"""Signed checkpoints of the audit chain, published to an external anchor (ADR 0022, Accepted).

A *checkpoint* states "run R had head H at seq N" and, with the `magister[signing]` extra, is
signed with Ed25519. It is published to an `AnchorSink`: somewhere the process that writes the
audit database cannot rewrite (in production, object storage with a retention lock). Verifying a
chain against its checkpoints detects what the hash chain and the HMAC alone cannot: a chain
truncated or rewritten as a whole by someone who can write the database (and even holds the HMAC
key), as far as the last checkpoint.

Nothing here changes the audit record format: chains written with or without checkpoints are
the same records, so older readers keep reading them, and `verify_records` is unchanged.
Without the extra, checkpoints can still be anchored unsigned; signing and checking signatures
raise `SigningUnavailable`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote, unquote

from opentelemetry import metrics

from . import __version__
from .audit import (
    SEALING_TYPES,
    AuditLog,
    AuditRecord,
    AuditStore,
    canonical_json,
    verify_records,
)
from .errors import AuditIntegrityError, MagisterError
from .secrets import SecretsError, SecretsProvider, check_name

CHECKPOINT_FORMAT = "magister.checkpoint/1"
# The name of the secret holding the private key (ADR 0021 `check_name` accepts it).
SIGNING_KEY_SECRET = "AUDIT_SIGNING_KEY"  # noqa: S105 (a name, not a secret)
ALG_NONE = "none"
ALG_ED25519 = "ed25519"
_HEX64 = re.compile(r"[0-9a-f]{64}")
_HEX = re.compile(r"(?:[0-9a-f]{2})*")

log = logging.getLogger(__name__)
_checkpoints = metrics.get_meter("magister", __version__).create_counter(
    "magister.audit.checkpoints", description="Audit checkpoints published, by outcome"
)


class AnchorError(MagisterError):
    """An anchor could not be written or read, or holds something that is not a checkpoint."""


class UncheckedSignatures(AuditIntegrityError):
    """Checkpoints are signed but no public key was given to check them (ADR 0022, decision
    B): the result would trust the anchor store alone. Pass the keys, or opt out explicitly."""


class SigningUnavailable(MagisterError):
    """Ed25519 needs the optional `cryptography` package: `pip install magister[signing]`."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------- checkpoints


@dataclass(frozen=True)
class Checkpoint:
    """The head of one run's chain at `seq`, optionally signed. `sig` signs `payload()`, which
    covers every other field (the key id and the algorithm included). `ts` is the writer's
    clock: informational only; trust the anchor storage's own timestamps instead."""

    run_id: str
    seq: int
    head: str
    sealed: bool
    ts: str
    key_id: str = ""
    alg: str = ALG_NONE
    sig: str = ""
    format: str = CHECKPOINT_FORMAT

    def payload(self) -> bytes:
        body = asdict(self)
        del body["sig"]
        return canonical_json(body)

    def to_json(self) -> str:
        return canonical_json(asdict(self)).decode("utf-8")

    @classmethod
    def from_json(cls, text: str) -> Checkpoint:
        """Parse strictly: an unknown format, a missing or extra field or a wrong type is an
        `AnchorError`, never a checkpoint that silently means something else."""
        try:
            raw = json.loads(text)
        except (ValueError, RecursionError) as exc:
            raise AnchorError("not JSON") from exc
        if not isinstance(raw, dict):
            raise AnchorError("not a JSON object")
        if raw.get("format") != CHECKPOINT_FORMAT:
            raise AnchorError(f"unsupported checkpoint format {raw.get('format')!r}")
        expected = set(cls.__dataclass_fields__)
        if set(raw) != expected:
            raise AnchorError("unexpected or missing checkpoint fields")
        ok = (
            isinstance(raw["run_id"], str)
            and raw["run_id"] != ""
            and type(raw["seq"]) is int
            and raw["seq"] >= 0
            and isinstance(raw["head"], str)
            and _HEX64.fullmatch(raw["head"]) is not None
            and type(raw["sealed"]) is bool
            and isinstance(raw["ts"], str)
            and isinstance(raw["key_id"], str)
            and raw["alg"] in (ALG_NONE, ALG_ED25519)
            and isinstance(raw["sig"], str)
            and _HEX.fullmatch(raw["sig"]) is not None
        )
        if not ok:
            raise AnchorError("malformed checkpoint")
        return cls(**raw)


# --------------------------------------------------------------------------- keys


class CheckpointSigner(Protocol):
    """Signs checkpoint payloads. A KMS or HSM signer implements the same three members."""

    @property
    def key_id(self) -> str: ...

    @property
    def algorithm(self) -> str: ...

    def sign(self, payload: bytes) -> bytes: ...


def _crypto() -> Any:
    try:
        from cryptography.hazmat.primitives.asymmetric import ed25519
    except ImportError as exc:
        raise SigningUnavailable(
            "Ed25519 signing needs the optional extra: pip install 'magister[signing]'"
        ) from exc
    return ed25519


def _serialization() -> Any:
    _crypto()
    from cryptography.hazmat.primitives import serialization

    return serialization


def key_id_of(raw_public_key: bytes) -> str:
    """Stable short id of an Ed25519 public key: the first 16 hex chars of its SHA-256."""
    return hashlib.sha256(raw_public_key).hexdigest()[:16]


def _raw_public(public_key: Any) -> bytes:
    ser = _serialization()
    return bytes(public_key.public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw))


class Ed25519Signer:
    """Ed25519 checkpoint signer. Never prints or pickles its private key."""

    algorithm = ALG_ED25519

    def __init__(self, private_key: Any) -> None:
        ed25519 = _crypto()
        if not isinstance(private_key, ed25519.Ed25519PrivateKey):
            raise TypeError("an Ed25519 private key is required")
        self._key = private_key
        self._key_id = key_id_of(_raw_public(private_key.public_key()))

    @classmethod
    def generate(cls) -> Ed25519Signer:
        return cls(_crypto().Ed25519PrivateKey.generate())

    @classmethod
    def from_bytes(cls, data: bytes) -> Ed25519Signer:
        """A PKCS#8 PEM private key (unencrypted) or a 64-hex-character seed."""
        ed25519 = _crypto()
        text = data.strip()
        try:
            if text.startswith(b"-----BEGIN"):
                key = _serialization().load_pem_private_key(text, password=None)
            else:
                key = ed25519.Ed25519PrivateKey.from_private_bytes(bytes.fromhex(text.decode()))
        except (ValueError, TypeError, UnicodeDecodeError):
            raise AnchorError("not an Ed25519 private key (PEM or 64 hex chars)") from None
        except Exception as exc:  # cryptography raises its own types for unsupported keys
            raise AnchorError(f"unreadable private key ({type(exc).__name__})") from None
        if not isinstance(key, ed25519.Ed25519PrivateKey):
            raise AnchorError("not an Ed25519 private key")
        return cls(key)

    @classmethod
    def from_secrets_provider(
        cls, source: SecretsProvider, name: str = SIGNING_KEY_SECRET
    ) -> Ed25519Signer:
        try:
            secret = source.get(check_name(name))
        except SecretsError as exc:
            raise AnchorError(str(exc)) from None
        if secret is None:
            raise AnchorError(f"signing key {name!r} not found")
        return cls.from_bytes(secret.reveal().encode("utf-8"))

    @property
    def key_id(self) -> str:
        return self._key_id

    def sign(self, payload: bytes) -> bytes:
        return bytes(self._key.sign(payload))

    def public_key_pem(self) -> bytes:
        ser = _serialization()
        return bytes(
            self._key.public_key().public_bytes(
                ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo
            )
        )

    def private_key_pem(self) -> bytes:
        ser = _serialization()
        return bytes(
            self._key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption())
        )

    def __repr__(self) -> str:
        return f"Ed25519Signer(key_id={self._key_id!r})"

    def __reduce__(self) -> Any:
        raise TypeError("a signing key is never pickled")


class CheckpointKey:
    """A public key that verifies checkpoints (what an auditor holds)."""

    def __init__(self, public_key: Any) -> None:
        ed25519 = _crypto()
        if not isinstance(public_key, ed25519.Ed25519PublicKey):
            raise TypeError("an Ed25519 public key is required")
        self._key = public_key
        self.key_id = key_id_of(_raw_public(public_key))

    @classmethod
    def from_bytes(cls, data: bytes) -> CheckpointKey:
        """A SubjectPublicKeyInfo PEM public key or the raw key as 64 hex characters."""
        ed25519 = _crypto()
        text = data.strip()
        try:
            if text.startswith(b"-----BEGIN"):
                key = _serialization().load_pem_public_key(text)
            else:
                key = ed25519.Ed25519PublicKey.from_public_bytes(bytes.fromhex(text.decode()))
        except (ValueError, TypeError, UnicodeDecodeError):
            raise AnchorError("not an Ed25519 public key (PEM or 64 hex chars)") from None
        except Exception as exc:
            raise AnchorError(f"unreadable public key ({type(exc).__name__})") from None
        if not isinstance(key, ed25519.Ed25519PublicKey):
            raise AnchorError("not an Ed25519 public key")
        return cls(key)

    def verify(self, checkpoint: Checkpoint) -> bool:
        if checkpoint.alg != ALG_ED25519 or checkpoint.key_id != self.key_id:
            return False
        try:
            self._key.verify(bytes.fromhex(checkpoint.sig), checkpoint.payload())
        except Exception:  # InvalidSignature, or a signature of the wrong length
            return False
        return True

    def __repr__(self) -> str:
        return f"CheckpointKey(key_id={self.key_id!r})"


def make_checkpoint(
    record: AuditRecord,
    signer: CheckpointSigner | None = None,
    *,
    clock: Callable[[], datetime] = _utc_now,
) -> Checkpoint:
    """The checkpoint of a chain whose last record is `record`, signed when a signer is given."""
    unsigned = Checkpoint(
        run_id=record.run_id,
        seq=record.seq,
        head=record.hash,
        sealed=record.type in SEALING_TYPES,
        ts=clock().isoformat(),
    )
    if signer is None:
        return unsigned
    if signer.algorithm != ALG_ED25519:
        raise AnchorError(f"unsupported signature algorithm {signer.algorithm!r}")
    to_sign = replace(unsigned, key_id=signer.key_id, alg=signer.algorithm)
    return replace(to_sign, sig=signer.sign(to_sign.payload()).hex())


# --------------------------------------------------------------------------- sinks


class AnchorSink(Protocol):
    """Somewhere the audit writer can add checkpoints but cannot change or remove them.

    Contract (tests/test_anchoring.py runs it against every implementation):
    - `publish` never overwrites, changes or removes anything published before; publishing the
      same checkpoint twice is harmless.
    - `checkpoints(run_id)` returns every checkpoint ever published for that run (two different
      checkpoints for the same seq are both returned: a conflict is evidence), ordered by seq;
      `checkpoints()` returns those of every run.
    - Anything stored that is not a valid checkpoint makes `checkpoints` raise `AnchorError`
      (fail closed), never disappear.
    - A publish that returned has reached durable storage.
    """

    def publish(self, checkpoint: Checkpoint) -> None: ...

    def checkpoints(self, run_id: str | None = None) -> list[Checkpoint]: ...


def _sorted(items: list[Checkpoint]) -> list[Checkpoint]:
    return sorted(items, key=lambda c: (c.run_id, c.seq))


class FileAnchorSink:
    """Beta anchor: one append-only JSON Lines file. It is only as immutable as the file: put
    it where the audit writer cannot rewrite it (another host or user, `chattr +a`, a
    write-once volume). Opened in append mode only; a torn last line stays visible and makes
    reading fail."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def publish(self, checkpoint: Checkpoint) -> None:
        line = (checkpoint.to_json() + "\n").encode("utf-8")
        with self._lock, open(self.path, "ab") as fh:
            if fh.tell() > 0:
                with open(self.path, "rb") as check:
                    check.seek(-1, os.SEEK_END)
                    if check.read(1) != b"\n":
                        line = b"\n" + line  # keep a torn line on a line of its own
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())

    def checkpoints(self, run_id: str | None = None) -> list[Checkpoint]:
        if not self.path.exists():
            return []
        found: list[Checkpoint] = []
        with self._lock:
            data = self.path.read_bytes()
        for number, line in enumerate(data.split(b"\n"), start=1):
            if not line.strip():
                continue
            try:
                cp = Checkpoint.from_json(line.decode("utf-8"))
            except (AnchorError, UnicodeDecodeError) as exc:
                raise AnchorError(f"{self.path}: line {number} is not a checkpoint") from exc
            if run_id is None or cp.run_id == run_id:
                found.append(cp)
        return _sorted(found)


class DirectoryAnchorSink:
    """Conformance anchor: one file per checkpoint, written once and made read-only, under
    `run-<quoted run id>/<seq>-<head prefix>-<content hash>.json`. It stands in for object
    storage with a retention lock (S3 Object Lock, Azure immutable blobs): a real adapter keeps
    the same key layout and the same contract, see docs/audit.md."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    @staticmethod
    def object_name(checkpoint: Checkpoint) -> str:
        content = checkpoint.to_json().encode("utf-8")
        return (
            f"{_folder(checkpoint.run_id)}/"
            f"{checkpoint.seq:012d}-{checkpoint.head[:16]}-"
            f"{hashlib.sha256(content).hexdigest()[:16]}.json"
        )

    def publish(self, checkpoint: Checkpoint) -> None:
        content = checkpoint.to_json().encode("utf-8")
        path = self.root / self.object_name(checkpoint)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write a temporary file, then link it under its final name: the link never replaces an
        # existing name, and a crash never leaves a partial object under a checkpoint name.
        tmp = path.parent / f".tmp-{os.getpid()}-{threading.get_ident()}-{path.stem}.partial"
        linked = False
        try:
            with open(tmp, "wb") as fh:
                fh.write(content)
                fh.flush()
                os.fsync(fh.fileno())
            try:
                os.link(tmp, path)  # same inode as tmp: permissions are set after unlinking tmp
                linked = True
            except FileExistsError:
                if path.read_bytes() != content:
                    raise AnchorError(
                        f"{path} exists with other content; anchors are never overwritten"
                    ) from None
        finally:
            if tmp.exists():
                tmp.unlink()
        if linked:
            os.chmod(path, 0o444)

    def checkpoints(self, run_id: str | None = None) -> list[Checkpoint]:
        if not self.root.exists():
            return []
        if run_id is not None:
            folders = [self.root / _folder(run_id)]
        else:
            folders = sorted(p for p in self.root.iterdir() if p.name.startswith("run-"))
        found: list[Checkpoint] = []
        for folder in folders:
            if not folder.is_dir():
                continue
            for path in sorted(folder.iterdir()):
                if path.name.startswith(".tmp-") and path.name.endswith(".partial"):
                    continue  # a publish in progress, or one a crash interrupted
                try:
                    cp = Checkpoint.from_json(path.read_text(encoding="utf-8"))
                except (AnchorError, UnicodeDecodeError, OSError) as exc:
                    raise AnchorError(f"{path} is not a checkpoint") from exc
                if unquote(folder.name[len("run-") :]).lower() != cp.run_id.lower():
                    raise AnchorError(f"{path} holds a checkpoint of another run")
                if run_id is None or cp.run_id == run_id:
                    found.append(cp)
        return _sorted(found)


def _folder(run_id: str) -> str:
    """`run-` and the run id percent-encoded, dots included (Windows drops trailing dots)."""
    return "run-" + quote(run_id, safe="").replace(".", "%2E")


def open_anchor_sink(path: str | Path) -> AnchorSink:
    """A directory is a `DirectoryAnchorSink`, anything else a `FileAnchorSink`."""
    p = Path(path)
    return DirectoryAnchorSink(p) if p.is_dir() else FileAnchorSink(p)


# --------------------------------------------------------------------------- writing


ALERT_PREFIX = "anchoring-alert-"
ALERT_LINE = "audit.anchoring"


class AnchoredAuditStore:
    """Wraps an `AuditStore` and publishes a checkpoint when a run is sealed and, with
    `every=N`, after every N records. The engine needs no change: pass this as its store.
    Nothing is anchored unless a host builds one of these (beta: no host does by default).

    Anchoring never breaks the chain: a checkpoint is published after the record is stored, and
    a failed publish is logged, counted (`failed_publishes`, metric `magister.audit.checkpoints`
    with `outcome=failed`) and retried: the run's own next record retries it, and any later
    append to this store retries one other pending run (none while the anchor is failing).
    A seal is tried `seal_attempts` times at once. When a seal still cannot be anchored
    (ADR 0022, decision C):
    - the run is listed in `unanchored_seals` (run id -> seq) until a retry succeeds;
    - an **alert chain** `anchoring-alert-<run id>-<seq>` is written to the same store (signed
      with `audit_key`, give it the engine's): `run.started` naming the run, seq and head, then
      `audit.anchor_failed`, then `run.ended`; it is sealed and anchored like any run, and shows
      up wherever runs are listed. Nothing pulls the Andon.
    Retry state is in memory: after a restart, a run left in `unanchored_seals` is not retried
    automatically; its alert chain says which, and `magister audit anchor --run <id>` re-anchors
    it. `verify --anchors` keeps failing such a run until then. A sink bounds its own time: a sink
    that hangs holds up the run. A `BaseException` (an interrupt) from the sink is re-raised
    after the record is stored, with the run left pending."""

    def __init__(
        self,
        inner: AuditStore,
        sink: AnchorSink,
        *,
        signer: CheckpointSigner | None = None,
        every: int = 0,
        seal_attempts: int = 3,
        audit_key: bytes | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        if every < 0 or seal_attempts < 1:
            raise ValueError("every must be >= 0 and seal_attempts >= 1")
        self.inner = inner
        self.sink = sink
        self.signer = signer
        self.every = every
        self.seal_attempts = seal_attempts
        self.failed_publishes = 0
        self.unanchored_seals: dict[str, int] = {}
        self._audit_key = audit_key
        self._clock = clock
        self._pending: set[str] = set()
        self._lock = threading.Lock()
        self._busy = threading.local()  # no retries or alerts from inside an alert's append

    def append(self, record: AuditRecord) -> None:
        self.inner.append(record)
        with self._lock:
            due = (
                record.type in SEALING_TYPES
                or (self.every > 0 and (record.seq + 1) % self.every == 0)
                or record.run_id in self._pending
            )
            others = sorted(self._pending - {record.run_id})
        published = True
        if due:
            attempts = self.seal_attempts if record.type in SEALING_TYPES else 1
            published = any(self._publish(record) for _ in range(attempts))
            if not published and record.type in SEALING_TYPES:
                self._seal_not_anchored(record)
        if not published or getattr(self._busy, "on", False):
            return  # the anchor is failing now: do not slow this append with more attempts
        for run_id in others[:1]:  # retry one earlier failure per append, oldest name first
            records = self.inner.records(run_id)
            if records:
                self._publish(records[-1])

    def _publish(self, record: AuditRecord) -> bool:
        try:
            self.sink.publish(make_checkpoint(record, self.signer, clock=self._clock))
        except BaseException as exc:  # anchoring must never cost the run its audit records
            with self._lock:
                self._pending.add(record.run_id)
            if not isinstance(exc, Exception):  # an interrupt: keep it pending, let it through
                raise
            with self._lock:
                self.failed_publishes += 1
            _checkpoints.add(1, {"outcome": "failed"})
            log.warning(
                "audit checkpoint for run %s seq %s not published (%s); will retry",
                record.run_id,
                record.seq,
                type(exc).__name__,
            )
            return False
        with self._lock:
            self._pending.discard(record.run_id)
            if record.type in SEALING_TYPES:
                self.unanchored_seals.pop(record.run_id, None)
        _checkpoints.add(1, {"outcome": "published"})
        return True

    def _seal_not_anchored(self, record: AuditRecord) -> None:
        with self._lock:
            self.unanchored_seals[record.run_id] = record.seq
        _checkpoints.add(1, {"outcome": "seal_unanchored"})
        log.warning(
            "the seal of run %s (seq %s) is not anchored; recorded in an alert chain",
            record.run_id,
            record.seq,
        )
        if record.run_id.startswith(ALERT_PREFIX) or getattr(self._busy, "on", False):
            return  # an alert about an alert would never end
        self._busy.on = True
        try:
            alert = AuditLog(
                f"{ALERT_PREFIX}{record.run_id}-{record.seq}",
                self,
                clock=self._clock,
                key=self._audit_key,
            )
            if alert.records():
                return  # already alerted for this seal
            alert.append(
                "run.started",
                "magister",
                line=ALERT_LINE,
                run=record.run_id,
                seq=record.seq,
                head=record.hash,
                model_simulated=True,  # no model and no person take part
                people_simulated=False,
            )
            alert.append("audit.anchor_failed", "magister", run=record.run_id, seq=record.seq)
            alert.append("run.ended", "magister", status="anchor_failed")
        except Exception as exc:  # the alert is best effort; the record is already stored
            log.warning("anchoring alert for run %s not written (%s)", record.run_id, exc)
        finally:
            self._busy.on = False

    def checkpoint_now(self, run_id: str) -> Checkpoint:
        """Publish the current head of `run_id` now; errors propagate."""
        records = self.inner.records(run_id)
        if not records:
            raise AnchorError(f"run {run_id} has no records")
        cp = make_checkpoint(records[-1], self.signer, clock=self._clock)
        self.sink.publish(cp)
        with self._lock:
            self._pending.discard(run_id)
            if cp.sealed:
                self.unanchored_seals.pop(run_id, None)
        _checkpoints.add(1, {"outcome": "published"})
        return cp

    def records(self, run_id: str) -> list[AuditRecord]:
        return self.inner.records(run_id)

    def run_ids(self) -> list[str]:
        return self.inner.run_ids()

    def close(self) -> None:
        close = getattr(self.inner, "close", None)
        if callable(close):
            close()


# --------------------------------------------------------------------------- verifying


@dataclass(frozen=True)
class AnchorReport:
    head: str
    checkpoints: int
    anchored_seq: int  # the last seq a checkpoint covers
    unanchored_tail: int  # records after it: truncating them is not detectable
    signed_by: tuple[str, ...]  # key ids whose signatures were checked; empty if none were
    signed: bool = False  # some checkpoint carries a signature (checked or not)

    def label(self) -> str:
        text = f"anchored to seq {self.anchored_seq} ({self.checkpoints} checkpoints"
        if self.signed_by:
            text += f", signed by {', '.join(self.signed_by)})"
        elif self.signed:
            text += ", signatures not checked: no public key given)"
        else:
            text += ", unsigned)"
        if self.unanchored_tail:
            text += f", {self.unanchored_tail} records after the last checkpoint"
        return text


def verify_with_anchors(
    records: Sequence[AuditRecord],
    checkpoints: Sequence[Checkpoint],
    *,
    public_keys: Sequence[CheckpointKey] | None = None,
    key: bytes | None = None,
    expect_head: str | None = None,
    require_sealed: bool = False,
    run_id: str | None = None,
    allow_unanchored_seal: bool = False,
    allow_unchecked_signatures: bool = False,
) -> AnchorReport:
    """`verify_records`, then the chain against the run's anchored checkpoints.

    Fails when the run has no checkpoint; when any checkpoint of the run disagrees with the
    chain (rewritten) or points past its end (truncated); with `public_keys`, when any of the
    run's checkpoints is unsigned, signed by a key not given, or not validly signed (several
    keys may be given, for rotation); when the run is sealed but its seal is not anchored and,
    with `require_sealed`, when the run is not sealed; with `run_id`, when the records belong to
    another run (rows of one run filed under the id of a deleted one). Checkpoints of other runs
    are ignored. Without `public_keys`, signed checkpoints raise `UncheckedSignatures` unless
    `allow_unchecked_signatures` (the result then trusts the anchor store alone).
    `allow_unanchored_seal` is only for re-anchoring a run (`magister audit anchor`), never for
    verification.
    """
    head = verify_records(records, key=key, expect_head=expect_head, require_sealed=require_sealed)
    if run_id is not None and records[0].run_id != run_id:
        raise AuditIntegrityError(f"the records stored as run {run_id} belong to another run")
    run_id = records[0].run_id
    mine = [c for c in checkpoints if c.run_id == run_id]
    if not mine:
        raise AuditIntegrityError("no anchored checkpoint for this run")
    by_id = {k.key_id: k for k in public_keys} if public_keys is not None else None
    signers: set[str] = set()
    for cp in mine:
        if by_id is not None:
            if cp.alg != ALG_ED25519:
                raise AuditIntegrityError(f"checkpoint at seq {cp.seq} is not signed")
            pub = by_id.get(cp.key_id)
            if pub is None:
                raise AuditIntegrityError(
                    f"checkpoint at seq {cp.seq} is signed by key {cp.key_id}, not a given key"
                )
            if not pub.verify(cp):
                raise AuditIntegrityError(f"checkpoint at seq {cp.seq} has no valid signature")
            signers.add(cp.key_id)
        if cp.seq >= len(records):
            raise AuditIntegrityError(
                f"seq {cp.seq} was anchored but the chain ends at seq {len(records) - 1} "
                "(truncated)"
            )
        anchored = records[cp.seq]
        if anchored.hash != cp.head:
            raise AuditIntegrityError(
                f"record {cp.seq} differs from its anchored head (chain rewritten)"
            )
        if cp.sealed != (anchored.type in SEALING_TYPES):
            raise AuditIntegrityError(f"checkpoint at seq {cp.seq} misstates the seal")
    last = max(c.seq for c in mine)
    tail = len(records) - 1 - last
    if tail and records[-1].type in SEALING_TYPES and not allow_unanchored_seal:
        raise AuditIntegrityError(
            f"the run is sealed but its end is not anchored ({tail} records after the last "
            "checkpoint)"
        )
    signed = any(c.alg != ALG_NONE for c in mine)
    if public_keys is None and not allow_unchecked_signatures and signed:
        raise UncheckedSignatures(
            "checkpoints are signed but no public key was given (signatures not checked)"
        )
    return AnchorReport(head, len(mine), last, tail, tuple(sorted(signers)), signed)
