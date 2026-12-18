"""Magister: run factories of AI agents under human control."""

__version__ = "0.1.0b1"  # the only place the version is written (pyproject reads it)

from .artifacts import Artifact, ArtifactStatus
from .audit import AuditLog, AuditRecord, MemoryAuditStore, SqliteAuditStore, verify_records
from .engine import Decision, Engine, Run, RunStatus, StationContext
from .errors import (
    ArtifactIntegrityError,
    AuditIntegrityError,
    GateViolation,
    LineDefinitionError,
    LineStopped,
    MagisterError,
    PermissionDenied,
    UnboundedSpendError,
)
from .line import LineDef, StationDef, StationKind, load_line
from .principals import Permission, Principal, Role
from .simulation import SimClock, SimulatedLLM, When, compose_prompt

__all__ = [
    "Artifact",
    "ArtifactIntegrityError",
    "ArtifactStatus",
    "AuditIntegrityError",
    "AuditLog",
    "AuditRecord",
    "Decision",
    "Engine",
    "GateViolation",
    "LineDef",
    "LineDefinitionError",
    "LineStopped",
    "MagisterError",
    "MemoryAuditStore",
    "Permission",
    "PermissionDenied",
    "Principal",
    "Role",
    "Run",
    "RunStatus",
    "SimClock",
    "SimulatedLLM",
    "SqliteAuditStore",
    "StationContext",
    "StationDef",
    "StationKind",
    "UnboundedSpendError",
    "When",
    "__version__",
    "compose_prompt",
    "load_line",
    "verify_records",
]
