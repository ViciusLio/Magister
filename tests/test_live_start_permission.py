"""ADR 0010 section 1: only managers and architects may start a run with a real model; agents
and system principals never can; refusals go, coalesced, to the engine's control chain."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from magister import (
    Engine,
    LineDef,
    MemoryAuditStore,
    PermissionDenied,
    Principal,
    Role,
    RunStatus,
    SimulatedLLM,
)
from magister.llm import LLMResponse
from magister.principals import Permission

from .conftest import TOY_LINE, draft, publish


class RealModel:
    """A billed adapter that bounds its cost (BudgetAware) and does not declare `simulated`."""

    provider = "fakeai"

    def __init__(self) -> None:
        self.calls = 0

    def estimate_max_cost_usd(self, *, system: str, prompt: str) -> float:
        return 0.01

    def remaining_budget_usd(self) -> float | None:
        return None

    def complete_bounded(
        self, *, system: str, prompt: str, station_id: str, max_cost_usd: float | None
    ) -> LLMResponse:
        return self.complete(system=system, prompt=prompt, station_id=station_id)

    def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse:
        self.calls += 1
        return LLMResponse("draft", "fakeai", "fake-model", "fake-model-1", 10, 5, 0.001, 1)


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 4, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now


MANAGER = Principal.human("mara", Role.MANAGER)
ARCHITECT = Principal.human("archie", Role.ARCHITECT)
VALIDATOR = Principal.human("val", Role.VALIDATOR)
NOBODY = Principal.human("nora")
AGENT = Principal.agent("bot")
SYSTEM = Principal.system("nightly")


def _engine(store: MemoryAuditStore, clock: Clock | None = None) -> tuple[Engine, RealModel]:
    model = RealModel()
    engine = Engine(
        {"draft": draft, "publish": publish},
        llm=model,
        audit_store=store,
        clock=clock or Clock(),
        people_simulated=False,
    )
    return engine, model


def _denials(store: MemoryAuditStore) -> list[Any]:
    return [
        r
        for run_id in store.run_ids()
        if run_id.startswith("control-")
        for r in store.records(run_id)
        if r.type == "run.start_denied"
    ]


def test_the_permission_belongs_to_managers_and_architects_only() -> None:
    assert MANAGER.has(Permission.START_LIVE_RUN)
    assert ARCHITECT.has(Permission.START_LIVE_RUN)
    for who in (VALIDATOR, NOBODY, AGENT, SYSTEM):
        assert not who.has(Permission.START_LIVE_RUN)


@pytest.mark.parametrize("who", [MANAGER, ARCHITECT])
def test_managers_and_architects_start_real_model_runs(who: Principal) -> None:
    store = MemoryAuditStore()
    engine, model = _engine(store)
    run = engine.start(LineDef.from_yaml(TOY_LINE), triggered_by=who, initial={"topic": "t"})
    assert run.status is RunStatus.AWAITING_GATE and model.calls == 1
    started = run.audit.records()[0]
    assert started.data["model_simulated"] is False and started.simulated is False
    assert _denials(store) == []


@pytest.mark.parametrize(
    ("who", "message"),
    [
        (VALIDATOR, "only a manager or an architect"),
        (NOBODY, "only a manager or an architect"),
        (AGENT, "agents cannot start runs"),
        (SYSTEM, "system principals cannot"),
    ],
)
def test_others_are_refused_before_anything_is_recorded_and_audited(
    who: Principal, message: str
) -> None:
    store = MemoryAuditStore()
    engine, model = _engine(store)
    with pytest.raises(PermissionDenied, match=message):
        engine.start(LineDef.from_yaml(TOY_LINE), triggered_by=who, initial={"topic": "t"})
    assert model.calls == 0
    assert [r for r in store.run_ids() if not r.startswith("control-")] == []  # no run chain
    (denial,) = _denials(store)
    assert denial.actor == who.id
    assert denial.data["line"] == "toy" and denial.data["real_model"] is True
    assert message in denial.data["reason"] and denial.data["repeats_not_recorded"] == 0


def test_refusals_are_coalesced_per_window() -> None:
    store = MemoryAuditStore()
    clock = Clock()
    engine, _ = _engine(store, clock)
    line = LineDef.from_yaml(TOY_LINE)
    for _ in range(5):
        with pytest.raises(PermissionDenied):
            engine.start(line, triggered_by=VALIDATOR, initial={"topic": "t"})
    assert len(_denials(store)) == 1
    clock.now += timedelta(seconds=61)
    with pytest.raises(PermissionDenied):
        engine.start(line, triggered_by=VALIDATOR, initial={"topic": "t"})
    denials = _denials(store)
    assert len(denials) == 2 and denials[1].data["repeats_not_recorded"] == 4


def test_check_can_start_is_what_a_host_asks_first() -> None:
    store = MemoryAuditStore()
    engine = Engine({}, audit_store=store)
    engine.check_can_start(VALIDATOR)  # a simulated run: allowed, nothing recorded
    engine.check_can_start(MANAGER, real_model=True, line="paid")
    assert store.run_ids() == []
    with pytest.raises(PermissionDenied):
        engine.check_can_start(VALIDATOR, real_model=True, line="paid‮")
    (denial,) = _denials(store)
    assert denial.data["line"] == "?"  # only a plain line name is recorded


def test_simulated_runs_are_unchanged_for_every_human() -> None:
    store = MemoryAuditStore()
    engine = Engine(
        {"draft": draft, "publish": publish},
        llm=SimulatedLLM({"draft": ["a"]}),
        audit_store=store,
        people_simulated=True,
    )
    run = engine.start(LineDef.from_yaml(TOY_LINE), triggered_by=VALIDATOR, initial={"topic": "t"})
    assert run.status is RunStatus.AWAITING_GATE
    assert store.run_ids() == [run.id]  # no control chain was created
    with pytest.raises(PermissionDenied, match="agents cannot start runs"):
        engine.start(LineDef.from_yaml(TOY_LINE), triggered_by=AGENT)
    assert store.run_ids() == [run.id]  # a simulated refusal stays unaudited, as before


def test_a_per_run_real_adapter_needs_the_permission_too() -> None:
    store = MemoryAuditStore()
    engine = Engine(
        {"draft": draft, "publish": publish},
        llm=SimulatedLLM({"draft": ["a"]}),
        audit_store=store,
    )
    with pytest.raises(PermissionDenied):
        engine.start(
            LineDef.from_yaml(TOY_LINE),
            triggered_by=VALIDATOR,
            initial={"topic": "t"},
            llm=RealModel(),
        )
    assert len(_denials(store)) == 1
