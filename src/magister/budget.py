"""The worst case of one live run, computed from the line (docs/models.md, "Line budgets").

A line's own `budget_usd` is the simulator's demo budget. A run with a real model needs a
budget that covers what the line can spend, or the engine stops a normal run before it ends:
it stops before any call whose worst case does not fit in what is left. Every live entry
point (the packs' `--live` demos, the Control Room's `live_lines`) therefore defaults to:

    worst case = sum over AI stations of
                 runs x asks per run x (1 + JSON repairs) x that station's per-call bound

- **Runs**: once, plus `max_retries` for every later gate that sends a rejection back to the
  station or to an earlier one. An evaluated station (ADR 0027) makes up to
  `1 + max_auto_retries` attempts in each of those runs (`attempts_per_station`). An edit at
  a gate re-runs nothing. A re-run after an Andon release is not counted: only a real manager
  releases a live run, granting budget then.
- **Per-call bound**: the adapter's own `estimate_max_cost_usd` for a request of
  `prompt_bytes` (one token per byte, answers as long as `max_tokens`), using the adapter
  the station really calls (ADR 0023: its own model and max_tokens, through the router).
  A pack whose stations send requests of very different sizes may give a station its own
  limit (`station_prompt_bytes`). An adapter that cannot bound a call counts as free here;
  the engine refuses it anyway.

`station_bounds` gives the same terms per station, the table `Engine.start` takes for a line
with parallel groups (ADR 0016, question 9): each member's share of a parallel step is its
per-call bound times its calls per execution.

**Orchestrations (ADR 0025, section 4).** A master station adds, per orchestration:

- master: (`max_rounds` x `max_plan_attempts` + 1) calls x asks x (1 + repairs) x its per-call
  bound, 0 for a tool master. Its largest request: its system message + `max_input_bytes` + the
  last wave's results (`max_workers` x `max_result_bytes`) + the digest (`max_tasks` x 1,000) +
  the plan history (`max_tasks` x `max_task_bytes`);
- workers: per kind, its effective cap x asks x (1 + repairs) x its per-call bound at its system
  message + `max_task_bytes` + `max_attachment_bytes`; the sum capped at `max_tasks` x the
  dearest kind;
- supervisor: one call set per wave at its system message + `max_workers` x (`max_task_bytes` +
  `max_result_bytes`). Waves: `max_rounds`, or with a results gate (a rejected wave is planned
  again in the same round) `max_rounds` x `max_plan_attempts`, never more than `max_tasks`;

all of it times the runs of the master (an end-gate send-back starts the orchestration again
with its counters reset: question 14). System message sizes come from the pack
(`kind_system_bytes`, keys `<master>` and `<master>.<kind>`); the bounds table of a line is
`orchestration_table`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .engine import kind_adapter, station_adapter
from .evaluation import auto_attempts, retry_prompt_bytes
from .line import AI_KINDS, LineDef, StationKind
from .llm import BudgetAware, LLMAdapter

__all__ = [
    "BoundRow",
    "WorstCase",
    "attempts_per_station",
    "default_budget_usd",
    "max_model_calls",
    "orchestration_table",
    "runs_per_station",
    "station_bounds",
    "worst_case",
]


def _runs_at(line: LineDef, at: int) -> int:
    return 1 + sum(
        gate.max_retries
        for gi, gate in enumerate(line.stations)
        if gate.kind is StationKind.GATE
        and gi > at
        and gate.on_reject != "end"
        and line.index_of(gate.on_reject) <= at
    )


def runs_per_station(line: LineDef) -> dict[str, int]:
    """How often each AI station of `line` can run in one run."""
    return {st.id: _runs_at(line, at) for at, st in enumerate(line.stations) if st.kind in AI_KINDS}


def orchestration_runs(line: LineDef) -> dict[str, int]:
    """How often each master of `line` can orchestrate in one run (ADR 0025, question 14)."""
    return {
        st.id: _runs_at(line, at)
        for at, st in enumerate(line.stations)
        if st.orchestrates is not None
    }


def _repairs(
    station_id: str, json_repairs: int, station_json_repairs: Mapping[str, int] | None
) -> int:
    return (station_json_repairs or {}).get(station_id, json_repairs)


def attempts_per_station(line: LineDef) -> dict[str, int]:
    """How many attempts each AI station of `line` can make in one run: its runs times the
    attempts of one execution (1 + max_auto_retries for an evaluated station, ADR 0027). The
    multiplication is the bound: every human rejection and every automatic retry can happen."""
    return {sid: runs * auto_attempts(line, sid) for sid, runs in runs_per_station(line).items()}


def max_model_calls(
    line: LineDef,
    *,
    asks_per_run: int = 1,
    json_repairs: int = 1,
    station_json_repairs: Mapping[str, int] | None = None,
) -> int:
    """The most model calls one run of `line` can make. `station_json_repairs` gives a
    station its own number of repairs (ADR 0028: a prompt agent's `repairs`)."""
    calls = sum(
        attempts * asks_per_run * (1 + _repairs(sid, json_repairs, station_json_repairs))
        for sid, attempts in attempts_per_station(line).items()
    )
    for sid, runs in orchestration_runs(line).items():
        calls += runs * sum(
            r.calls for r in _orchestration_calls(line, sid, asks_per_run, json_repairs)
        )
    return calls


@dataclass(frozen=True)
class BoundRow:
    """One line of an orchestration's bounds table: who calls, the per-call bound, the calls of
    one orchestration and their worst case (`total_usd`, before the cap on all workers)."""

    who: str  # `<master>`, `<master>.<kind>`
    role: str  # master, worker, supervisor
    prompt_bytes: int
    per_call_usd: float
    calls: int
    total_usd: float


def _orchestration_calls(
    line: LineDef, sid: str, asks_per_run: int, json_repairs: int
) -> list[BoundRow]:
    """The rows of one orchestration without prices (prompt sizes without system messages)."""
    st = line.station(sid)
    orch = st.orchestrates
    assert orch is not None  # noqa: S101
    per = asks_per_run * (1 + json_repairs)
    rows: list[BoundRow] = []
    master_calls = 0 if st.kind not in AI_KINDS else (orch.max_rounds * orch.max_plan_attempts + 1)
    master_prompt = (
        (orch.max_input_bytes or 0)
        + orch.max_workers * orch.max_result_bytes
        + orch.max_tasks * 1_000
        + orch.max_tasks * orch.max_task_bytes
    )
    rows.append(BoundRow(sid, "master", master_prompt, 0.0, master_calls * per, 0.0))
    for w in orch.dispatchable():
        if w.station_kind not in AI_KINDS:
            continue
        rows.append(
            BoundRow(
                f"{sid}.{w.kind}",
                "worker",
                orch.max_task_bytes + orch.max_attachment_bytes,
                0.0,
                orch.effective_cap(w.kind) * per,
                0.0,
            )
        )
    if orch.supervisor is not None:
        waves = orch.max_rounds * (orch.max_plan_attempts if orch.results_gate else 1)
        rows.append(
            BoundRow(
                f"{sid}.{orch.supervisor}",
                "supervisor",
                orch.max_workers * (orch.max_task_bytes + orch.max_result_bytes),
                0.0,
                min(waves, orch.max_tasks) * per,
                0.0,
            )
        )
    return rows


def orchestration_table(
    line: LineDef,
    adapter: LLMAdapter,
    station_id: str,
    *,
    asks_per_run: int = 1,
    json_repairs: int = 1,
    kind_system_bytes: Mapping[str, int] | None = None,
) -> tuple[list[BoundRow], float]:
    """The bounds table of master `station_id` (ADR 0025, section 4) and the worst case of one
    orchestration (the workers' sum capped at `max_tasks` x the dearest kind)."""
    orch = line.station(station_id).orchestrates
    assert orch is not None  # noqa: S101
    sizes = kind_system_bytes or {}
    per = asks_per_run * (1 + json_repairs)
    rows: list[BoundRow] = []
    for row in _orchestration_calls(line, station_id, asks_per_run, json_repairs):
        size = row.prompt_bytes + sizes.get(row.who, 0)
        if row.calls == 0:
            price = 0.0
        elif row.role == "master":
            price = _per_call(line, adapter, station_id, size, None)
        else:
            kind = row.who.split(".", 1)[1]
            routed = kind_adapter(adapter, line, station_id, kind)
            price = (
                float(routed.estimate_max_cost_usd(system="", prompt="x" * size))
                if isinstance(routed, BudgetAware)
                else 0.0
            )
        rows.append(
            BoundRow(row.who, row.role, size, price, row.calls, round(price * row.calls, 6))
        )
    workers = [r for r in rows if r.role == "worker"]
    cap = orch.max_tasks * per * max((r.per_call_usd for r in workers), default=0.0)
    total = sum(r.total_usd for r in rows if r.role != "worker")
    total += min(sum(r.total_usd for r in workers), cap)
    return rows, round(total, 6)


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


def _per_call(
    line: LineDef,
    adapter: LLMAdapter,
    station_id: str,
    prompt_bytes: int,
    station_prompt_bytes: Mapping[str, int] | None,
) -> float:
    # An evaluated station's retry also shows its previous attempt and the notes (ADR 0027).
    size = (station_prompt_bytes or {}).get(station_id, prompt_bytes) + retry_prompt_bytes(
        line, station_id
    )
    each = station_adapter(adapter, line, station_id)
    if not isinstance(each, BudgetAware):
        return 0.0
    return float(each.estimate_max_cost_usd(system="", prompt="x" * size))


def station_bounds(
    line: LineDef,
    adapter: LLMAdapter,
    *,
    prompt_bytes: int,
    asks_per_run: int = 1,
    json_repairs: int = 1,
    station_prompt_bytes: Mapping[str, int] | None = None,
    kind_system_bytes: Mapping[str, int] | None = None,
    station_json_repairs: Mapping[str, int] | None = None,
) -> dict[str, dict[str, Any]]:
    """Per AI station of `line`: its per-call bound with the adapter it is routed to and its
    calls per execution, the table `Engine.start(station_bounds=...)` takes (ADR 0016). An
    evaluated station's execution counts all its automatic attempts (ADR 0027). Per AI
    worker kind of a master (`<master>.<kind>`, ADR 0025 rule 9): its per-call bound at its
    largest request and its calls per task."""
    calls = asks_per_run * (1 + json_repairs)
    table = {
        sid: {
            "per_call_usd": round(
                _per_call(line, adapter, sid, prompt_bytes, station_prompt_bytes), 8
            ),
            "calls": asks_per_run
            * (1 + _repairs(sid, json_repairs, station_json_repairs))
            * auto_attempts(line, sid),
        }
        for sid in runs_per_station(line)
    }
    for sid in orchestration_runs(line):
        rows, _ = orchestration_table(
            line,
            adapter,
            sid,
            asks_per_run=asks_per_run,
            json_repairs=json_repairs,
            kind_system_bytes=kind_system_bytes,
        )
        for row in rows:
            if row.role != "master":
                table[row.who] = {"per_call_usd": round(row.per_call_usd, 8), "calls": calls}
    return table


def worst_case(
    line: LineDef,
    adapter: LLMAdapter,
    *,
    prompt_bytes: int,
    asks_per_run: int = 1,
    json_repairs: int = 1,
    station_prompt_bytes: Mapping[str, int] | None = None,
    kind_system_bytes: Mapping[str, int] | None = None,
    station_json_repairs: Mapping[str, int] | None = None,
) -> WorstCase:
    """The worst case of one run of `line` with `adapter` (a model router, or one adapter),
    orchestrations included (ADR 0025)."""
    total = 0.0
    dearest = 0.0
    for station_id, runs in attempts_per_station(line).items():
        per_call = _per_call(line, adapter, station_id, prompt_bytes, station_prompt_bytes)
        repairs = _repairs(station_id, json_repairs, station_json_repairs)
        total += runs * asks_per_run * (1 + repairs) * per_call
        dearest = max(dearest, per_call)
    for station_id, runs in orchestration_runs(line).items():
        rows, one = orchestration_table(
            line,
            adapter,
            station_id,
            asks_per_run=asks_per_run,
            json_repairs=json_repairs,
            kind_system_bytes=kind_system_bytes,
        )
        total += runs * one
        dearest = max([dearest, *(r.per_call_usd for r in rows if r.calls)])
    return WorstCase(
        calls=max_model_calls(
            line,
            asks_per_run=asks_per_run,
            json_repairs=json_repairs,
            station_json_repairs=station_json_repairs,
        ),
        total_usd=round(total, 6),
        max_call_usd=dearest,
    )


def default_budget_usd(worst: WorstCase) -> float:
    """The run budget that covers `worst`: a hair above, so float sums never stop the last
    call."""
    return round(worst.total_usd + 0.0001, 4)
