"""An in-memory connector written from the contract of ADR 0031, not from the folder adapter.

It shares no code with `magister.connectors.folder`: the interface is called swappable only
because two independent implementations pass the same suite."""

from __future__ import annotations

import hashlib
import re
import threading

from magister.connectors import ApprovedWrite, ConnectorError, Receipt

_NAME = re.compile(r"[a-z][a-z0-9-]{0,80}\.md")


class MemoryConnector:
    kind = "memory"

    def __init__(self, address: str = "shelf-1", *, max_write_bytes: int = 65_536) -> None:
        self.address = address
        self.max_write_bytes = max_write_bytes
        self.files: dict[str, bytes] = {}
        self.present = True
        self.writable = True
        self.generation = self._opened = 1
        self.calls: list[ApprovedWrite] = []
        self.lock = threading.Lock()

    def target(self) -> str:
        return self.address

    def check(self) -> None:
        if not self.present:
            raise ConnectorError("target_missing", "not_written")
        if self.generation != self._opened:
            raise ConnectorError("target_changed", "not_written")
        if not self.writable:
            raise ConnectorError("permission_denied", "not_written")

    def put(self, write: ApprovedWrite) -> Receipt:
        self.calls.append(write)
        if len(write.data) > self.max_write_bytes:
            raise ConnectorError("too_large", "not_written")
        if hashlib.sha256(write.data).hexdigest() != write.content_sha256:
            raise ConnectorError("internal", "not_written")
        if not _NAME.fullmatch(write.name):
            raise ConnectorError("target_unsafe", "not_written")
        self.check()
        staged = self._stage(write.data)
        with self.lock:
            old = self.files.get(write.name)
            if old is None:
                self._commit(write.name, staged)
            elif old == write.data:
                return Receipt("already_present")
            else:
                raise ConnectorError("conflict", "not_written")
        if self._read(write.name) != write.data:
            raise ConnectorError("verify_failed", "unknown")
        return Receipt("created")

    # the steps a test can interrupt or break
    def _stage(self, data: bytes) -> bytes:
        return bytes(data)

    def _commit(self, name: str, data: bytes) -> None:
        self.files[name] = data

    def _read(self, name: str) -> bytes:
        return self.files[name]
