"""Engine changes for hosting many runs in one engine (ADR 0006): per-run handlers and model,
and refused Andon actions written to the audit chain."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from magister import (
    AuditRecord,
    Decision,
    Engine,
    LineDef,
    LineDefinitionError,
    MagisterError,
    MemoryAuditStore,
    PermissionDenied,
    Principal,
    Role,
    Run,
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
        ("alice", "release_andon", "run"),
    ]
    # Global refusals concern no single run: written once, in the engine's control chain.
    control = engine.control_chain_id
    assert control is not None
    records = engine.control_log().records()
    assert records[0].type == "run.started" and records[0].data["line"] == "magister.control"
    assert [(r.actor, r.data["action"]) for r in records if r.type == "andon.denied"] == [
        ("alice", "pull_andon"),
        ("alice", "release_andon"),
    ]
    assert run.andon is not None and run.andon.by == "bob"  # nothing changed
    run.audit.verify()
    engine.control_log().verify()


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


# ------------------------------------------------- refusals cannot flood a chain
def test_repeated_refusals_are_coalesced_and_counted(line: LineDef) -> None:
    now = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
    engine = Engine(
        {"draft": draft, "publish": publish},
        llm=SimulatedLLM({"draft": ["d"] * 3}),
        clock=lambda: now[0],
        denial_window_seconds=60,
    )
    run = engine.start(line, triggered_by=BOB, initial={"topic": "x"})
    assert run.pending_gate is not None
    bot = Principal.agent("bot")
    for _ in range(500):
        with pytest.raises(PermissionDenied):
            engine.decide(run, run.pending_gate.id, principal=bot, decision=Decision.APPROVE)
        with pytest.raises(PermissionDenied):
            engine.pull_global_andon(bot, "x")
    denied = [r for r in run.audit.records() if r.type == "gate.decision_denied"]
    assert len(denied) == 1 and denied[0].data["repeats_not_recorded"] == 0
    control = [r for r in engine.control_log().records() if r.type == "andon.denied"]
    assert len(control) == 1
    # Another principal is not hidden by the first one's window.
    with pytest.raises(PermissionDenied):
        engine.decide(run, run.pending_gate.id, principal=BOB, decision=Decision.APPROVE)
    now[0] += timedelta(seconds=61)
    with pytest.raises(PermissionDenied):
        engine.decide(run, run.pending_gate.id, principal=bot, decision=Decision.APPROVE)
    denied = [r for r in run.audit.records() if r.type == "gate.decision_denied"]
    assert [(r.actor, r.data["repeats_not_recorded"]) for r in denied] == [
        ("bot", 0),
        ("bob", 0),
        ("bot", 499),
    ]
    # Refusals counted but not written yet are written before the chain is sealed.
    with pytest.raises(PermissionDenied):
        engine.decide(run, run.pending_gate.id, principal=bot, decision=Decision.APPROVE)
    engine.decide(run, run.pending_gate.id, principal=ALICE, decision=Decision.APPROVE)
    records = run.audit.records()
    assert records[-1].type == "run.completed"
    flushed = [r for r in records if r.data.get("coalesced")]
    assert [(r.actor, r.data["repeats_not_recorded"]) for r in flushed] == [("bot", 1)]
    run.audit.verify()


def test_check_can_start_refuses_before_anything_is_prepared(engine: Engine) -> None:
    with pytest.raises(PermissionDenied):
        engine.check_can_start(Principal.agent("bot"))
    engine.check_can_start(BOB)
    registered = Engine({}, directory={"bob": BOB})
    with pytest.raises(PermissionDenied, match="registered"):
        registered.check_can_start(ALICE)


def _status(run: Run) -> RunStatus:
    return run.status  # read through a call: mypy must not narrow it across engine calls


# ------------------------------------- the audit record comes first (failure injection)
class FailingStore(MemoryAuditStore):
    """Refuses to append records of the given types, like a broken or tampered database."""

    def __init__(self) -> None:
        super().__init__()
        self.fail: set[str] = set()

    def append(self, record: AuditRecord) -> None:
        if record.type in self.fail:
            raise OSError("disk full")
        super().append(record)


def _failing(line: LineDef) -> tuple[Engine, FailingStore, Run]:
    store = FailingStore()
    engine = Engine(
        {"draft": draft, "publish": publish},
        llm=SimulatedLLM({"draft": ["d1", "d2", "d3"]}),
        audit_store=store,
    )
    return engine, store, engine.start(line, triggered_by=BOB, initial={"topic": "x"})


@pytest.mark.parametrize("decision", ["approve", "reject", "edit"])
def test_a_decision_that_cannot_be_recorded_changes_nothing(line: LineDef, decision: str) -> None:
    engine, store, run = _failing(line)
    request = run.pending_gate
    assert request is not None
    before = {a.id: (a.status, a.decided_by) for a in run.artifacts.all()}
    store.fail = {"gate.decided"}
    edits = {request.artifact_ids[0]: "edited"} if decision == "edit" else None
    with pytest.raises(OSError):
        engine.decide(
            run, request.id, principal=ALICE, decision=decision, note="n", replacements=edits
        )
    assert {a.id: (a.status, a.decided_by) for a in run.artifacts.all()} == before
    assert run.pending_gate is request and _status(run) is RunStatus.AWAITING_GATE
    store.fail = set()
    engine.decide(run, request.id, principal=ALICE, decision=Decision.APPROVE)
    assert _status(run) is RunStatus.COMPLETED


def test_an_andon_release_that_cannot_be_recorded_changes_nothing(line: LineDef) -> None:
    engine, store, run = _failing(line)
    engine.pull_andon(run, BOB, "stop")
    budget = run.budget_usd
    store.fail = {"andon.released"}
    with pytest.raises(OSError):
        engine.release_andon(run, BOB, "go", extra_budget_usd=5.0)
    assert run.andon is not None and run.budget_usd == budget
    assert _status(run) is RunStatus.STOPPED


def test_global_andon_is_recorded_before_it_changes_anything(line: LineDef) -> None:
    engine, store, run = _failing(line)
    store.fail = {"andon.pulled"}
    with pytest.raises(OSError):
        engine.pull_global_andon(BOB, "stop all")
    assert engine.global_andon is None and _status(run) is RunStatus.AWAITING_GATE
    store.fail = set()
    engine.pull_global_andon(BOB, "stop all")
    assert _status(run) is RunStatus.STOPPED
    store.fail = {"andon.released"}
    with pytest.raises(OSError):
        engine.release_global_andon(BOB, "go")
    assert engine.global_andon is not None and _status(run) is RunStatus.STOPPED
    store.fail = set()
    engine.release_global_andon(BOB, "go")
    assert engine.global_andon is None and _status(run) is RunStatus.AWAITING_GATE
    with pytest.raises(MagisterError, match="not pulled"):
        engine.release_global_andon(BOB, "again")


def test_a_late_halt_after_a_release_does_not_strand_the_run(engine: Engine, line: LineDef) -> None:
    # A global pull racing a global release: the pull's per-run halt may arrive after the
    # release resumed the run. It must not leave the run STOPPED with no Andon anywhere.
    run = engine.start(line, triggered_by=BOB, initial={"topic": "x"})
    engine.pull_global_andon(BOB, "stop")
    engine.release_global_andon(BOB, "go")
    engine._halt(run)  # the late halt
    assert _status(run) is RunStatus.AWAITING_GATE
