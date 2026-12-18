"""Architect check files that say which acceptance criteria they verify (ADR 0015).

The format is the SDLC pack's `CHECK = {...}` literal (ADR 0011) with one more field per case,
`verifies`: the acceptance-criterion ids (`REQ-1.AC-2`) the case is evidence for. The file is
read with `ast.literal_eval` and never executed. Running it reuses the SDLC pack's runner
(`magister_sdlc.api.run_check`): the code under test runs in a separate process that gets
only the inputs, and the engine compares the results. The `verifies` lists never leave this
process.
"""

from __future__ import annotations

import ast
from typing import Annotated, Literal

from magister_sdlc.api import Case, CheckSpec
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .models import AC_ID

MAX_CHECK_FILE_BYTES = 50_000
_IDENT = r"^[A-Za-z_][A-Za-z0-9_]{0,63}$"
_MODULE = r"^[A-Za-z_][A-Za-z0-9_]{0,63}(\.[A-Za-z_][A-Za-z0-9_]{0,63}){0,4}$"


class TracedCase(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    input: Annotated[str, Field(max_length=200)]
    expected: Annotated[str, Field(max_length=200)]
    verifies: list[str] = Field(max_length=10)  # empty: reported as a case with no criterion

    @field_validator("verifies")
    @classmethod
    def _ids(cls, v: list[str]) -> list[str]:
        for ref in v:
            if not AC_ID.fullmatch(ref):
                raise ValueError("verifies lists criterion ids like REQ-1.AC-2")
        if len(set(v)) != len(v):
            raise ValueError("a criterion is listed twice")
        return v


class TracedCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    module: str = Field(pattern=_MODULE)
    function: str = Field(pattern=_IDENT)
    argument: Literal["str", "int", "decimal"]
    cases: list[TracedCase] = Field(min_length=1, max_length=200)

    def runnable(self) -> CheckSpec:
        """The SDLC check spec the runner understands (no `verifies`)."""
        return CheckSpec(
            module=self.module,
            function=self.function,
            argument=self.argument,
            cases=[Case(input=c.input, expected=c.expected) for c in self.cases],
        )


def parse_traced_check(source: bytes) -> TracedCheck:
    """The `CHECK` literal of a check file, read without executing anything."""
    try:
        tree = ast.parse(source.decode("utf-8"))
    except (UnicodeDecodeError, SyntaxError, ValueError, RecursionError, MemoryError):
        raise ValueError("the check file is not valid UTF-8 Python") from None
    found = [
        node.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "CHECK"
    ]
    if len(found) != 1:
        raise ValueError("the check file must assign CHECK exactly once at top level")
    try:
        data = ast.literal_eval(found[0])
    except (ValueError, TypeError, SyntaxError, RecursionError, MemoryError):
        raise ValueError("CHECK must be a plain literal") from None
    try:
        return TracedCheck.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"]) or "root"
        raise ValueError(f"invalid CHECK at {where}: {first['msg'][:120]}") from None
