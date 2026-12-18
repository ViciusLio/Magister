"""The live budget of this line covers its worst case (docs/models.md, "Line budgets").

The line's own `budget_usd` is the simulator's demo budget. A live run defaults to the line's
worst case (`magister.budget`), each station priced with the model it is routed to. These
tests check that default against an independent count under the reference configs (the
default models of three presets at their published prices, and a provider without prices),
and that routing a station to a dearer model raises it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from magister.budget import default_budget_usd
from magister.line import AI_KINDS, LineDef, StationKind
from magister.llm import LLMResponse
from magister.simulation import SimulatedLLM

from magister_data import demo
from magister_data.budget import worst_case
from magister_data.handlers import AGENT_SYSTEMS, live_system
from magister_data.scenario import load_line

pytest.importorskip("httpx")

# Twice the demo's largest live request, rounded up (see the last test).
REFERENCE_REQUEST_BYTES = 14_000

# Published standard prices, USD per 1M tokens, read on 2026-12-17:
# - claude-haiku-5-5: 0.10 / 0.50 (prompts up to 100,000 tokens); claude-sonnet-5-5: 2 / 10
#   https://platform.claude.com/docs/en/about-claude/pricing
# - gpt-6-luna: 0.10 / 0.50 (up to 272,000 input tokens)
#   https://developers.openai.com/api/docs/pricing
# - gemini-3.8-flash: 1.50 / 7.50 from 2027-01-01 (0.75 / 3.75 until 2026-12-31)
#   https://aistudio.google.com/docs/pricing
REFERENCE_MODELS = """version: 1
providers:
  anthropic:
    max_tokens: 2048
    prices:
      claude-haiku-5-5: {input: 0.10, output: 0.50}
      claude-sonnet-5-5: {input: 2.00, output: 10.00}
  openai:
    max_tokens: 2048
    prices: {gpt-6-luna: {input: 0.10, output: 0.50}}
  gemini:
    max_tokens: 2048
    prices: {gemini-3.8-flash: {input: 1.50, output: 7.50}}
  groq: {max_tokens: 1024}  # no prices: every call is charged its cap, 0.05 USD
"""
DEARER_TIERS = "tiers: {small: anthropic/claude-sonnet-5-5, large: anthropic/claude-sonnet-5-5}\n"
PROVIDERS = ("anthropic", "openai", "gemini", "groq")
KEYS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY")


def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: str = "") -> Any:
    from magister.live import ModelRegistry

    for key in KEYS:
        monkeypatch.setenv(key, "sk-reference-0123456789")
    config = tmp_path / f"reference{len(extra)}.models.yaml"
    config.write_text(REFERENCE_MODELS + extra, encoding="utf-8")
    return ModelRegistry.from_file(config)


def runs_per_agent(line: LineDef) -> dict[str, int]:
    """Counted here again, independently of magister.budget: once, plus `max_retries` for
    every later gate that sends a rejection back to the station or to an earlier one."""
    runs: dict[str, int] = {}
    for at, st in enumerate(line.stations):
        if st.kind not in AI_KINDS:
            continue
        runs[st.id] = 1 + sum(
            g.max_retries
            for gi, g in enumerate(line.stations)
            if g.kind is StationKind.GATE
            and gi > at
            and g.on_reject != "end"
            and line.index_of(g.on_reject) <= at
        )
    return runs


def reference_worst_usd(line: LineDef, router: Any, calls_per_run: int) -> float:
    """Each station: runs x calls per run x its routed adapter's bound for a reference request."""
    total = 0.0
    for station_id, runs in runs_per_agent(line).items():
        model, max_tokens = line.station_model(station_id)
        each = (
            router
            if model is None and max_tokens is None
            else router.routed(model=model, max_tokens=max_tokens)
        )
        per_call = float(
            each.estimate_max_cost_usd(system="", prompt="x" * REFERENCE_REQUEST_BYTES)
        )
        total += runs * calls_per_run * per_call
    return total


def dearer(line: LineDef) -> LineDef:
    """The same line with its first AI station routed to the `small` tier."""
    data = line.model_dump()
    first = next(st for st in data["stations"] if st["kind"] in ("agent", "inspector"))
    first["model"] = "small"
    return LineDef.from_dict(data)


def test_the_live_default_covers_the_worst_case_under_the_reference_configs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = load_line()
    assert runs_per_agent(line) == {
        "profile": 1,
        "propose_rules": 3,
        "generate_tests": 1,
        "inspect": 1,
    }
    reg = registry(tmp_path, monkeypatch)
    for name in PROVIDERS:
        router = reg.router(name)
        worst = worst_case(line, router, 1)
        assert worst.calls == 12
        default = default_budget_usd(worst)
        assert default >= reference_worst_usd(line, router, 2), name
        assert default > worst.total_usd


def test_routing_a_station_to_a_dearer_model_raises_the_worst_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = dearer(load_line())
    cheap = registry(tmp_path, monkeypatch).router("anthropic")  # no tiers: the host's Haiku
    dear = registry(tmp_path, monkeypatch, DEARER_TIERS).router("anthropic")  # small = Sonnet
    assert worst_case(line, dear, 1).total_usd > worst_case(line, cheap, 1).total_usd


def test_the_reference_request_is_twice_the_demos_largest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reference request size is not a guess: it is at least twice the largest live
    request of the demo (live system message with the JSON Schema, prompt, repair answer)."""
    seen: list[int] = []
    original = SimulatedLLM._answer  # every call, routed to a station model or not

    def recording(
        self: SimulatedLLM,
        system: str,
        prompt: str,
        station_id: str,
        model: str,
        max_tokens: int | None,
    ) -> LLMResponse:
        reply = original(self, system, prompt, station_id, model, max_tokens)
        instructions, answer_model = AGENT_SYSTEMS[station_id]
        live = live_system(instructions, answer_model)
        seen.append(len(live.encode()) + len(prompt.encode()) + len(reply.text.encode()))
        return reply

    monkeypatch.setattr(SimulatedLLM, "_answer", recording)
    out = tmp_path / "run"
    demo.main(["--out", str(out)])
    assert seen and 2 * max(seen) <= REFERENCE_REQUEST_BYTES, max(seen)
