"""Typed data of the weekly status line: tickets, project, and what the agents may write.

Everything a model writes is parsed into these models (extra fields refused) and then checked by
`grounding`. The schemas are deliberately lax about *content* (a claim may cite no ticket, a RAID
item may have no evidence): the deterministic check is what rejects those, so a human sees the
problem named instead of a schema error.
"""

from __future__ import annotations

import re
from datetime import date
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

KEY_PATTERN = r"[A-Z][A-Z0-9]{1,9}-[0-9]{1,6}"
KEY_RE = re.compile(rf"^{KEY_PATTERN}$")

MAX_TEXT = 400


class Category(str, Enum):
    TODO = "todo"
    IN_PROGRESS = "in_progress"
    IN_REVIEW = "in_review"
    BLOCKED = "blocked"
    DONE = "done"


class Link(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    type: Literal["blocks", "is blocked by", "relates to"]
    key: str = Field(pattern=rf"^{KEY_PATTERN}$")


class Ticket(BaseModel):
    """One issue, normalised from a Jira-like export."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    key: str = Field(pattern=rf"^{KEY_PATTERN}$")
    summary: str = Field(max_length=200)
    status: str = Field(max_length=40)  # as exported
    category: Category
    assignee_role: str = Field(min_length=1, max_length=40)
    created: date
    resolved: date | None = None
    due: date | None = None
    points: float = Field(default=0, ge=0, le=100)
    links: tuple[Link, ...] = ()


class Project(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str = Field(min_length=1, max_length=120)
    start: date
    weeks_total: int = Field(ge=1, le=104)
    milestone: str = Field(min_length=1, max_length=120)
    milestone_date: date
    as_of: date


RAG = Literal["green", "amber", "red"]
RAG_RANK = {"green": 0, "amber": 1, "red": 2}

ClaimKind = Literal[
    "progress",
    "completed",
    "overdue",
    "blocked",
    "scope_added",
    "scope_removed",
    "forecast",
    "other",
]


class Figure(BaseModel):
    """A number quoted from the metrics: its metric name and the value the writer states."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    metric: str = Field(max_length=60)
    value: float


class Claim(BaseModel):
    """One statement, with the ticket keys it rests on and every number it quotes."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: ClaimKind
    text: str = Field(max_length=MAX_TEXT)
    tickets: list[str] = Field(default_factory=list, max_length=30)
    figures: list[Figure] = Field(default_factory=list, max_length=12)


class DraftReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    rag: RAG
    headline: Claim
    claims: list[Claim] = Field(max_length=12)


class RaidItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    category: Literal["risk", "assumption", "issue", "dependency"]
    title: str = Field(max_length=120)
    description: str = Field(max_length=MAX_TEXT)
    probability: Literal["low", "medium", "high"]
    impact: Literal["low", "medium", "high"]
    owner_role: str = Field(max_length=40)
    mitigation: str = Field(max_length=MAX_TEXT)
    evidence: list[str] = Field(default_factory=list, max_length=20)
    figures: list[Figure] = Field(default_factory=list, max_length=12)


class RaidLog(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    items: list[RaidItem] = Field(max_length=15)


class StakeholderReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    rag: RAG
    headline: Claim
    key_points: list[Claim] = Field(max_length=5)
    asks: list[Claim] = Field(default_factory=list, max_length=3)


def dump(model: BaseModel) -> dict[str, Any]:
    return model.model_dump(mode="json")
