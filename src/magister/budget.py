"""The worst case of one live run, computed from the line (docs/models.md, "Line budgets").

A line's own `budget_usd` is the simulator's demo budget. A run with a real model needs a
budget that covers what the line can spend, or the engine stops a normal run before it ends:
it stops before any call whose worst case does not fit in what is left. Every live entry
point (the packs' `--live` demos, the Control Room's `live_lines`) therefore defaults to:

    worst case = sum over AI stations of
                 runs x asks per run x (1 + JSON repairs) x that station's per-call bound

- **Runs**: once, plus `max_retries` for every later gate that sends a rejection back to the
  station or to an earlier one. An edit at a gate re-runs nothing. A re-run after an Andon
  release is not counted: only a real manager releases a live run, granting budget then.
- **Per-call bound**: the adapter's own `estimate_max_cost_usd` for a request of
  `prompt_bytes` (one token per byte, answers as long as `max_tokens`), using the adapter
  the station really calls (ADR 0023: its own model and max_tokens, through the router).
  An adapter that cannot bound a call counts as free here; the engine refuses it anyway.
"""

from __future__ import annotations

from dataclasses import dataclass

from .engine import station_adapter
from .line import AI_KINDS, LineDef, StationKind
from .llm import BudgetAware, LLMAdapter

__all__ = ["WorstCase", "default_budget_usd", "max_model_calls", "runs_per_station", "worst_case"]


def runs_per_station(line: LineDef) -> dict[str, int]:
    """How often each AI station of `line` can run in one run."""
    runs: dict[str, int] = {}
    for at, st in enumerate(line.stations):
        if st.kind not in AI_KINDS:
            continue
        runs[st.id] = 1 + sum(
            gate.max_retries
            for gi, gate in enumerate(line.stations)
            if gate.kind is StationKind.GATE
            and gi > at
            and gate.on_reject != "end"
            and line.index_of(gate.on_reject) <= at
        )
    return runs


def max_model_calls(line: LineDef, *, asks_per_run: int = 1, json_repairs: int = 1) -> int:
    """The most model calls one run of `line` can make."""
    return sum(runs_per_station(line).values()) * asks_per_run * (1 + json_repairs)


@dataclass(frozen=True)
class WorstCase:
    calls: int
    total_usd: float
    max_call_usd: float  # the dearest single call

    def describe(self) -> str:
        return (
            f"worst case for this line: ${self.total_usd:.4f} "
            f"({self.calls} model calls, at most ${self.max_call_usd:.4f} each)"
        )


def worst_case(
    line: LineDef,
    adapter: LLMAdapter,
    *,
    prompt_bytes: int,
    asks_per_run: int = 1,
    json_repairs: int = 1,
) -> WorstCase:
    """The worst case of one run of `line` with `adapter` (a model router, or one adapter)."""
    prompt = "x" * prompt_bytes
    calls_per_run = asks_per_run * (1 + json_repairs)
    total = 0.0
    dearest = 0.0
    for station_id, runs in runs_per_station(line).items():
        each = station_adapter(adapter, line, station_id)
        per_call = 0.0
        if isinstance(each, BudgetAware):
            per_call = float(each.estimate_max_cost_usd(system="", prompt=prompt))
        total += runs * calls_per_run * per_call
        dearest = max(dearest, per_call)
    return WorstCase(
        calls=max_model_calls(line, asks_per_run=asks_per_run, json_repairs=json_repairs),
        total_usd=round(total, 6),
        max_call_usd=dearest,
    )


def default_budget_usd(worst: WorstCase) -> float:
    """The run budget that covers `worst`: a hair above, so float sums never stop the last
    call."""
    return round(worst.total_usd + 0.0001, 4)
