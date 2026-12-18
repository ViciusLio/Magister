"""Shapes of what flows along the spec line. Everything a model or a person writes is validated
against these models before any step uses it; anything else is refused, never repaired.

Uniqueness of requirement and criterion ids, coverage and leftover TODOs are *not* checked
here: they are the job of the deterministic `consistency` station, so that a person sees every
such problem in one report instead of a model call failing on the first one.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

KEY_PATTERN = re.compile(r"[A-Z][A-Z0-9]{1,9}-[0-9]{1,7}")
MAX_ITEMS = 30  # clarification items, requirements or criteria
MAX_TEXT = 600  # characters of one requirement, question, step...


def _clean_text(value: str) -> str:
    """No control or format characters except newlines and tabs; valid UTF-8; trimmed."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("text must be valid UTF-8") from None
    for ch in value:
        if ch in "\n\t":
            continue
        if not ch.isprintable():
            raise ValueError("text contains control or invisible characters")
    value = value.strip()
    if not value:
        raise ValueError("text must not be blank")
    return value


Text = Annotated[str, Field(max_length=MAX_TEXT), AfterValidator(_clean_text)]
LongText = Annotated[str, Field(max_length=4_000), AfterValidator(_clean_text)]
QuestionId = Annotated[str, Field(pattern=r"^Q[0-9]{1,3}$")]
RequirementId = Annotated[str, Field(pattern=r"^R[0-9]{1,3}$")]
CriterionId = Annotated[str, Field(pattern=r"^AC[0-9]{1,3}$")]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


# ------------------------------------------------------------------ request
class Request(_Strict):
    """A change request as the `request` station records it."""

    key: str
    title: Text
    description: LongText
    issue_type: Text | None = None
    priority: Text | None = None
    labels: list[Annotated[str, Field(max_length=50), AfterValidator(_clean_text)]] = Field(
        default_factory=list, max_length=20
    )
    source_format: Literal["jira-json", "markdown", "text"]
    source_file: str
    source_sha256: str

    @field_validator("key")
    @classmethod
    def _key(cls, v: str) -> str:
        if not KEY_PATTERN.fullmatch(v):
            raise ValueError("a request key looks like ABC-123")
        return v


# ------------------------------------------------------------------ clarify
class ClarifyItem(_Strict):
    id: QuestionId
    kind: Literal["ambiguity", "missing", "assumption"]
    question: Text
    proposed_assumption: Text


class ClarifyAnswer(_Strict):
    """What the model answers at `clarify`."""

    summary: Text
    items: list[ClarifyItem] = Field(min_length=1, max_length=MAX_ITEMS)

    @field_validator("items")
    @classmethod
    def _unique(cls, v: list[ClarifyItem]) -> list[ClarifyItem]:
        ids = [i.id for i in v]
        if len(set(ids)) != len(ids):
            raise ValueError("question ids must be unique")
        return v


class Resolution(ClarifyItem):
    """One clarification item as a person resolves it at `gate_clarify`, by editing: write an
    `answer`, or set `accept_assumption` to true to accept the proposed assumption."""

    answer: Annotated[str, Field(max_length=MAX_TEXT)] | None = None
    accept_assumption: bool = False

    @field_validator("answer")
    @classmethod
    def _answer(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None  # a blank answer is no answer: the item stays open
        return _clean_text(v)

    @property
    def resolved(self) -> bool:
        return self.answer is not None or self.accept_assumption


class Clarifications(_Strict):
    """The `clarify` artifact, as proposed and as a person may edit it."""

    summary: Text
    items: list[Resolution] = Field(min_length=1, max_length=MAX_ITEMS)
    how_to_resolve: str = Field(max_length=300)

    @field_validator("items")
    @classmethod
    def _unique(cls, v: list[Resolution]) -> list[Resolution]:
        ids = [i.id for i in v]
        if len(set(ids)) != len(ids):
            raise ValueError("question ids must be unique")
        return v


# ------------------------------------------------------------------ spec
class Requirement(_Strict):
    id: RequirementId
    text: Text
    priority: Literal["must", "should", "could"]


class Spec(_Strict):
    """A functional specification with numbered requirements."""

    title: Text
    summary: LongText
    requirements: list[Requirement] = Field(min_length=1, max_length=MAX_ITEMS)
    out_of_scope: list[Text] = Field(default_factory=list, max_length=MAX_ITEMS)


# ------------------------------------------------------------------ acceptance
class Criterion(_Strict):
    id: CriterionId
    requirement: RequirementId
    given: Text
    when: Text
    then: Text


class Acceptance(_Strict):
    """Acceptance criteria in Given/When/Then form, each naming the requirement it tests."""

    criteria: list[Criterion] = Field(min_length=1, max_length=MAX_ITEMS * 3)
