"""Structured outputs that agents must produce, and the strict parser that checks them.

Model output is untrusted data: it is parsed as JSON, validated against these models and
then interpreted by plain Python. Nothing a model writes is ever executed.
"""

from __future__ import annotations

import json
from typing import Annotated, Literal, TypeVar

from magister.structured import describe_validation_error
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

CANONICAL_COLUMNS = ("date", "receipt_id", "sku", "product", "qty", "amount")


class MalformedModelOutput(ValueError):
    """The model answered, but not with the structure the station requires."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ------------------------------------------------------------------ profile
class Issue(_Strict):
    code: str = Field(min_length=1, max_length=60)
    severity: Literal["info", "warning", "error"]
    detail: str = Field(min_length=1, max_length=500)


class ProfileFindings(_Strict):
    summary: str = Field(min_length=1, max_length=1000)
    issues: list[Issue]


# -------------------------------------------------------------------- rules
class _Rule(_Strict):
    id: str = Field(pattern=r"^R[0-9]{1,3}$")
    why: str = Field(min_length=1, max_length=500)


class MapColumns(_Rule):
    op: Literal["map_columns"]
    # source header (any case) -> canonical column. The enum only shapes the JSON Schema a
    # real model is given (it must know the allowed targets); validation stays below.
    mapping: dict[str, str] = Field(
        json_schema_extra={
            "additionalProperties": {"type": "string", "enum": list(CANONICAL_COLUMNS)}
        },
    )

    @field_validator("mapping")
    @classmethod
    def _targets_are_canonical(cls, value: dict[str, str]) -> dict[str, str]:
        folded = [k.strip().casefold() for k in value]
        if len(set(folded)) != len(folded) or not all(folded):
            raise ValueError("source headers must be unique and non-empty (case-insensitive)")
        unknown = sorted(set(value.values()) - set(CANONICAL_COLUMNS))
        if unknown:
            raise ValueError(f"unknown target columns: {', '.join(unknown)}")
        return value


class ParseDates(_Rule):
    op: Literal["parse_dates"]
    formats: list[Literal["%Y-%m-%d", "%d/%m/%Y"]] = Field(min_length=1)


class NormaliseDecimalComma(_Rule):
    op: Literal["normalise_decimal_comma"]


class DropExactDuplicates(_Rule):
    op: Literal["drop_exact_duplicates"]


class DropNegativeAmounts(_Rule):
    op: Literal["drop_negative_amounts"]


class FlagRefunds(_Rule):
    op: Literal["flag_refunds"]


Rule = Annotated[
    MapColumns
    | ParseDates
    | NormaliseDecimalComma
    | DropExactDuplicates
    | DropNegativeAmounts
    | FlagRefunds,
    Field(discriminator="op"),
]


class ColumnSpec(_Strict):
    name: str = Field(pattern=r"^[a-z_]+$")
    type: Literal["date", "string", "integer", "decimal", "boolean"]


class RuleSet(_Strict):
    target_schema: list[ColumnSpec] = Field(min_length=1)
    rules: list[Rule] = Field(min_length=1)
    rationale: str = Field(min_length=1, max_length=1000)

    @field_validator("rules")
    @classmethod
    def _one_mapping(cls, value: list[Rule]) -> list[Rule]:
        if sum(isinstance(r, MapColumns) for r in value) != 1:
            raise ValueError("exactly one map_columns rule is required")
        if len({r.id for r in value}) != len(value):
            raise ValueError("rule ids must be unique")
        return value


# -------------------------------------------------------------------- tests
class DataTest(_Strict):
    id: str = Field(pattern=r"^T[0-9]{1,3}$")
    kind: Literal[
        "revenue_reconciles",
        "row_count_reconciles",
        "no_exact_duplicates",
        "dates_are_iso",
        "refunds_preserved",
    ]
    why: str = Field(min_length=1, max_length=500)


class TestSuite(_Strict):
    __test__ = False  # not a pytest class
    tests: list[DataTest] = Field(min_length=1)
    rationale: str = Field(min_length=1, max_length=1000)


# ---------------------------------------------------------------- inspector
class InspectorNote(_Strict):
    comment: str = Field(min_length=1, max_length=1000)


# ------------------------------------------------------------------ parsing
M = TypeVar("M", bound=BaseModel)
_FENCE = "```"


def _fenced_object(text: str) -> str | None:
    """The first fenced block holding a JSON object. Linear time: str.find only, no regex."""
    start = text.find(_FENCE)
    while start >= 0:
        end = text.find(_FENCE, start + len(_FENCE))
        if end < 0:
            return None
        body = text[start + len(_FENCE) : end]
        body = body.removeprefix("json").strip()
        if body.startswith("{") and body.endswith("}"):
            return body
        start = text.find(_FENCE, end + len(_FENCE))
    return None


def parse_model_json(text: str, model: type[M]) -> M:
    """Extract the JSON object from a model answer and validate it, or raise cleanly."""
    fenced = _fenced_object(text)
    if fenced is not None:
        candidate = fenced
    else:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise MalformedModelOutput(f"{model.__name__}: no JSON object in the model answer")
        candidate = text[start : end + 1]
    try:
        data = json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise MalformedModelOutput(f"{model.__name__}: invalid JSON ({exc.msg})") from exc
    except (ValueError, RecursionError) as exc:  # too-long integers, nesting too deep
        raise MalformedModelOutput(f"{model.__name__}: unusable JSON") from exc
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        # never echoes the (untrusted) key of an unexpected field; printable text only
        raise MalformedModelOutput(f"{model.__name__}: {describe_validation_error(exc)}") from exc
    except RecursionError as exc:
        raise MalformedModelOutput(f"{model.__name__}: nested too deeply") from exc
