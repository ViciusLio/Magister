"""ADR 0020 (supervisor batch 4): the engine, not only the server, refuses a simulated person
unless the run itself was started as a demo run with a simulated model."""

from __future__ import annotations

from typing import Any

import pytest

from magister import Engine, LineDef, MemoryAuditStore, PermissionDenied, SimClock, SimulatedLLM

from .conftest import ALICE, BOB, TOY_LINE, draft, publish
from .test_provenance import LiveStandIn

SIM = {"behaviour": "careful", "requested_by": "bob"}


def _start(model: Any, *, demo: bool) -> tuple[Engine, Any, MemoryAuditStore]:
    store = MemoryAuditStore()
    engine = Engine(
        {"draft": draft, "publish": publish}, llm=model, clock=SimClock(), audit_store=store
    )
    run = engine.start(
        LineDef.from_yaml(TOY_LINE), triggered_by=BOB, initial={"topic": "x"}, demo=demo
    )
    return engine, run, store


def _decide(engine: Engine, run: Any) -> Any:
    return engine.decide(
        run, run.pending_gate.id, principal=ALICE, decision="approve", simulated_person=SIM
    )


@pytest.mark.parametrize(
    ("model", "demo"),
    [
        (lambda: SimulatedLLM({"draft": ["a draft"]}), False),  # not a demo run
        (LiveStandIn, True),  # a demo run with a real model
        (LiveStandIn, False),
    ],
    ids=["simulated-model-not-demo", "real-model-demo", "real-model-not-demo"],
)
def test_a_simulated_person_is_refused_and_the_refusal_is_recorded(model: Any, demo: bool) -> None:
    engine, run, store = _start(model(), demo=demo)
    with pytest.raises(PermissionDenied, match="demo run with a simulated model"):
        _decide(engine, run)
    types = [r.type for r in store.records(run.id)]
    assert "gate.decided" not in types and types[-1] == "gate.decision_denied"
    # the same person, deciding for themself, is still fine
    out = engine.decide(run, run.pending_gate.id, principal=ALICE, decision="approve")
    assert out.status.value == "completed"


def test_a_demo_run_with_a_simulated_model_accepts_one() -> None:
    engine, run, store = _start(SimulatedLLM({"draft": ["a draft"]}), demo=True)
    assert _decide(engine, run).status.value == "completed"
    (decided,) = [r for r in store.records(run.id) if r.type == "gate.decided"]
    assert decided.data["simulated_person"] is True
