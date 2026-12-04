"""Model-agnostic LLM interface."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

# How `LLMResponse.cost_usd` was obtained (ADR 0007):
# - "priced":  tokens x a known price (free tiers are priced at 0), or the simulator's price;
# - "assumed": the model has no price; the provider's `assume_price` was used;
# - "cap":     no price at all; the call was charged the per-call cap.
COST_BASES = ("priced", "assumed", "cap")


@dataclass(frozen=True)
class LLMResponse:
    text: str
    provider: str
    model: str
    model_version: str
    tokens_in: int
    tokens_out: int
    cost_usd: float
    latency_ms: int
    cost_basis: str = "priced"


class LLMAdapter(Protocol):
    """Implemented by provider adapters (Claude, OpenAI, local) and by the simulator."""

    provider: str

    def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse: ...


@runtime_checkable
class BudgetAware(Protocol):
    """Optional: an adapter that can bound the cost of a call before making it (ADR 0007).

    The engine stops the line before a call when the worst case would exceed the run's budget
    or the provider's own cap. The simulator does not implement it.
    """

    def estimate_max_cost_usd(self, *, system: str, prompt: str) -> float: ...

    def remaining_budget_usd(self) -> float | None: ...
