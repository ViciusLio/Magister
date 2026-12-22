"""Per-station models in the line format and the simulator (ADR 0023)."""

from __future__ import annotations

from typing import Any

import pytest

from magister import Engine, LineDef, LineDefinitionError, MemoryAuditStore, StationContext
from magister.audit import sha256_hex
from magister.engine import RunStatus
from magister.simulation import SimulatedLLM

from .conftest import BOB

BASE = """
name: toy
budget_usd: 0.5
{default}
stations:
  - id: draft
    kind: agent
    handler: draft
    {fields}
  - id: check
    kind: inspector
    handler: check
    inputs: [draft]
"""


def make(fields: str = "", default: str = "") -> LineDef:
    return LineDef.from_yaml(BASE.format(fields=fields, default=default))


def old_fingerprint(line: LineDef) -> str:
    """How the fingerprint was computed before ADR 0023 (no model fields existed, no parallel
    groups, ADR 0016, and no automatic evaluator, ADR 0027)."""
    data = line.model_dump(mode="json")
    data.pop("model"), data.pop("max_tokens"), data.pop("max_parallel"), data.pop("run_inputs")
    for st in data["stations"]:
        st.pop("model"), st.pop("max_tokens"), st.pop("parallel"), st.pop("orchestrates")
        st.pop("evaluate"), st.pop("prompt"), st.pop("save")
    return sha256_hex(data)


# ------------------------------------------------------------------------- line format
def test_fields_are_optional_and_resolve_station_then_line() -> None:
    plain = make()
    assert plain.station_model("draft") == (None, None)
    assert plain.referenced_models() == []
    own = make("model: small\n    max_tokens: 300", default="model: large\nmax_tokens: 900")
    assert own.station_model("draft") == ("small", 300)
    assert own.station_model("check") == ("large", 900)  # the line's default
    assert own.referenced_models() == ["large", "small"]
    explicit = make("model: groq/llama-3.1-8b-instant")
    assert explicit.station_model("draft") == ("groq/llama-3.1-8b-instant", None)
    assert make("model: openrouter/meta/llama:free").station_model("draft")[0] == (
        "openrouter/meta/llama:free"
    )


@pytest.mark.parametrize(
    "fields",
    [
        "model: Small",  # tier names are lower case
        "model: 'small model'",
        "model: 'groq/'",
        "model: 'groq/two words'",
        "model: ''",
        "max_tokens: 0",
        "max_tokens: 200001",
        "temperature: 0.1",  # not a field
    ],
)
def test_malformed_choices_are_refused_at_load(fields: str) -> None:
    with pytest.raises(LineDefinitionError):
        make(fields)


def test_only_ai_stations_choose_a_model() -> None:
    for extra in ("model: small", "max_tokens: 100"):
        with pytest.raises(LineDefinitionError, match="only AI stations"):
            LineDef.from_yaml(
                "name: t\nstations:\n"
                f"  - {{id: io, kind: tool, handler: io, side_effect: read, {extra}}}\n"
            )
        with pytest.raises(LineDefinitionError, match="only AI stations"):
            LineDef.from_yaml(
                "name: t\nstations:\n  - {id: a, kind: agent, handler: a}\n"
                f"  - {{id: g, kind: gate, reviews: [a], {extra}}}\n"
            )


# ------------------------------------------------------------------------- fingerprint
def test_a_line_without_the_fields_keeps_its_old_fingerprint() -> None:
    line = make()
    assert line.fingerprint() == old_fingerprint(line)


def test_choosing_a_model_or_a_limit_makes_another_line() -> None:
    prints = {
        make().fingerprint(),
        make("model: small").fingerprint(),
        make("model: large").fingerprint(),
        make("max_tokens: 200").fingerprint(),
        make("model: small\n    max_tokens: 200").fingerprint(),
        make(default="model: small").fingerprint(),
        make(default="max_tokens: 200").fingerprint(),
    }
    assert len(prints) == 7
    # the same choice gives the same fingerprint, and survives the engine's round trip
    chosen = make("model: small")
    assert LineDef.from_dict(chosen.model_dump()).fingerprint() == chosen.fingerprint()


# --------------------------------------------------------------------------- simulator
def draft(ctx: StationContext) -> dict[str, Any]:
    return {"text": ctx.llm.complete(system="s", prompt="p").text}


def check(ctx: StationContext) -> dict[str, Any]:
    return {"text": ctx.llm.complete(system="s", prompt="p").text}


def run(line: LineDef, sim: SimulatedLLM) -> tuple[Any, MemoryAuditStore]:
    store = MemoryAuditStore()
    engine = Engine({"draft": draft, "check": check}, llm=sim, audit_store=store)
    return engine.start(line, triggered_by=BOB), store


def test_the_simulator_records_the_stations_model() -> None:
    sim = SimulatedLLM({"draft": ["one two three"], "check": ["fine"]})
    result, store = run(make("model: small"), sim)
    assert result.status is RunStatus.COMPLETED
    calls = [r.data for r in store.records(result.id) if r.type == "llm.call"]
    assert [(c["station"], c["provider"], c["model"]) for c in calls] == [
        ("draft", "simulated", "sim-1:small"),
        ("check", "simulated", "sim-1"),
    ]
    started = store.records(result.id)[0].data
    assert started["line_sha256"] == make("model: small").fingerprint()


def test_the_simulator_without_the_field_is_unchanged() -> None:
    sim = SimulatedLLM({"draft": ["x"]})
    assert sim.routed(model=None, max_tokens=None) is sim


def test_a_scripted_answer_longer_than_max_tokens_fails_the_station() -> None:
    sim = SimulatedLLM({"draft": ["one two three four"], "check": ["fine"]})
    result, store = run(make("max_tokens: 3"), sim)
    assert result.status is RunStatus.FAILED
    failed = [r.data for r in store.records(result.id) if r.type == "station.failed"]
    assert failed and "max_tokens" in failed[-1]["error"]
    # the routed view shares the script: the failed answer was not consumed
    assert (
        sim.routed(model=None, max_tokens=10)
        .complete(system="s", prompt="p", station_id="draft")
        .text
        == "one two three four"
    )


def test_run_started_records_the_routing_table() -> None:
    sim = SimulatedLLM({"draft": ["x"], "check": ["y"]})
    result, store = run(make("model: small\n    max_tokens: 300"), sim)
    started = store.records(result.id)[0].data
    assert started["model_routing"] == {
        "draft": {
            "model_ref": "small",
            "max_tokens": 300,
            "provider": "simulated",
            "model": "sim-1:small",
        }
    }


def test_run_started_has_no_routing_table_without_the_fields() -> None:
    sim = SimulatedLLM({"draft": ["x"], "check": ["y"]})
    result, store = run(make(), sim)
    assert "model_routing" not in store.records(result.id)[0].data
