"""Who acts: humans with roles, agents and system components."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .errors import PermissionDenied


class Role(str, Enum):
    """Human roles. The Architect designs, the Validator decides, the Manager operates."""

    ARCHITECT = "architect"
    VALIDATOR = "validator"
    MANAGER = "manager"


class PrincipalKind(str, Enum):
    HUMAN = "human"
    AGENT = "agent"
    SYSTEM = "system"


class Permission(str, Enum):
    DECIDE_GATE = "decide_gate"
    PULL_ANDON = "pull_andon"
    RELEASE_ANDON = "release_andon"
    EDIT_LINE = "edit_line"
    # Start a run whose model is real and billed (ADR 0010). Managers and architects only.
    START_LIVE_RUN = "start_live_run"


_ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.VALIDATOR: frozenset({Permission.DECIDE_GATE}),
    Role.MANAGER: frozenset(
        {Permission.PULL_ANDON, Permission.RELEASE_ANDON, Permission.START_LIVE_RUN}
    ),
    Role.ARCHITECT: frozenset(Permission),
}


@dataclass(frozen=True)
class Principal:
    """An actor. Only humans can hold permissions; agents and systems never can."""

    id: str
    kind: PrincipalKind
    role: Role | None = None

    def __post_init__(self) -> None:
        normalised = self.id.strip().casefold()
        if not normalised:
            raise ValueError("a principal needs an id")
        object.__setattr__(self, "id", normalised)  # "Vera" and "vera" are the same person
        if self.kind is not PrincipalKind.HUMAN and self.role is not None:
            raise ValueError("only humans can hold a role")

    @classmethod
    def human(cls, id: str, role: Role | None = None) -> Principal:
        return cls(id, PrincipalKind.HUMAN, role)

    @classmethod
    def agent(cls, id: str) -> Principal:
        return cls(id, PrincipalKind.AGENT)

    @classmethod
    def system(cls, id: str) -> Principal:
        return cls(id, PrincipalKind.SYSTEM)

    def has(self, permission: Permission) -> bool:
        if self.kind is not PrincipalKind.HUMAN or self.role is None:
            return False
        return permission in _ROLE_PERMISSIONS[self.role]

    def require(self, permission: Permission) -> None:
        if not self.has(permission):
            raise PermissionDenied(f"{self.id} is not allowed to {permission.value}")
