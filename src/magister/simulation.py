"""Deterministic simulation: scripted model and a stepping clock."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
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


@dataclass(frozen=True, init=False)
class When:
    """A conditional scripted answer: given only if the prompt contains every fragment.

    Lets a script prove that an agent's answer depends on what it was told (for example a
    reviewer's note) instead of replaying it blindly. Only the prompt is matched, not the
    system message.
    """

    answer: str
    prompt_contains: tuple[str, ...]

    def __init__(self, answer: str, prompt_contains: str | Sequence[str]) -> None:
        fragments = (
            (prompt_contains,) if isinstance(prompt_contains, str) else tuple(prompt_contains)
        )
        if not fragments or not all(fragments):
            raise ValueError("When needs at least one non-empty prompt fragment")
        object.__setattr__(self, "answer", answer)
        object.__setattr__(self, "prompt_contains", fragments)

    def matches(self, prompt: str) -> bool:
        return all(fragment in prompt for fragment in self.prompt_contains)


# A script entry: a plain answer, a conditional answer, or alternatives tried in order.
ScriptEntry = str | When | tuple[When, ...]


class SimulatedLLM:
    """Replays scripted answers per station. No network, no keys, fully deterministic.

    Each call of a station uses that station's next entry. A conditional entry (`When`, or a
    tuple of alternatives) must match the prompt, or the call raises SimulationError: the
    simulator never falls back to an answer whose condition was not met.
    """

    provider = "simulated"

    def __init__(
        self,
        script: Mapping[str, Sequence[ScriptEntry]],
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
        text = self._resolve(answers[n], prompt, station_id, n)
        self._used[station_id] = n + 1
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

    @staticmethod
    def _resolve(entry: ScriptEntry, prompt: str, station_id: str, n: int) -> str:
        if isinstance(entry, str):
            return entry
        options = (entry,) if isinstance(entry, When) else tuple(entry)
        for option in options:
            if not isinstance(option, When):
                raise SimulationError(f"invalid script entry #{n + 1} for station '{station_id}'")
            if option.matches(prompt):
                return option.answer
        raise SimulationError(
            f"scripted answer #{n + 1} for station '{station_id}' has no entry matching the prompt"
        )
