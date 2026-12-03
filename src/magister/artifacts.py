"""Immutable, content-addressed outputs of stations."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from enum import Enum
from typing import Any

from .audit import sha256_hex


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
    id: str
    station_id: str
    name: str
    version: int
    payload: Any
    content_hash: str
    status: ArtifactStatus
    produced_by: str
    derived_from: tuple[str, ...] = ()
    decided_by: str | None = None
    edited_by: str | None = None
    note: str = ""


class ArtifactStore:
    """Artifacts of one run. Payloads are deep-copied in and out."""

    def __init__(self) -> None:
        self._by_id: dict[str, Artifact] = {}

    def add(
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
            payload=copy.deepcopy(payload),
            content_hash=sha256_hex(payload),
            status=status,
            produced_by=produced_by,
            derived_from=derived_from,
            edited_by=edited_by,
        )
        self._by_id[artifact.id] = artifact
        return artifact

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
