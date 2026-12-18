"""The live run budget of this pack's line: the core's worst case (`magister.budget`) with this
pack's bounds. Every station is priced with the model it is routed to (ADR 0023): legal and
financial on `large`, technical and the inspector on `small`.

- `ASKS_PER_RUN`: each agent asks once per execution (plus JSON repairs).
- Each agent's largest request (`station_prompt_bytes`): its intake limit (the intake refuses a
  section above it, `dossier.SECTION_LIMITS`; the inspector reads at most
  `dossier.CROSS_CHECK_LIMIT`), plus its system message (instructions and the answer's JSON
  Schema) and room for the reviewers' notes (`NOTE_BYTES`).
- `LIVE_BUDGET_USD`: the owner's live demo budget, $3 a run (docs/usecases/parallel-agents.md),
  above the worst case, so a normal run never stops at the budget Andon.

The same terms make the per-station table `Engine.start` takes for the parallel step (ADR 0016,
question 9): each reviewer's share is its per-call bound times `ASKS_PER_RUN x (1 + repairs)`.
"""

from __future__ import annotations

from typing import Any

from magister.budget import WorstCase, default_budget_usd
from magister.budget import max_model_calls as _max_model_calls
from magister.budget import station_bounds as _station_bounds
from magister.budget import worst_case as _worst_case
from magister.line import LineDef
from magister.llm import LLMAdapter

from .dossier import CROSS_CHECK_LIMIT, SECTION_LIMITS
from .handlers import AGENT_SYSTEMS, live_system

__all__ = [
    "ASKS_PER_RUN",
    "LIVE_BUDGET_USD",
    "MAX_LIVE_BUDGET_USD",
    "NOTE_BYTES",
    "WorstCase",
    "default_budget_usd",
    "max_model_calls",
    "prompt_bytes",
    "station_bounds",
    "station_prompt_bytes",
    "worst_case",
]

ASKS_PER_RUN = 1
NOTE_BYTES = 4_000  # the rejection notes a reviewer gets back, and the prompt's framing
LIVE_BUDGET_USD = 3.00
MAX_LIVE_BUDGET_USD = 7.00  # the most the owner allows a live demo run to spend


def station_prompt_bytes() -> dict[str, int]:
    """Each agent's largest request, in bytes."""
    limits = {**SECTION_LIMITS, "cross_check": CROSS_CHECK_LIMIT}
    return {
        station: limits[station] + len(live_system(system, model).encode()) + NOTE_BYTES
        for station, (system, model) in AGENT_SYSTEMS.items()
    }


def prompt_bytes() -> int:
    """The largest request of any agent of the line."""
    return max(station_prompt_bytes().values())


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
        station_prompt_bytes=station_prompt_bytes(),
    )


def station_bounds(
    line: LineDef, adapter: LLMAdapter, json_repairs: int
) -> dict[str, dict[str, Any]]:
    """The per-station table for `Engine.start(station_bounds=...)` (ADR 0016)."""
    return _station_bounds(
        line,
        adapter,
        prompt_bytes=prompt_bytes(),
        asks_per_run=ASKS_PER_RUN,
        json_repairs=json_repairs,
        station_prompt_bytes=station_prompt_bytes(),
    )
