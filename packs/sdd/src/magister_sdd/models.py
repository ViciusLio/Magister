"""What each station of the `sdd_feature` line accepts (ADR 0015).

Model answers are untrusted data: they are parsed and validated here before they become
artifacts, and re-validated by every step that acts on them (a person may edit them at a gate).
Path rules and the patch format are the SDLC pack's (`magister_sdlc.api`), imported so both
packs refuse the same things.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from magister_sdlc.api import check_relpath, check_unique
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from .ears import Pattern, classify

MAX_REQUIREMENTS = 12
MAX_CRITERIA = 8  # per requirement
MAX_TASKS = 20
MAX_ALLOWED_PATHS = 10
MAX_CHECK_FILES = 5
KEY_PATTERN = re.compile(r"[A-Z][A-Z0-9]{1,9}-[0-9]{1,7}")
REQ_ID = re.compile(r"REQ-([1-9][0-9]?)")
AC_ID = re.compile(r"REQ-([1-9][0-9]?)\.AC-([1-9][0-9]?)")
TASK_ID = re.compile(r"T-([1-9][0-9]?)")


def _utf8(value: str) -> str:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("text must be valid UTF-8") from None
    return value


def _ears(value: str) -> str:
    classify(value)
    return value


Text = Annotated[str, AfterValidator(_utf8)]
RelPath = Annotated[str, AfterValidator(check_relpath)]
Short = Annotated[Text, Field(min_length=1, max_length=300)]
EarsText = Annotated[Text, Field(min_length=10, max_length=400), AfterValidator(_ears)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


# ------------------------------------------------------------------ request
class FeatureRequest(_Strict):
    """What the `request` station accepts: anything else refuses the whole request."""

    key: str = Field(max_length=18)
    title: Text = Field(min_length=1, max_length=200)
    description: Text = Field(max_length=4_000)
    allowed_paths: list[RelPath] = Field(min_length=1, max_length=MAX_ALLOWED_PATHS)
    # Names checks the architect configured (Workspace.checks); omitted: all of them.
    checks: list[RelPath] | None = Field(default=None, min_length=1, max_length=MAX_CHECK_FILES)

    @field_validator("key")
    @classmethod
    def _key(cls, v: str) -> str:
        if not KEY_PATTERN.fullmatch(v):
            raise ValueError("a request key looks like ABC-123")
        return v

    @field_validator("allowed_paths", "checks")
    @classmethod
    def _unique(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else check_unique(v)


# ------------------------------------------------------------------ requirements
class Criterion(_Strict):
    id: str
    text: EarsText


class Requirement(_Strict):
    id: str
    title: Short
    user_story: Short
    criteria: list[Criterion] = Field(min_length=1, max_length=MAX_CRITERIA)


class Requirements(_Strict):
    """Numbered requirements; each criterion is EARS text with an id like REQ-1.AC-2.
    Ids are sequential (REQ-1, REQ-2, ...; AC-1, AC-2, ... inside each requirement), so a
    criterion id names one criterion of one version of the requirements."""

    introduction: Text = Field(max_length=1_000)
    requirements: list[Requirement] = Field(min_length=1, max_length=MAX_REQUIREMENTS)

    @model_validator(mode="after")
    def _ids(self) -> Requirements:
        for n, req in enumerate(self.requirements, start=1):
            if req.id != f"REQ-{n}":
                raise ValueError(f"requirement #{n} must have id REQ-{n}")
            for m, ac in enumerate(req.criteria, start=1):
                if ac.id != f"REQ-{n}.AC-{m}":
                    raise ValueError(f"criterion #{m} of REQ-{n} must have id REQ-{n}.AC-{m}")
        return self

    def criterion_ids(self) -> list[str]:
        return [ac.id for r in self.requirements for ac in r.criteria]

    def requirement_ids(self) -> list[str]:
        return [r.id for r in self.requirements]


def ears_pattern(text: str) -> Pattern:
    return classify(text)


# ------------------------------------------------------------------ design
Ref = Annotated[str, Field(max_length=20)]


class Component(_Strict):
    name: Annotated[Text, Field(min_length=1, max_length=80)]
    responsibility: Short
    requirements: list[Ref] = Field(min_length=1, max_length=MAX_REQUIREMENTS)
    files: list[RelPath] = Field(min_length=1, max_length=MAX_ALLOWED_PATHS)


class Design(_Strict):
    overview: Text = Field(max_length=1_500)
    components: list[Component] = Field(min_length=1, max_length=10)
    data: list[Short] = Field(max_length=10)
    interfaces: list[Short] = Field(min_length=1, max_length=10)
    risks: list[Short] = Field(max_length=10)

    def files(self) -> list[str]:
        seen: dict[str, None] = {}
        for c in self.components:
            for f in c.files:
                seen.setdefault(f, None)
        return list(seen)


# ------------------------------------------------------------------ tasks
class Task(_Strict):
    id: str
    title: Short
    serves: list[Ref] = Field(max_length=20)  # REQ-n or REQ-n.AC-m; empty is reported
    depends_on: list[Ref] = Field(max_length=MAX_TASKS)
    files: list[RelPath] = Field(min_length=1, max_length=MAX_ALLOWED_PATHS)


class Tasks(_Strict):
    """Small ordered tasks. Ids are sequential (T-1, T-2, ...) and a task may depend only on
    earlier tasks, so the order is a valid execution order and there are no cycles."""

    tasks: list[Task] = Field(min_length=1, max_length=MAX_TASKS)

    @model_validator(mode="after")
    def _order(self) -> Tasks:
        for n, task in enumerate(self.tasks, start=1):
            if task.id != f"T-{n}":
                raise ValueError(f"task #{n} must have id T-{n}")
            for dep in task.depends_on:
                m = TASK_ID.fullmatch(dep)
                if m is None or int(m.group(1)) >= n:
                    raise ValueError(f"task T-{n} may depend only on earlier tasks")
            check_unique(list(task.files))
        return self


def expand(refs: list[str], reqs: Requirements) -> set[str]:
    """Criterion ids a list of references names: REQ-n means all its criteria. Unknown ids
    raise ValueError (a model must not invent requirement ids)."""
    by_req = {r.id: [ac.id for ac in r.criteria] for r in reqs.requirements}
    known = set(reqs.criterion_ids())
    out: set[str] = set()
    for ref in refs:
        if ref in by_req:
            out.update(by_req[ref])
        elif ref in known:
            out.add(ref)
        else:
            shown = "".join(c if c.isprintable() else "?" for c in ref[:20])
            raise ValueError(f"unknown requirement or criterion id {shown!r}")
    return out


# ------------------------------------------------------------------ self-report
MAX_CLAIMS = MAX_TASKS


class Claim(_Strict):
    """What the implement agent says about one task. Data only, never trusted: the
    traceability station compares it with the check results."""

    task_id: str = Field(pattern=r"^T-[1-9][0-9]?$")
    claimed_status: Literal["done", "partial", "not_done"]
    claimed_checks_passing: bool
    note: Text = Field(default="", max_length=300)


def parse_claims(raw: Any, tasks: Tasks) -> tuple[list[dict[str, Any]], int]:
    """(valid claims for known tasks, number of malformed entries). Never raises: a missing or
    malformed claim leaves the task with "no claim" and must not fail the run. A second claim
    for the same task, or one for an unknown task, counts as malformed."""
    if raw is None:
        return [], 0
    if not isinstance(raw, list):
        return [], 1
    known = {t.id for t in tasks.tasks}
    valid: dict[str, dict[str, Any]] = {}
    malformed = 0
    for item in raw[: MAX_CLAIMS * 2]:
        try:
            claim = Claim.model_validate(item)
        except (ValidationError, ValueError, TypeError, RecursionError):
            malformed += 1
            continue
        if claim.task_id not in known or claim.task_id in valid:
            malformed += 1
            continue
        valid[claim.task_id] = claim.model_dump()
    malformed += max(len(raw) - MAX_CLAIMS * 2, 0)
    return [valid[t.id] for t in tasks.tasks if t.id in valid], malformed
