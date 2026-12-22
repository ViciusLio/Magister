"""The connector contract (ADR 0031): how an approved result leaves a run.

A connector is a small adapter to one destination. It receives an `ApprovedWrite`, which only
the engine builds, and never sees a run, an artifact, a prompt or a gate. The gate, the binding
of the exact bytes, the Andon, the attempts and the audit are the engine's (`magister.saving`),
the same for every adapter. Errors are codes from a fixed list: the text of an exception (a
path, a remote answer) never leaves the adapter.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass, field
from typing import Literal, Protocol

from ..audit import canonical_json, sha256_hex
from ..errors import MagisterError

__all__ = [
    "CODES",
    "DEFAULT_WRITE_BYTES",
    "MAX_WRITE_BYTES",
    "ApprovedWrite",
    "Connector",
    "ConnectorError",
    "Receipt",
    "idempotency_key",
    "target_mac",
]

DEFAULT_WRITE_BYTES = 64 * 1024
MAX_WRITE_BYTES = 256 * 1024  # what a person can still read in full on the gate page

CODES = frozenset(
    {
        "target_missing",
        "target_unsafe",
        "target_changed",
        "not_approved",
        "permission_denied",
        "conflict",
        "too_large",
        "no_space",
        "unsupported_shape",
        "verify_failed",
        "internal",
    }
)
Certainty = Literal["not_written", "unknown"]
Outcome = Literal["created", "already_present"]
_TARGET_PREFIX = b"magister.connector-target.v1\x00"  # never confused with another MAC


class ConnectorError(MagisterError):
    """A write that did not succeed. `certainty`: `not_written` when it is certain that nothing
    was written, else `unknown`. `hint` is a fixed sentence for the host's own console; it holds
    no path and is never recorded. Raise it `from None`."""

    def __init__(self, code: str, certainty: Certainty, hint: str = "") -> None:
        if code not in CODES:
            raise ValueError("unknown connector error code")
        if certainty not in ("not_written", "unknown"):
            raise ValueError("unknown certainty")
        super().__init__(f"{code}: {hint}" if hint else code)
        self.code = code
        self.certainty: Certainty = certainty
        self.hint = hint


@dataclass(frozen=True)
class ApprovedWrite:
    """The bytes a person approved, their file name and the key that makes a repeat safe."""

    name: str
    data: bytes = field(repr=False)
    content_sha256: str
    key: str


@dataclass(frozen=True)
class Receipt:
    outcome: Outcome

    def __post_init__(self) -> None:
        if self.outcome not in ("created", "already_present"):
            raise ValueError("unknown receipt outcome")


class Connector(Protocol):
    """One destination. Every implementation passes `tests/contracts/test_connector.py`."""

    @property
    def kind(self) -> str: ...

    @property
    def max_write_bytes(self) -> int: ...

    def target(self) -> str:
        """A stable description of the destination. Only its HMAC is recorded."""
        ...

    def check(self) -> None:
        """The destination is there, safe and writable, or ConnectorError."""
        ...

    def put(self, write: ApprovedWrite) -> Receipt:
        """Write, never replacing: `created`, or `already_present` for the same bytes."""
        ...


def target_mac(key: bytes, connector: Connector) -> str:
    """HMAC of the destination with the audit key: it shows that the destination did not
    change, and nobody without the key can test a guessed path against it."""
    raw = canonical_json({"kind": connector.kind, "target": connector.target()})
    return hmac.new(key, _TARGET_PREFIX + raw, hashlib.sha256).hexdigest()


def idempotency_key(connector: str, name: str, content_sha256: str) -> str:
    """Without the run id on purpose: two runs approving the same bytes give one file."""
    return sha256_hex({"connector": connector, "name": name, "content_sha256": content_sha256})
