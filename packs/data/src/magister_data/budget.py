"""The live run budget, computed from the line instead of guessed.

Duplicated on purpose from `magister_spec.budget` (and `magister_pm.budget`): packs do not
depend on each other, and the core has no such helper yet. Keep them in step (or move one
into the core).

Worst case = the most model calls the line can make x the most one call can be charged.

- Calls: every agent station runs once, plus once more for each rejection a gate may send back
  to it or to an earlier station (`max_retries`); each run asks the model once (`ASKS_PER_RUN`),
  one call plus at most `json_repairs` repair calls. An edit at a gate does not re-run anything.
  A station re-run after an Andon release is not counted: on a live run only a real manager
  releases the Andon, and the release itself grants extra budget.
- Per call: the largest worst case (`estimate_max_cost_usd`) among the adapters the stations
  call (each station's own model and max_tokens, ADR 0023), for a prompt of `MAX_PROMPT_CHARS`.
  A provider without prices is charged its per-call cap whatever the prompt,
  so this is exact there. With prices, exports large enough to make a longer prompt cost more
  per call than computed: the engine still checks every call against the budget and stops the
  run before it (exit 3), it never overspends.
"""

from __future__ import annotations

from dataclasses import dataclass

from magister.engine import station_adapter
from magister.line import AI_KINDS, LineDef, StationKind
from magister.llm import BudgetAware, ModelRouting

from .handlers import AGENT_SYSTEMS, live_system

ASKS_PER_RUN = 1
MAX_PROMPT_CHARS = 200_000  # the demo's prompts are far smaller; see the docstring


def max_model_calls(line: LineDef, json_repairs: int, asks_per_run: int = ASKS_PER_RUN) -> int:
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
        total += runs * asks_per_run * (1 + json_repairs)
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
    """The line's worst case with this adapter (an adapter that cannot bound a call counts as
    free here; the engine refuses it under a budget anyway)."""
    per_call = 0.0
    prompt = "x" * MAX_PROMPT_CHARS
    # ADR 0023: a station that names a model is charged at that model's price and max_tokens,
    # so each station's own adapter counts (the most expensive one bounds every call).
    adapters = [adapter]
    if isinstance(adapter, ModelRouting):
        adapters += [
            station_adapter(adapter, line, st.id)  # type: ignore[arg-type]
            for st in line.stations
            if st.kind in AI_KINDS
        ]
    for each in adapters:
        if not isinstance(each, BudgetAware):
            continue
        for system, model in AGENT_SYSTEMS.values():
            estimate = each.estimate_max_cost_usd(system=live_system(system, model), prompt=prompt)
            per_call = max(per_call, float(estimate))
    return WorstCase(calls=max_model_calls(line, json_repairs), per_call_usd=per_call)
