"""Deterministic simulation: scripted model and a stepping clock."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone

from .errors import SimulationError
from .llm import LLMResponse


class SimClock:
    """A clock that advances a fixed step on every reading, so runs are reproducible."""

    def __init__(
        self,
        start: datetime = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc),
        step: timedelta = timedelta(seconds=1),
    ) -> None:
        self._now = start
        self._step = step

    def __call__(self) -> datetime:
        now = self._now
        self._now += self._step
        return now


class SimulatedLLM:
    """Replays scripted answers per station. No network, no keys, fully deterministic."""

    provider = "simulated"

    def __init__(
        self,
        script: Mapping[str, Sequence[str]],
        *,
        model: str = "sim-1",
        model_version: str = "2026-12-03",
        cost_per_1k_tokens: float = 0.01,
        latency_ms: int = 120,
    ) -> None:
        self._script = {k: list(v) for k, v in script.items()}
        self._used: dict[str, int] = {}
        self._model = model
        self._version = model_version
        self._cost = cost_per_1k_tokens
        self._latency = latency_ms
        self.cost_multiplier = 1.0  # chaos knob: raise it to simulate a cost spike

    def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse:
        answers = self._script.get(station_id, [])
        n = self._used.get(station_id, 0)
        if n >= len(answers):
            raise SimulationError(f"no scripted answer #{n + 1} for station '{station_id}'")
        self._used[station_id] = n + 1
        text = answers[n]
        tokens_in = len((system + " " + prompt).split())
        tokens_out = len(text.split())
        cost = round((tokens_in + tokens_out) / 1000 * self._cost * self.cost_multiplier, 8)
        return LLMResponse(
            text=text,
            provider=self.provider,
            model=self._model,
            model_version=self._version,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=cost,
            latency_ms=self._latency,
        )
