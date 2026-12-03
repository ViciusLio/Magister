"""Engine changes for hosting many runs in one engine (ADR 0006): per-run handlers and model,
and refused Andon actions written to the audit chain."""

from __future__ import annotations

from typing import Any

import pytest

from magister import (
    Decision,
    Engine,
    LineDef,
    LineDefinitionError,
    PermissionDenied,
    Principal,
    Role,
    RunStatus,
    SimClock,
    SimulatedLLM,
    StationContext,
)

from .conftest import ALICE, BOB, draft, publish

MANAGER = Principal.human("mara", Role.MANAGER)


def _types(records: list[Any]) -> list[str]:
    return [r.type for r in records]


def test_per_run_handlers_and_model_are_isolated(line: LineDef) -> None:
    engine = Engine({}, clock=SimClock())  # the engine itself has no handlers and no model
    published: dict[str, list[str]] = {"a": [], "b": []}

    def handlers_for(key: str) -> dict[str, Any]:
        def pub(ctx: StationContext) -> dict[str, Any]:
            published[key].append(ctx.inputs["draft"]["text"])
            return publish(ctx)

        return {"draft": draft, "publish": pub}

    run_a = engine.start(
        line,
        triggered_by=BOB,
        initial={"topic": "a"},
        handlers=handlers_for("a"),
        llm=SimulatedLLM({"draft": ["from model A"]}),
    )
    run_b = engine.start(
        line,
        triggered_by=BOB,
        initial={"topic": "b"},
        handlers=handlers_for("b"),
        llm=SimulatedLLM({"draft": ["from model B"]}),
    )
    for run in (run_a, run_b):
        assert run.pending_gate is not None
        engine.decide(run, run.pending_gate.id, principal=ALICE, decision=Decision.APPROVE)
        assert run.status is RunStatus.COMPLETED
    assert published == {"a": ["from model A"], "b": ["from model B"]}


def test_per_run_handlers_are_still_checked_against_the_line(line: LineDef) -> None:
    engine = Engine({"draft": draft, "publish": publish}, clock=SimClock())
    with pytest.raises(LineDefinitionError, match="publish"):
        engine.start(line, triggered_by=BOB, initial={"topic": "x"}, handlers={"draft": draft})


def test_engine_handlers_are_used_without_override(engine: Engine, line: LineDef) -> None:
    run = engine.start(line, triggered_by=BOB, initial={"topic": "x"})
    assert run.status is RunStatus.AWAITING_GATE and run.handlers is None and run.llm is None


def test_refused_andon_actions_are_audited(engine: Engine, line: LineDef) -> None:
    run = engine.start(line, triggered_by=BOB, initial={"topic": "x"})
    with pytest.raises(PermissionDenied):
        engine.pull_andon(run, ALICE, "validators cannot stop the line")
    with pytest.raises(PermissionDenied):
        engine.pull_global_andon(ALICE, "nor stop everything")
    engine.pull_andon(run, BOB, "manager stops it")
    with pytest.raises(PermissionDenied):
        engine.release_andon(run, ALICE, "nor release it")
    with pytest.raises(PermissionDenied):
        engine.release_global_andon(ALICE, "nor release everything")
    denied = [r for r in run.audit.records() if r.type == "andon.denied"]
    assert [(r.actor, r.data["action"], r.data["scope"]) for r in denied] == [
        ("alice", "pull_andon", "run"),
        ("alice", "pull_andon", "global"),
        ("alice", "release_andon", "run"),
        ("alice", "release_andon", "global"),
    ]
    assert run.andon is not None and run.andon.by == "bob"  # nothing changed
    run.audit.verify()


def test_refusal_on_an_ended_run_raises_without_touching_the_sealed_chain(
    engine: Engine, line: LineDef
) -> None:
    run = engine.start(line, triggered_by=BOB, initial={"topic": "x"})
    assert run.pending_gate is not None
    engine.decide(run, run.pending_gate.id, principal=ALICE, decision=Decision.APPROVE)
    before = _types(run.audit.records())
    with pytest.raises(PermissionDenied):
        engine.pull_andon(run, ALICE, "too late anyway")
    assert _types(run.audit.records()) == before


def test_global_andon_property_is_a_copy(engine: Engine) -> None:
    assert engine.global_andon is None
    engine.pull_global_andon(MANAGER, "maintenance")
    andon = engine.global_andon
    assert andon is not None and andon.by == "mara" and andon.reason == "maintenance"
    andon.reason = "changed"
    assert engine.global_andon is not None and engine.global_andon.reason == "maintenance"
    engine.release_global_andon(MANAGER, "done")
    assert engine.global_andon is None


def test_simulated_flag_can_be_set_per_run(line: LineDef) -> None:
    engine = Engine({"draft": draft, "publish": publish}, llm=SimulatedLLM({"draft": ["d"] * 3}))
    real = engine.start(line, triggered_by=BOB, initial={"topic": "x"})
    sim = engine.start(line, triggered_by=BOB, initial={"topic": "x"}, simulated=True)
    assert not any(r.simulated for r in real.audit.records())
    assert all(r.simulated for r in sim.audit.records())
