"""The line's `budget_usd` covers the worst case of one real run (docs/models.md, "Line budgets").

A budget tuned on the simulator would stop a real run before it ends: the engine stops before
any call when what was spent plus that call's worst case exceeds the budget. Here the worst case
is computed from the line itself (how often each agent can run) and from the real adapters'
own bound (`estimate_max_cost_usd`) for the reference configs: the default models of three
presets with their published prices, and a provider without prices. Change the reference
prompt size, `max_tokens` or the line, and this test says whether the budget still covers it.
Same method as the other packs' `tests/test_<pack>_line_budget.py`.
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import Any

import pytest
from magister import load_line as load_line_file
from magister.line import AI_KINDS, LineDef, StationKind
from magister.llm import LLMResponse
from magister.simulation import SimulatedLLM

from magister_sdd import demo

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

# The demo's repository is a tiny fixture (its largest request is under 5,000 bytes) and says
# little about real code: the reference allows the spec, the steering files and a few source
# files per request, as the SDLC pack does, and is at least twice the demo's largest request.
REFERENCE_PROMPT_BYTES = 24_000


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


def load_line() -> LineDef:
    return load_line_file(str(resources.files("magister_sdd") / "sdd_feature.line.yaml"))


def test_budget_covers_the_worst_case_of_a_real_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = load_line()
    assert runs_per_agent(line) == {"requirements": 7, "design": 7, "tasks": 5, "implement": 3}
    calls = sum(runs_per_agent(line).values()) * 2  # complete_structured repairs once
    assert calls == 44
    worst = calls * per_call_worst_usd(tmp_path, monkeypatch, REFERENCE_PROMPT_BYTES)
    assert 2.2 <= worst <= 2.3, worst  # the figures written in the line's YAML comment
    assert line.budget_usd is not None and line.budget_usd >= worst, (line.budget_usd, worst)


def test_the_reference_prompt_is_twice_the_demos_largest_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both personas, every model call: system message, prompt and answer (a repair quotes it)."""
    seen: list[int] = []
    original = SimulatedLLM._answer

    def recording(self: SimulatedLLM, system: str, prompt: str, *args: Any) -> LLMResponse:
        reply = original(self, system, prompt, *args)
        seen.append(len(system.encode()) + len(prompt.encode()) + len(reply.text.encode()))
        return reply

    monkeypatch.setattr(SimulatedLLM, "_answer", recording)
    for persona in ("careful", "rubberstamp"):
        demo.run_demo(persona, tmp_path / persona)
    assert seen, "the demo made no model call"
    assert 2 * max(seen) <= REFERENCE_PROMPT_BYTES, max(seen)
