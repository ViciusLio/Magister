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
        except (ValueError, RecursionError):  # JSONDecodeError, too-long ints, deep nesting
            continue
        if isinstance(value, dict):
            return value
    at = text.find("{")
    tries = 0
    while at >= 0 and tries < 200:  # bounded: a hostile answer full of braces stays cheap
        tries += 1
        try:
            value, _ = _decoder.raw_decode(text, at)
        except (ValueError, RecursionError):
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
        raise ValueError(f"{model.__name__}: {describe_validation_error(exc)}") from None
    except RecursionError:
        raise ValueError(f"{model.__name__}: the answer is nested too deeply") from None


def describe_validation_error(exc: ValidationError) -> str:
    """The first problem, without echoing what the model wrote: an unexpected field is named
    by where it is, not by its (untrusted) key, and the text is made printable."""
    first = exc.errors()[0]
    loc = [str(p) for p in first["loc"]]
    if first.get("type") == "extra_forbidden" and loc:
        loc = [*loc[:-1], "<unexpected field>"]
    where = ".".join(loc) or "root"
    return printable_text(f"{where}: {first['msg']}", 200)


def printable_text(text: str, limit: int) -> str:
    """Control, format (bidi) and lone surrogate characters become '?'; then shortened."""
    out = "".join(
        ch if ch.isprintable() and not 0xD800 <= ord(ch) <= 0xDFFF else "?" for ch in text
    )
    return out[:limit]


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
    if isinstance(repairs, bool) or not isinstance(repairs, int) or not 0 <= repairs <= MAX_REPAIRS:
        raise MagisterError(f"repairs must be between 0 and {MAX_REPAIRS}")
    reply = llm.complete(system=system, prompt=prompt)
    for attempt in range(repairs + 1):
        try:
            return parse(reply.text), reply
        except (ValueError, RecursionError) as exc:
            if isinstance(exc, RecursionError):
                exc = ValueError("the answer is nested too deeply")
            error = printable_text(str(exc), 300)
            if attempt == repairs:
                if repairs == 0:
                    raise exc from None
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
            previous_answer=printable_text(reply.text, _ECHO_CHARS),
        )
        reply = llm.complete(system=system, prompt=repair_prompt, purpose="json_repair")
    raise AssertionError("unreachable")  # pragma: no cover
