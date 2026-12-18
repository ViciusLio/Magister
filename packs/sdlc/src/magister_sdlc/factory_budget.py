"""The live worst case of `orchestrated_change` (ADR 0024 rules, ADR 0025 section 4).

The line has no AI station outside its orchestration: the master is a tool, and every model call
is a worker's or the supervisor's. Each kind's largest request is the core's formula (system +
`max_task_bytes` + `max_attachment_bytes` for a worker; system + `max_workers` x (`max_task_bytes`
+ `max_result_bytes`) for the supervisor), with `KIND_SYSTEM_BYTES` for the system message: the
kind's instructions, the answer's schema and the data markers, bounded at 4,000 bytes as in
docs/usecases/factory-that-built-magister.md. With `REFERENCE_PRICES` the engine computes
$2.81 per orchestration and $5.62 for the line (gate_architect may send it back once); the
pack's tests check those figures, and the docs copy them.

`LIVE_BUDGET_USD` is the owner's limit for this line (ADR 0024 item 5): $7.
"""

from __future__ import annotations

from typing import Any

from magister.budget import BoundRow, WorstCase, orchestration_table
from magister.budget import station_bounds as _station_bounds
from magister.budget import worst_case as _worst_case
from magister.line import LineDef
from magister.llm import LLMAdapter

from .factory import SYSTEMS

MASTER = "master"
SYSTEM_BYTES = 4_000  # a bound on each kind's system message (instructions + schema + markers)
KIND_SYSTEM_BYTES = {f"{MASTER}.{kind}": SYSTEM_BYTES for kind in SYSTEMS}
ASKS_PER_RUN = 1
JSON_REPAIRS = 1  # complete_structured's default
PROMPT_BYTES = 1  # no AI station outside the orchestration
LIVE_BUDGET_USD = 7.00
# The one copy of the prices the worst case is computed with: (provider, USD per 1M tokens in,
# out) per model tier of the line, from docs/models.md (read 2026-12-17; they change). `large`
# is a claude-sonnet-5-5 class model, `small` claude-haiku-5-5, `review` gemini-3.8-flash from
# 2027-01-01, on another provider for `different_provider_from`. Update them here only.
REFERENCE_PRICES: dict[str, tuple[str, float, float]] = {
    "large": ("anthropic", 2.0, 10.0),
    "small": ("anthropic", 0.10, 0.50),
    "review": ("google", 1.50, 7.50),
}

assert all(len(s.encode()) < SYSTEM_BYTES for s in SYSTEMS.values())  # noqa: S101


def bounds_table(line: LineDef, adapter: LLMAdapter) -> tuple[list[BoundRow], float]:
    """The per-kind bounds table and the worst case of one orchestration."""
    return orchestration_table(
        line,
        adapter,
        MASTER,
        asks_per_run=ASKS_PER_RUN,
        json_repairs=JSON_REPAIRS,
        kind_system_bytes=KIND_SYSTEM_BYTES,
    )


def worst_case(line: LineDef, adapter: LLMAdapter) -> WorstCase:
    """The worst case of one run: every orchestration the end gate may start."""
    return _worst_case(
        line,
        adapter,
        prompt_bytes=PROMPT_BYTES,
        asks_per_run=ASKS_PER_RUN,
        json_repairs=JSON_REPAIRS,
        kind_system_bytes=KIND_SYSTEM_BYTES,
    )


def station_bounds(line: LineDef, adapter: LLMAdapter) -> dict[str, dict[str, Any]]:
    """The per-kind table for `Engine.start(station_bounds=...)` (`master.<kind>`)."""
    return _station_bounds(
        line,
        adapter,
        prompt_bytes=PROMPT_BYTES,
        asks_per_run=ASKS_PER_RUN,
        json_repairs=JSON_REPAIRS,
        kind_system_bytes=KIND_SYSTEM_BYTES,
    )


__all__ = [
    "KIND_SYSTEM_BYTES",
    "LIVE_BUDGET_USD",
    "REFERENCE_PRICES",
    "bounds_table",
    "station_bounds",
    "worst_case",
]
