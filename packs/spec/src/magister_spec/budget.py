"""The live run budget, computed from the line instead of guessed.

Worst case = the most model calls the line can make x the most one call can be charged.

- Calls: every agent station runs once, plus once more for each rejection a gate may send back
  to it or to an earlier station (`max_retries`); each run is one call plus at most
  `json_repairs` repair calls. An edit at a gate does not re-run anything.
- Per call: the adapter's own worst case (`estimate_max_cost_usd`) for the largest prompt this
  pack can send: every input is bounded by the pack's schemas, so `MAX_PROMPT_CHARS` covers the
  request, the questions, the answers, the reviewers' notes and a repair. A provider without
  prices is charged its per-call cap whatever the prompt (docs/models.md).
"""

from __future__ import annotations

from dataclasses import dataclass

from magister.line import AI_KINDS, LineDef, StationKind
from magister.llm import BudgetAware

from .handlers import AGENT_SYSTEMS, live_system

# Upper bound of one prompt, in characters (the spec prompt is the largest, about 75k at the
# schema limits; a repair adds the invalid answer, at most 2k).
MAX_PROMPT_CHARS = 100_000


def max_model_calls(line: LineDef, json_repairs: int) -> int:
    """The most model calls one run of `line` can make."""
    total = 0
    for at, st in enumerate(line.stations):
        if st.kind not in AI_KINDS:
            continue
        runs = 1
        for gi, gate in enumerate(line.stations):
            if gate.kind is not StationKind.GATE or gate.on_reject == "end" or gi <= at:
                continue
            if line.index_of(gate.on_reject) <= at:  # a rejection there re-runs this station
                runs += gate.max_retries
        total += runs * (1 + json_repairs)
    return total


@dataclass(frozen=True)
class WorstCase:
    calls: int
    per_call_usd: float

    @property
    def total_usd(self) -> float:
        return round(self.calls * self.per_call_usd, 6)

    def describe(self) -> str:
        return (
            f"worst case for this line: ${self.total_usd:.4f} "
            f"({self.calls} model calls x ${self.per_call_usd:.4f} each at most)"
        )


def worst_case(line: LineDef, adapter: object, json_repairs: int) -> WorstCase:
    """The line's worst case with this adapter. An adapter that cannot bound a call is refused
    by the engine anyway; here it counts as free so the caller can still report the calls."""
    per_call = 0.0
    if isinstance(adapter, BudgetAware):
        prompt = "x" * MAX_PROMPT_CHARS
        for system, model in AGENT_SYSTEMS.values():
            per_call = max(
                per_call,
                float(
                    adapter.estimate_max_cost_usd(system=live_system(system, model), prompt=prompt)
                ),
            )
    return WorstCase(calls=max_model_calls(line, json_repairs), per_call_usd=per_call)
