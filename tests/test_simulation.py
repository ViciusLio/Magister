from __future__ import annotations

from typing import Any

import pytest

from magister import (
    Decision,
    Engine,
    LineDef,
    RunStatus,
    SimClock,
    SimulatedLLM,
    StationContext,
    When,
)
from magister.errors import SimulationError

from .conftest import ALICE, BOB


def call(llm: SimulatedLLM, prompt: str, station: str = "s") -> str:
    return llm.complete(system="sys", prompt=prompt, station_id=station).text


def test_plain_answers_are_unchanged() -> None:
    llm = SimulatedLLM({"s": ["a", "b"]})
    assert [call(llm, "x"), call(llm, "y")] == ["a", "b"]
    with pytest.raises(SimulationError, match="no scripted answer #3"):
        call(llm, "z")


def test_conditional_answer_needs_every_fragment() -> None:
    llm = SimulatedLLM({"s": [When("fixed", ("note:", "refund"))]})
    with pytest.raises(SimulationError, match="no entry matching"):
        call(llm, "note: something else")
    assert call(llm, "note: refund please") == "fixed"  # a failed match consumed nothing


def test_alternatives_are_tried_in_order_and_never_fall_back() -> None:
    entry = (When("first", "alpha"), When("second", "beta"))
    llm = SimulatedLLM({"s": [entry, entry, entry]})
    assert call(llm, "beta alpha") == "first"
    assert call(llm, "beta") == "second"
    with pytest.raises(SimulationError):
        call(llm, "gamma")


def test_system_prompt_does_not_satisfy_a_condition() -> None:
    llm = SimulatedLLM({"s": [When("x", "sys")]})
    with pytest.raises(SimulationError):
        call(llm, "prompt only")


def test_when_validation() -> None:
    assert When("a", "frag").prompt_contains == ("frag",)
    with pytest.raises(ValueError, match="fragment"):
        When("a", ())
    with pytest.raises(ValueError, match="fragment"):
        When("a", ("",))
    llm = SimulatedLLM({"s": [("not a When",)]})  # type: ignore[list-item]
    with pytest.raises(SimulationError, match="invalid script entry"):
        call(llm, "x")


LINE = """
name: t
stations:
  - {id: draft, kind: agent, handler: draft}
  - {id: review, kind: gate, reviews: [draft], on_reject: draft, max_retries: 1}
"""


def _draft(ctx: StationContext) -> dict[str, Any]:
    prompt = "write" + "".join(f"\\nreviewer: {n}" for n in ctx.feedback)
    return {"text": ctx.llm.complete(system="s", prompt=prompt).text}


@pytest.mark.parametrize(
    ("note", "status"),
    [("too vague, add numbers", RunStatus.AWAITING_GATE), ("wrong colour", RunStatus.FAILED)],
)
def test_revision_only_follows_the_matching_note(note: str, status: RunStatus) -> None:
    llm = SimulatedLLM({"draft": ["v1", When("v2 with numbers", "reviewer: too vague")]})
    engine = Engine({"draft": _draft}, llm=llm, clock=SimClock(), simulated=True)
    run = engine.start(LineDef.from_yaml(LINE), triggered_by=BOB)
    assert run.pending_gate is not None
    engine.decide(run, run.pending_gate.id, principal=ALICE, decision=Decision.REJECT, note=note)
    assert run.status is status
    if status is RunStatus.FAILED:
        failed = [r for r in run.audit.records() if r.type == "station.failed"]
        assert failed[-1].data["error_type"] == "SimulationError"
    else:
        assert run.artifacts.current("draft")[0].payload == "v2 with numbers"
    run.audit.verify()
