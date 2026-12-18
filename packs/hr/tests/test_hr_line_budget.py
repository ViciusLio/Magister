"""The line's `budget_usd` covers the worst case of one real run (docs/models.md, "Line budgets").

A budget tuned on the simulator would stop a real run before it ends: the engine stops before
any call when what was spent plus that call's worst case exceeds the budget. Here the worst case
is computed from the line itself (how often each agent can run) and from the real adapters' own
bound (`estimate_max_cost_usd`) for the reference configs: the default models of three presets
with their published prices, and a provider without prices. Same method as the other packs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from magister.line import AI_KINDS, LineDef, StationKind

from magister_hr import generator, hosted
from magister_hr.demo import load_hiring_line, run_demo
from magister_hr.schemas import Lang
from magister_hr.script import simulated_model

# Published standard prices, USD per 1M tokens, read on 2026-12-17 (as in docs/models.md):
# claude-haiku-5-5 0.10 / 0.50, gpt-6-luna 0.10 / 0.50, gemini-3.8-flash 1.50 / 7.50 from
# 2027-01-01; a provider without prices is charged its cap, 0.05 USD a call.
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
# Twice the demo's largest request (evidence, system with JSON Schema plus prompt), rounded up.
REFERENCE_PROMPT_BYTES = 18_000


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
    pytest.importorskip("httpx")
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


def test_budget_covers_the_worst_case_of_a_real_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = load_hiring_line()
    assert runs_per_agent(line) == {"job_description": 3, "evidence": 1, "interview_kit": 3}
    calls = sum(runs_per_agent(line).values()) * 2  # complete_structured repairs once
    assert calls == 14
    worst = calls * per_call_worst_usd(tmp_path, monkeypatch, REFERENCE_PROMPT_BYTES)
    assert line.budget_usd is not None and line.budget_usd >= worst, (line.budget_usd, worst)


@pytest.mark.parametrize("lang", ["en", "it"])
def test_reference_prompt_is_at_least_twice_the_demos_largest_request(
    tmp_path: Path, lang: Lang
) -> None:
    """If the prompts grow, the reference (and so the budget) must grow with them."""
    sim = simulated_model(generator.build(lang, 7))
    original = sim.complete
    largest = [0]

    def recording(*, system: str, prompt: str, station_id: str) -> Any:
        largest[0] = max(largest[0], len((system + prompt).encode("utf-8")))
        return original(system=system, prompt=prompt, station_id=station_id)

    sim.complete = recording  # type: ignore[method-assign]
    res = run_demo("careful", tmp_path, lang=lang, llm=sim)
    res.close()
    assert 0 < 2 * largest[0] <= REFERENCE_PROMPT_BYTES, largest[0]
    if lang == hosted.LANG:  # the Control Room's live line sends this round
        assert 2 * largest[0] <= hosted.LIVE_PROMPT_BYTES, largest[0]


def test_the_live_line_chooses_its_budget_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HR is propose-only and high-risk: its live bounds are set on purpose, not defaults."""
    from magister.budget import worst_case
    from magister.hosting import LineSpec

    spec = hosted.hiring_round_live()
    bounds = (spec.live_prompt_bytes, spec.live_asks_per_run, spec.live_json_repairs)
    assert bounds == (hosted.LIVE_PROMPT_BYTES, 1, 1)
    defaults = LineSpec(name="x", title="x", description="x", line=spec.line, simulated=True,
                        build=spec.build)  # fmt: skip
    assert spec.live_prompt_bytes < defaults.live_prompt_bytes
    assert hosted.LIVE_PROMPT_BYTES >= REFERENCE_PROMPT_BYTES
    pytest.importorskip("httpx")
    from magister.live import ModelRegistry

    for key in KEYS:
        monkeypatch.setenv(key, "sk-reference-0123456789")
    config = tmp_path / "reference.models.yaml"
    config.write_text(REFERENCE_MODELS, encoding="utf-8")
    unpriced = ModelRegistry.from_file(config).router("groq")
    worst = worst_case(
        spec.line,
        unpriced,
        prompt_bytes=spec.live_prompt_bytes,
        asks_per_run=spec.live_asks_per_run,
        json_repairs=spec.live_json_repairs,
    )
    assert worst.calls == 14 and worst.total_usd == pytest.approx(14 * 0.05)
