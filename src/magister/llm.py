"""Model-agnostic LLM interface."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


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


class LLMAdapter(Protocol):
    """Implemented by provider adapters (Claude, OpenAI, local) and by the simulator."""

    provider: str

    def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse: ...
