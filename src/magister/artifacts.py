"""Immutable, content-addressed outputs of stations."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .audit import canonical_json


class ArtifactStatus(str, Enum):
    PROPOSED = "proposed"  # produced, waiting for a human at a gate
    APPROVED = "approved"  # a human approved it
    RELEASED = "released"  # produced by a station that no gate reviews
    REJECTED = "rejected"
    SUPERSEDED = "superseded"  # replaced by a human edit


CONSUMABLE = frozenset({ArtifactStatus.APPROVED, ArtifactStatus.RELEASED})
INACTIVE = frozenset({ArtifactStatus.REJECTED, ArtifactStatus.SUPERSEDED})


@dataclass
class Artifact:
    """The payload lives only as canonical JSON; every read returns a fresh copy."""

    id: str
    station_id: str
    name: str
    version: int
    content_hash: str
    status: ArtifactStatus
    produced_by: str
    derived_from: tuple[str, ...] = ()
    decided_by: str | None = None
    edited_by: str | None = None
    note: str = ""
    _json: str = field(default="", repr=False)

    @property
    def payload(self) -> Any:
        return json.loads(self._json)

    def intact(self) -> bool:
        """True if the stored payload still matches the hash recorded at creation."""
        return hashlib.sha256(self._json.encode("utf-8")).hexdigest() == self.content_hash


class ArtifactStore:
    """Artifacts of one run."""

    def __init__(self) -> None:
        self._by_id: dict[str, Artifact] = {}

    def add(self, **fields: Any) -> Artifact:
        """Create and store an artifact (see `prepare`)."""
        artifact = self.prepare(**fields)
        self.insert(artifact)
        return artifact

    def insert(self, artifact: Artifact) -> None:
        """Store an artifact made by `prepare`. Its id must still be free."""
        if artifact.id in self._by_id:
            raise ValueError(f"artifact {artifact.id} already exists")
        self._by_id[artifact.id] = artifact

    def prepare(
        self,
        *,
        station_id: str,
        name: str,
        payload: Any,
        status: ArtifactStatus,
        produced_by: str,
        derived_from: tuple[str, ...] = (),
        edited_by: str | None = None,
    ) -> Artifact:
        canonical = canonical_json(payload).decode("utf-8")  # raises on non-JSON payloads
        version = 1 + max(
            (
                a.version
                for a in self._by_id.values()
                if a.station_id == station_id and a.name == name
            ),
            default=0,
        )
        artifact = Artifact(
            id=f"{station_id}.{name}.v{version}",
            station_id=station_id,
            name=name,
            version=version,
            content_hash=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
            status=status,
            produced_by=produced_by,
            derived_from=derived_from,
            edited_by=edited_by,
            _json=canonical,
        )
        return artifact  # not stored yet: the engine records it in the audit chain first

    def get(self, artifact_id: str) -> Artifact:
        return self._by_id[artifact_id]

    def all(self) -> list[Artifact]:
        return list(self._by_id.values())

    def current(self, station_id: str) -> list[Artifact]:
        """Latest still-active version of each artifact name produced by a station."""
        latest: dict[str, Artifact] = {}
        for artifact in self._by_id.values():
            if artifact.station_id != station_id or artifact.status in INACTIVE:
                continue
            best = latest.get(artifact.name)
            if best is None or artifact.version > best.version:
                latest[artifact.name] = artifact
        return sorted(latest.values(), key=lambda a: a.name)
