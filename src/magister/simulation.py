"""Deterministic simulation: scripted model and a stepping clock."""

from __future__ import annotations

import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .errors import SimulationError
from .llm import LLMAdapter, LLMResponse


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


_MARK = "\u27e6"  # ⟦ opens every section marker; neutralised everywhere else
_SECTION_END = "\u27e6/section\u27e7"
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,30}$")


def _neutralise(text: str) -> str:
    return text.replace(_MARK, "[")


def compose_prompt(text: str, **sections: str) -> str:
    """Build a prompt with named sections that a `When(..., section=name)` can trust.

    Marker characters are neutralised in `text` and in every section body, so data placed in
    the prompt (a CSV cell, a document) can never open or forge a section. Put untrusted data
    in `text` and only what the condition is about (for example a reviewer's note) in a section.
    """
    parts = [_neutralise(text)]
    for name, body in sections.items():
        if not _NAME.match(name):
            raise SimulationError(f"invalid section name {name!r}")
        parts.append(f"{_MARK}section {name}\u27e7\n{_neutralise(body)}\n{_SECTION_END}")
    return "\n".join(parts)


def prompt_sections(prompt: str) -> dict[str, list[str]]:
    """Bodies of the sections in a prompt built by `compose_prompt` (linear scan)."""
    found: dict[str, list[str]] = {}
    opening = _MARK + "section "
    at = prompt.find(opening)
    while at >= 0:
        name_end = prompt.find("\u27e7", at)
        close = prompt.find(_SECTION_END, name_end)
        if name_end < 0 or close < 0:
            break
        name = prompt[at + len(opening) : name_end]
        found.setdefault(name, []).append(prompt[name_end + 2 : close - 1])
        at = prompt.find(opening, close + len(_SECTION_END))
    return found


@dataclass(frozen=True, init=False)
class When:
    """A conditional scripted answer: given only if the prompt contains every fragment.

    Lets a script prove that an agent's answer depends on what it was told (for example a
    reviewer's note) instead of replaying it blindly. With `section`, fragments are matched
    only inside the named section(s) of a prompt built with `compose_prompt`, so data placed
    elsewhere in the prompt cannot satisfy the condition. Without it the whole prompt is
    matched (never the system message). Invalid arguments raise SimulationError.
    """

    answer: str
    prompt_contains: tuple[str, ...]
    section: str | None

    def __init__(
        self, answer: str, prompt_contains: str | Sequence[str], *, section: str | None = None
    ) -> None:
        if not isinstance(answer, str):
            raise SimulationError("When needs a text answer")
        if isinstance(prompt_contains, str):
            fragments: tuple[object, ...] = (prompt_contains,)
        elif isinstance(prompt_contains, Sequence) and not isinstance(prompt_contains, bytes):
            fragments = tuple(prompt_contains)
        else:
            raise SimulationError("When needs prompt fragments as text")
        if not fragments or not all(isinstance(f, str) and f.strip() for f in fragments):
            raise SimulationError("When needs at least one fragment, each non-blank text")
        if section is not None and (not isinstance(section, str) or not _NAME.match(section)):
            raise SimulationError(f"invalid section name {section!r}")
        object.__setattr__(self, "answer", answer)
        object.__setattr__(self, "prompt_contains", tuple(str(f) for f in fragments))
        object.__setattr__(self, "section", section)

    def matches(self, prompt: str) -> bool:
        if self.section is None:
            haystack = prompt
        else:
            bodies = prompt_sections(prompt).get(self.section)
            if not bodies:
                return False
            haystack = "\n".join(bodies)
        return all(fragment in haystack for fragment in self.prompt_contains)


# A script entry: a plain answer, a conditional answer, or alternatives tried in order.
ScriptEntry = str | When | tuple[When, ...]


def _check_entry(station: str, n: int, entry: object) -> ScriptEntry:
    if isinstance(entry, (str, When)):
        return entry
    if isinstance(entry, (tuple, list)) and entry and all(isinstance(e, When) for e in entry):
        return tuple(entry)
    raise SimulationError(
        f"script entry #{n + 1} for station '{station}' must be text, a When or a non-empty "
        "sequence of When"
    )


class SimulatedLLM:
    """Replays scripted answers per station. No network, no keys, fully deterministic.

    Each call of a station uses that station's next entry. A conditional entry (`When`, or a
    tuple of alternatives) must match the prompt, or the call raises SimulationError: the
    simulator never falls back to an answer whose condition was not met.
    """

    provider = "simulated"
    simulated = True  # costs nothing real: exempt from the BudgetAware requirement

    def __init__(
        self,
        script: Mapping[str, Sequence[ScriptEntry]],
        *,
        model: str = "sim-1",
        model_version: str = "2026-12-03",
        cost_per_1k_tokens: float = 0.01,
        latency_ms: int = 120,
        fallback: Mapping[str, str] | None = None,
    ) -> None:
        if not isinstance(script, Mapping):
            raise SimulationError("a script maps station ids to lists of entries")
        self._script: dict[str, list[ScriptEntry]] = {}
        for station, entries in script.items():
            if not isinstance(station, str) or isinstance(entries, (str, bytes)):
                raise SimulationError(f"invalid script for station {station!r}")
            if not isinstance(entries, Sequence):
                raise SimulationError(f"invalid script for station {station!r}")
            self._script[station] = [_check_entry(station, n, e) for n, e in enumerate(entries)]
        # ADR 0028, decision 6: the answer a station gets once its script (if any) is used up,
        # so a line runs end to end with no script at all (the generic simulator).
        self._fallback: dict[str, str] = {}
        for station, text in (fallback or {}).items():
            if not isinstance(station, str) or not isinstance(text, str):
                raise SimulationError(f"invalid fallback answer for station {station!r}")
            self._fallback[station] = text
        self._used: dict[str, int] = {}
        self._model = model
        self._version = model_version
        self._cost = cost_per_1k_tokens
        self._latency = latency_ms
        self.cost_multiplier = 1.0  # chaos knob: raise it to simulate a cost spike
        # Demo pacing: wall-clock milliseconds each call really waits, so people watching a
        # Control Room in demo mode can see stations work (0, the default, never waits). Only
        # the wall clock changes: answers, costs and audit records (SimClock) stay the same.
        self.pace_ms = 0

    def fast_forward(self, used: Mapping[str, int]) -> None:
        """Skip the answers a restored run already received (station -> calls recorded in
        its audit chain), so it continues where it was (ADR 0013)."""
        for station, n in used.items():
            if isinstance(n, int) and not isinstance(n, bool) and n > 0:
                self._used[station] = max(self._used.get(station, 0), n)

    def routed(self, *, model: str | None, max_tokens: int | None) -> LLMAdapter:
        """The simulator for a station that names a model (ADR 0023): same script, same
        prices, its answers recorded as `<model>:<choice>` (`sim-1:small`). A scripted answer
        longer than the station's `max_tokens` (counted in words) fails the call, as a real
        model would have cut it: a rehearsal shows a limit set too tight."""
        if model is None and max_tokens is None:
            return self
        return _RoutedSimulatedLLM(self, model, max_tokens)

    def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse:
        return self._answer(system, prompt, station_id, self._model, None)

    def _answer(
        self, system: str, prompt: str, station_id: str, model: str, max_tokens: int | None
    ) -> LLMResponse:
        answers = self._script.get(station_id, [])
        n = self._used.get(station_id, 0)
        if n < len(answers):
            text = self._resolve(answers[n], prompt, station_id, n)
        elif station_id in self._fallback:
            text = self._fallback[station_id]
        else:
            raise SimulationError(f"no scripted answer #{n + 1} for station '{station_id}'")
        tokens_out = len(text.split())
        if max_tokens is not None and tokens_out > max_tokens:
            raise SimulationError(
                f"scripted answer #{n + 1} for station '{station_id}' has {tokens_out} words, "
                f"more than the station's max_tokens ({max_tokens})"
            )
        self._used[station_id] = n + 1
        if self.pace_ms > 0:
            time.sleep(self.pace_ms / 1000)
        tokens_in = len((system + " " + prompt).split())
        cost = round((tokens_in + tokens_out) / 1000 * self._cost * self.cost_multiplier, 8)
        return LLMResponse(
            text=text,
            provider=self.provider,
            model=model,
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
        for option in (entry,) if isinstance(entry, When) else entry:
            if option.matches(prompt):
                return option.answer
        raise SimulationError(
            f"scripted answer #{n + 1} for station '{station_id}' has no entry matching the prompt"
        )


class _RoutedSimulatedLLM:
    """One station's view of a `SimulatedLLM`: shares its script, its call counts and its
    chaos knob, so routing never changes which scripted answer comes next."""

    provider = "simulated"
    simulated = True

    def __init__(self, parent: SimulatedLLM, model: str | None, max_tokens: int | None) -> None:
        self._parent = parent
        self.model = parent._model if model is None else f"{parent._model}:{model}"
        self._max_tokens = max_tokens

    @property
    def max_tokens(self) -> int | None:
        return self._max_tokens

    def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse:
        return self._parent._answer(system, prompt, station_id, self.model, self._max_tokens)
