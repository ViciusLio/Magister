"""The shapes of the agents' answers, checked before anything is stored."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Area = Literal["legal", "financial", "technical"]
Severity = Literal["low", "medium", "high"]
DOCUMENT_PATTERN = r"^[a-z][a-z0-9_]{0,40}$"


class Citation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document: str = Field(pattern=DOCUMENT_PATTERN)
    page: int = Field(ge=1, le=500)
    # The passage relied on, verbatim: check_citations proves it is on that page (and nothing
    # more: not that it supports the claim).
    # At least 8 characters from its first to its last non-blank: never only whitespace.
    quote: str = Field(min_length=8, max_length=300, pattern=r"\S[\s\S]{6,}\S")


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[LFT][0-9]{1,2}$")
    area: Area
    severity: Severity
    claim: str = Field(min_length=1, max_length=400)
    citations: list[Citation] = Field(min_length=1, max_length=5)


class Review(BaseModel):
    """What every reviewer answers: findings, each citing the pages it relies on."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1, max_length=600)
    findings: list[Finding] = Field(max_length=12)


class Contradiction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^X[0-9]{1,2}$")
    between: list[Literal["legal_review", "financial_review", "technical_review"]] = Field(
        min_length=2, max_length=3
    )
    claim: str = Field(min_length=1, max_length=400)
    citations: list[Citation] = Field(min_length=1, max_length=5)


class CrossCheck(BaseModel):
    """The inspector's answer: contradictions between the reviews, and gaps none covers."""

    model_config = ConfigDict(extra="forbid")

    contradictions: list[Contradiction] = Field(max_length=10)
    gaps: list[str] = Field(max_length=10)
    verdict: Literal["consistent", "contradictions_found"]
