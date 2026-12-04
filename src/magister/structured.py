"""Structured (JSON) answers from a model: extraction, validation and a bounded repair.

Model output is untrusted data. These helpers only ever *parse* it: nothing is executed or
evaluated. A repair is an ordinary model call through the same client, so in a run it is
budget-checked by the engine and audited as an extra `llm.call` with `purpose: json_repair`
(ADR 0007).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from .errors import MagisterError
from .llm import LLMResponse
from .simulation import compose_prompt

T = TypeVar("T")
M = TypeVar("M", bound=BaseModel)

MAX_ANSWER_CHARS = 1_000_000  # larger answers are refused before any parsing
MAX_REPAIRS = 3
_ECHO_CHARS = 2_000  # how much of an invalid answer is shown back to the model
_FENCE = re.compile(r"```(?:json|JSON)?[ \t]*\r?\n(.*?)```", re.DOTALL)
_decoder = json.JSONDecoder()


class StructuredOutputError(MagisterError):
    """The model did not produce a valid structured answer, even after the allowed repairs."""


class _Client(Protocol):
    def complete(self, *, system: str, prompt: str, purpose: str | None = None) -> LLMResponse: ...


def extract_json_object(text: str) -> dict[str, Any]:
    """The JSON object in a model answer: a fenced ```json block first, else the first
    balanced object that decodes. Raises ValueError when there is none."""
    if not isinstance(text, str):
        raise ValueError("the model answer is not text")
    if len(text) > MAX_ANSWER_CHARS:
        raise ValueError(f"the model answer is longer than {MAX_ANSWER_CHARS} characters")
    for block in _FENCE.findall(text):
        try:
            value = json.loads(block)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    at = text.find("{")
    tries = 0
    while at >= 0 and tries < 200:  # bounded: a hostile answer full of braces stays cheap
        tries += 1
        try:
            value, _ = _decoder.raw_decode(text, at)
        except json.JSONDecodeError:
            at = text.find("{", at + 1)
            continue
        if isinstance(value, dict):
            return value
        at = text.find("{", at + 1)
    raise ValueError("no JSON object in the model answer")


def parse_json_model(text: str, model: type[M]) -> M:
    """Extract and validate against a pydantic model; ValueError with a short reason."""
    data = extract_json_object(text)
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"]) or "root"
        raise ValueError(f"{model.__name__}: {where}: {first['msg']}") from None


def complete_structured(
    llm: _Client,
    *,
    system: str,
    prompt: str,
    parse: Callable[[str], T],
    repairs: int = 1,
) -> tuple[T, LLMResponse]:
    """Ask the model, parse its answer, and on a parse error ask again at most `repairs` times.

    `parse` raises ValueError (or a subclass) on invalid answers. With `repairs=0` the first
    error is raised unchanged; after at least one repair a StructuredOutputError is raised.
    """
    if not 0 <= repairs <= MAX_REPAIRS:
        raise MagisterError(f"repairs must be between 0 and {MAX_REPAIRS}")
    reply = llm.complete(system=system, prompt=prompt)
    for attempt in range(repairs + 1):
        try:
            return parse(reply.text), reply
        except ValueError as exc:
            error = str(exc)[:300]
            if attempt == repairs:
                if repairs == 0:
                    raise
                raise StructuredOutputError(
                    f"invalid structured answer after {repairs} repair(s): {error}"
                ) from None
        # The original prompt is kept as it was (its own sections intact); the repair note and
        # the invalid answer go in new sections whose markers are neutralised.
        repair_prompt = prompt + compose_prompt(
            "",
            repair=(
                "Your previous answer could not be used: "
                f"{error}\nAnswer again with exactly one JSON object as the instructions say, "
                "and nothing else."
            ),
            previous_answer=reply.text[:_ECHO_CHARS],
        )
        reply = llm.complete(system=system, prompt=repair_prompt, purpose="json_repair")
    raise AssertionError("unreachable")  # pragma: no cover
