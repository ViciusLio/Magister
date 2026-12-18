"""What every station of the hiring round accepts. Anything else refuses the whole input.

The schemas carry most of the structural guarantees (ADR 0017):
- A candidate profile has no field for a name, photo, age, gender, nationality or any contact
  detail: unknown fields are refused, not ignored.
- An evidence answer has no field for a score, a rank, a rating or a recommendation, and no
  free text at all: per candidate and per criterion, either verbatim quotes from the profile or
  "not found".
- A shortlist decision is written by a person at gate_shortlist; the line only checks that it
  covers every candidate once, gives reasons and cites approved criteria only.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from .lexicon import normalise

CANDIDATE_ID = re.compile(r"CAND-[A-Z0-9]{4}")
CRITERION_ID = re.compile(r"C[1-9][0-9]?")
QUESTION_ID = re.compile(r"Q[1-9][0-9]?")
ROUND_ID = re.compile(r"HR-[0-9]{4}-[0-9]{3}")
MAX_CANDIDATES = 50
MAX_CRITERIA = 10
MAX_QUOTES = 3


def _text(value: str) -> str:
    value = normalise(value)
    if any(not (ch.isprintable() or ch == "\n") for ch in value):
        raise ValueError("text must be printable")
    return value


def _pattern(regex: re.Pattern[str], what: str) -> AfterValidator:
    def check(value: str) -> str:
        if not regex.fullmatch(value):
            raise ValueError(f"not a valid {what}")
        return value

    return AfterValidator(check)


Text = Annotated[str, AfterValidator(_text)]
Line = Annotated[Text, Field(min_length=1, max_length=300)]
CandidateId = Annotated[str, _pattern(CANDIDATE_ID, "candidate id (CAND-XXXX)")]
CriterionId = Annotated[str, _pattern(CRITERION_ID, "criterion id (C1..C99)")]
QuestionId = Annotated[str, _pattern(QUESTION_ID, "question id (Q1..Q99)")]
RoundId = Annotated[str, _pattern(ROUND_ID, "round id (HR-YYYY-NNN)")]
Lang = Literal["en", "it"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


def _unique(values: list[str], what: str) -> None:
    if len(set(values)) != len(values):
        raise ValueError(f"{what} must be unique")


# --------------------------------------------------------------------- inputs (tools)
class RoleRequest(_Strict):
    """What the hiring manager asks for. Read by job_brief."""

    round_id: RoundId
    lang: Lang
    title: Line
    team: Line
    location: Line
    summary: Annotated[Text, Field(min_length=1, max_length=2_000)]
    responsibilities: list[Line] = Field(min_length=1, max_length=15)
    must_haves: list[Line] = Field(min_length=1, max_length=MAX_CRITERIA)
    nice_to_haves: list[Line] = Field(default_factory=list, max_length=MAX_CRITERIA)


class CandidateProfile(_Strict):
    """A pseudonymised profile. There is deliberately no name, photo, age, date of birth,
    gender, nationality, address or contact field: a profile with one is refused."""

    candidate_id: CandidateId
    headline: Line
    experience: list[Line] = Field(max_length=20)
    skills: list[Annotated[Text, Field(min_length=1, max_length=80)]] = Field(max_length=40)
    education: list[Line] = Field(max_length=10)
    languages: list[Annotated[Text, Field(min_length=1, max_length=80)]] = Field(max_length=10)
    certifications: list[Line] = Field(default_factory=list, max_length=10)

    def lines(self) -> list[str]:
        """Every text of the profile; a quote must come from exactly one of them."""
        return [
            self.headline,
            *self.experience,
            *self.skills,
            *self.education,
            *self.languages,
            *self.certifications,
        ]


class CandidatePool(_Strict):
    candidates: list[CandidateProfile] = Field(min_length=1, max_length=MAX_CANDIDATES)
    synthetic: Literal[True]  # this reference pack accepts synthetic data only

    @model_validator(mode="after")
    def _ids(self) -> CandidatePool:
        _unique([c.candidate_id for c in self.candidates], "candidate ids")
        return self


# --------------------------------------------------------------------- job_description (AI)
class Criterion(_Strict):
    id: CriterionId
    name: Annotated[Text, Field(min_length=1, max_length=120)]
    description: Line
    why_necessary: Line  # why the job needs it: the job-relatedness the validator checks


class Flag(_Strict):
    criterion_id: CriterionId
    concern: Line


class JobDescriptionDraft(_Strict):
    job_description: Annotated[Text, Field(min_length=1, max_length=4_000)]
    criteria: list[Criterion] = Field(min_length=1, max_length=MAX_CRITERIA)
    # Criteria the agent itself thinks may discriminate or act as proxies. criteria_lock
    # refuses while any flag remains: a person must edit the criterion or remove the flag.
    flags: list[Flag] = Field(max_length=MAX_CRITERIA)

    @model_validator(mode="after")
    def _ids(self) -> JobDescriptionDraft:
        ids = [c.id for c in self.criteria]
        _unique(ids, "criterion ids")
        unknown = {f.criterion_id for f in self.flags} - set(ids)
        if unknown:
            raise ValueError("a flag names a criterion that is not in the list")
        return self


# --------------------------------------------------------------------- evidence (AI)
Quote = Annotated[Text, Field(min_length=3, max_length=300)]


class EvidenceItem(_Strict):
    criterion_id: CriterionId
    found: bool
    quotes: list[Quote] = Field(max_length=MAX_QUOTES)

    @model_validator(mode="after")
    def _consistent(self) -> EvidenceItem:
        if self.found and not self.quotes:
            raise ValueError("found evidence needs at least one verbatim quote")
        if not self.found and self.quotes:
            raise ValueError("'not found' cannot carry quotes")
        return self


class CandidateEvidence(_Strict):
    candidate_id: CandidateId
    items: list[EvidenceItem] = Field(min_length=1, max_length=MAX_CRITERIA)


class EvidenceReport(_Strict):
    """No score, rank, rating, recommendation or free text: extra fields are refused."""

    candidates: list[CandidateEvidence] = Field(min_length=1, max_length=MAX_CANDIDATES)


# --------------------------------------------------------------------- shortlist (human)
class Reason(_Strict):
    criterion_id: CriterionId
    note: Line


class CandidateDecision(_Strict):
    candidate_id: CandidateId
    reasons: list[Reason] = Field(min_length=1, max_length=MAX_CRITERIA)


class ShortlistDecision(_Strict):
    """Written by a person (an edit at gate_shortlist), approved by a second person."""

    status: Literal["decided"]
    shortlisted: list[CandidateDecision] = Field(min_length=1, max_length=MAX_CANDIDATES)
    not_shortlisted: list[CandidateDecision] = Field(max_length=MAX_CANDIDATES)
    note: Annotated[Text, Field(max_length=1_000)] = ""


# --------------------------------------------------------------------- interview kit (AI)
class Question(_Strict):
    id: QuestionId
    criterion_id: CriterionId
    question: Line
    strong_answer_shows: Line  # a behavioural anchor for the interviewers, not a score


class InterviewKitDraft(_Strict):
    """The same structured questions for every shortlisted candidate: no per-candidate field."""

    questions: list[Question] = Field(min_length=1, max_length=3 * MAX_CRITERIA)
    guidance: Annotated[Text, Field(max_length=1_000)]

    @model_validator(mode="after")
    def _ids(self) -> InterviewKitDraft:
        _unique([q.id for q in self.questions], "question ids")
        return self
