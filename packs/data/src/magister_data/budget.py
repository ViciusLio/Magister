"""The live run budget of this pack's line: the core's worst case (`magister.budget`) with this
pack's bounds. Every station is priced with the model it is routed to (ADR 0023).

- `ASKS_PER_RUN`: how often one run of an agent asks the model.
- `MAX_PROMPT_CHARS`: the largest prompt this pack sends. A live run always works on the
  generated exports: twice its largest request, rounded up (tests/test_data_line_budget.py checks
  it); the longest live system message (instructions plus the answer's JSON
  Schema) is added to it.

A provider without prices is charged its per-call cap whatever the prompt, so the worst case is
exact there. With prices it is an upper bound: one token per byte, every answer as long as
`max_tokens`, every gate retry and JSON repair used. The engine still checks every call against
the run budget and stops the run before it (exit 3); it never overspends.
"""

from __future__ import annotations

from magister.budget import WorstCase, default_budget_usd
from magister.budget import max_model_calls as _max_model_calls
from magister.budget import worst_case as _worst_case
from magister.line import LineDef
from magister.llm import LLMAdapter

from .handlers import AGENT_SYSTEMS, live_system

__all__ = ["WorstCase", "default_budget_usd", "max_model_calls", "prompt_bytes", "worst_case"]

ASKS_PER_RUN = 1
MAX_PROMPT_CHARS = 14_000


def prompt_bytes() -> int:
    """The largest request: the longest live system message plus `MAX_PROMPT_CHARS`."""
    system = max(len(live_system(s, m).encode()) for s, m in AGENT_SYSTEMS.values())
    return system + MAX_PROMPT_CHARS


def max_model_calls(line: LineDef, json_repairs: int, asks_per_run: int = ASKS_PER_RUN) -> int:
    """The most model calls one run of `line` can make."""
    return _max_model_calls(line, asks_per_run=asks_per_run, json_repairs=json_repairs)


def worst_case(line: LineDef, adapter: LLMAdapter, json_repairs: int) -> WorstCase:
    """The worst case of one run of `line` with `adapter` (a model router, or one adapter)."""
    return _worst_case(
        line,
        adapter,
        prompt_bytes=prompt_bytes(),
        asks_per_run=ASKS_PER_RUN,
        json_repairs=json_repairs,
    )
