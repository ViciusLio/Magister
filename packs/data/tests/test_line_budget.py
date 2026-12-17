"""The line's `budget_usd` covers the worst case of one real run (docs/models.md, "Line budgets").

A budget tuned on the simulator would stop a real run before it ends: the engine stops before
any call when what was spent plus that call's worst case exceeds the budget. Here the worst case
is computed from the line itself (how often each agent can run) and from the real adapters'
own bound (`estimate_max_cost_usd`) for the reference configs: the default models of three
presets with their published prices, and a provider without prices. Change the reference
prompt size, `max_tokens` or the line, and this test says whether the budget still covers it.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from magister.line import AI_KINDS, LineDef, StationKind
from magister.llm import LLMResponse
from magister.simulation import SimulatedLLM
from pydantic import BaseModel

from magister_data import demo, handlers
from magister_data.scenario import load_line
from magister_data.schemas import InspectorNote, ProfileFindings, RuleSet, TestSuite

pytest.importorskip("httpx")

# Published standard prices, USD per 1M tokens, read on 2026-12-17:
# - claude-haiku-5-5: 0.10 / 0.50 (prompts up to 100,000 tokens)
#   https://platform.claude.com/docs/en/about-claude/pricing
# - gpt-6-luna: 0.10 / 0.50 (up to 272,000 input tokens)
#   https://developers.openai.com/api/docs/pricing
# - gemini-3.8-flash: 1.50 / 7.50 from 2027-01-01 (0.75 / 3.75 until 2026-12-31)
#   https://aistudio.google.com/docs/pricing
REFERENCE_MODELS = """version: 1
providers:
  anthropic:
    max_tokens: 2048
    prices: {claude-haiku-5-5: {input: 0.10, output: 0.50}}
  openai:
    max_tokens: 2048
    prices: {gpt-6-luna: {input: 0.10, output: 0.50}}
  gemini:
    max_tokens: 2048
    prices: {gemini-3.8-flash: {input: 1.50, output: 7.50}}
  groq: {max_tokens: 1024}  # no prices: every call is charged its cap, 0.05 USD
"""
KEYS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY")


def runs_per_agent(line: LineDef) -> dict[str, int]:
    """How often each AI station can run: once, plus `max_retries` for every later gate that
    sends a rejection back to it or to an earlier station."""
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


def per_call_worst_usd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prompt_bytes: int) -> float:
    """The most one call can be charged, over the reference configs."""
    from magister.live import ModelRegistry

    for key in KEYS:
        monkeypatch.setenv(key, "sk-reference-0123456789")
    config = tmp_path / "reference.models.yaml"
    config.write_text(REFERENCE_MODELS, encoding="utf-8")
    registry = ModelRegistry.from_file(config)
    prompt = "x" * prompt_bytes
    return float(
        max(
            registry.adapter(name).estimate_max_cost_usd(system="", prompt=prompt)
            for name in ("anthropic", "openai", "gemini", "groq")
        )
    )


# Twice the demo's largest request, rounded up: room for real inputs larger than the demo's.
REFERENCE_PROMPT_BYTES = 14_000

# What `handlers._ask` sends a real model: the instructions plus the answer's JSON Schema.
AGENT_SYSTEMS: dict[str, tuple[str, type[BaseModel]]] = {
    "profile": (handlers.PROFILE_SYSTEM, ProfileFindings),
    "propose_rules": (handlers.RULES_SYSTEM, RuleSet),
    "generate_tests": (handlers.TESTS_SYSTEM, TestSuite),
    "inspect": (handlers.INSPECT_SYSTEM, InspectorNote),
}


def live_system(system: str, model: type[BaseModel]) -> str:
    schema = json.dumps(model.model_json_schema(), separators=(",", ":"))
    return f"{system}\nThe JSON object must validate against this JSON Schema: {schema}"


def largest_live_request_bytes(monkeypatch: pytest.MonkeyPatch, run: Callable[[], object]) -> int:
    """Run the simulated demo; return its largest live request: the live system message (with
    the JSON Schema), the prompt and, for a repair, the invalid answer it quotes."""
    seen: list[int] = []
    original = SimulatedLLM.complete

    def recording(self: SimulatedLLM, *, system: str, prompt: str, station_id: str) -> LLMResponse:
        reply = original(self, system=system, prompt=prompt, station_id=station_id)
        instructions, model = AGENT_SYSTEMS[station_id]
        live = live_system(instructions, model)
        seen.append(len(live.encode()) + len(prompt.encode()) + len(reply.text.encode()))
        return reply

    monkeypatch.setattr(SimulatedLLM, "complete", recording)
    run()
    assert seen, "the demo made no model call"
    return max(seen)


def test_budget_covers_the_worst_case_of_a_real_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = load_line()
    assert runs_per_agent(line) == {
        "profile": 1,
        "propose_rules": 3,
        "generate_tests": 1,
        "inspect": 1,
    }
    calls = sum(runs_per_agent(line).values()) * 2  # one JSON repair per ask
    assert calls == 12
    worst = calls * per_call_worst_usd(tmp_path, monkeypatch, REFERENCE_PROMPT_BYTES)
    assert line.budget_usd is not None and line.budget_usd >= worst, (line.budget_usd, worst)


def test_the_reference_prompt_is_twice_the_demos_largest_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "run"
    largest = largest_live_request_bytes(monkeypatch, lambda: demo.main(["--out", str(out)]))
    assert 2 * largest <= REFERENCE_PROMPT_BYTES, largest
