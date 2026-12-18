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
    usage_reported: bool = True  # False: missing or implausible usage, charged at worst case
    estimate_exceeded: bool = False  # True: the reported usage cost more than the worst case


class LLMAdapter(Protocol):
    """Implemented by provider adapters (Claude, OpenAI, local) and by the simulator.

    In a line with a budget, an adapter must either implement `BudgetAware` or declare
    `simulated = True` (it costs nothing real): otherwise the engine refuses the call, because
    it could not bound its cost (ADR 0007).
    """

    provider: str

    def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse: ...


@runtime_checkable
class BudgetAware(Protocol):
    """Optional: an adapter that can bound the cost of a call before making it (ADR 0007).

    The engine stops the line before a call when the worst case would exceed the run's budget
    or the provider's own cap. The simulator does not implement it.
    """

    def estimate_max_cost_usd(self, *, system: str, prompt: str) -> float:
        """The most one attempt of this call can be charged."""
        ...

    def remaining_budget_usd(self) -> float | None:
        """What the adapter's own cap still allows (None: no cap)."""
        ...

    def complete_bounded(
        self, *, system: str, prompt: str, station_id: str, max_cost_usd: float | None
    ) -> LLMResponse:
        """`complete`, starting no attempt whose worst case would exceed `max_cost_usd`."""
        ...


@runtime_checkable
class ModelRouting(Protocol):
    """Optional: an adapter that hands out one adapter per model choice (ADR 0023).

    The engine asks it for the adapter of each AI station that names a `model` or
    `max_tokens` (its own or the line's default). The adapter returned is a full adapter in
    its own right: the budget worst case, the provider cap and the `llm.call` record all come
    from it, so they use that station's model price and max tokens. `model=None` means the
    router's default model; `max_tokens=None` the provider's configured limit.
    """

    def routed(self, *, model: str | None, max_tokens: int | None) -> LLMAdapter: ...
