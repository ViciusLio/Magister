"""The live run budget of this pack's line: the core's worst case (`magister.budget`) with this
pack's bounds. Every station is priced with the model it is routed to (ADR 0023): legal and
financial on `large`, technical and the inspector on `small`.

- `ASKS_PER_RUN`: each agent asks once per execution (plus JSON repairs).
- `MAX_PROMPT_CHARS`: the largest prompt this pack can send: the dossier (the intake refuses one
  above `MAX_DOSSIER_CHARS`) or the three reviews the inspector reads, plus the note section;
  the longest system message (instructions plus the answer's JSON Schema) is added to it.

The same terms bound a parallel step (ADR 0016): before the three reviewers start, the engine
reserves `ASKS_PER_RUN x (1 + JSON repairs)` calls of each, at this prompt size.
"""

from __future__ import annotations

from magister.budget import WorstCase, default_budget_usd
from magister.budget import max_model_calls as _max_model_calls
from magister.budget import worst_case as _worst_case
from magister.line import LineDef
from magister.llm import LLMAdapter

from .dossier import MAX_DOSSIER_CHARS
from .handlers import AGENT_SYSTEMS, live_system

__all__ = [
    "ASKS_PER_RUN",
    "WorstCase",
    "branch_calls",
    "default_budget_usd",
    "max_model_calls",
    "prompt_bytes",
    "worst_case",
]

ASKS_PER_RUN = 1
MAX_PROMPT_CHARS = MAX_DOSSIER_CHARS + 30_000  # the dossier, or three reviews, plus the note


def prompt_bytes() -> int:
    """The largest request: the longest system message plus `MAX_PROMPT_CHARS`."""
    system = max(len(live_system(s, m).encode()) for s, m in AGENT_SYSTEMS.values())
    return system + MAX_PROMPT_CHARS


def branch_calls(json_repairs: int) -> int:
    """The most calls one execution of an agent makes (the parallel step's admission)."""
    return ASKS_PER_RUN * (1 + json_repairs)


def max_model_calls(line: LineDef, json_repairs: int) -> int:
    return _max_model_calls(line, asks_per_run=ASKS_PER_RUN, json_repairs=json_repairs)


def worst_case(line: LineDef, adapter: LLMAdapter, json_repairs: int) -> WorstCase:
    """The worst case of one run of `line` with `adapter` (a model router, or one adapter)."""
    return _worst_case(
        line,
        adapter,
        prompt_bytes=prompt_bytes(),
        asks_per_run=ASKS_PER_RUN,
        json_repairs=json_repairs,
    )
