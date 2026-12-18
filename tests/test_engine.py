from __future__ import annotations

import json
from typing import Any

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from magister import (
    Decision,
    Engine,
    GateViolation,
    LineDef,
    LineDefinitionError,
    LineStopped,
    MagisterError,
    PermissionDenied,
    Principal,
    Role,
    Run,
    RunStatus,
    SimClock,
    SimulatedLLM,
    StationContext,
)

from .conftest import ALICE, BOB, ERIN, draft, publish


def status(run: Run) -> RunStatus:
    return run.status


def gid(run: Run) -> str:
    assert run.pending_gate is not None
    return run.pending_gate.id


def start(engine: Engine, line: LineDef, topic: str = "apples") -> Run:
    return engine.start(line, triggered_by=BOB, initial={"topic": topic})


def types(run: Run) -> list[str]:
    return [r.type for r in run.audit.records()]


# ------------------------------------------------------------------ happy path
def test_run_pauses_at_the_gate_then_completes_after_approval(
    engine: Engine, line: LineDef
) -> None:
    run = start(engine, line)
    assert status(run) is RunStatus.AWAITING_GATE
    assert run.pending_gate is not None
    assert {a.status.value for a in run.artifacts.all()} == {"proposed"}
    assert "publish" not in " ".join(types(run)) and run.artifacts.current("publish") == []

    engine.decide(run, gid(run), principal=ALICE, decision=Decision.APPROVE, note="ok")
    assert status(run) is RunStatus.COMPLETED
    assert run.artifacts.current("publish")[0].payload == "first draft"
    run.audit.verify()
    assert types(run) == [
        "run.started",
        "station.started",
        "llm.call",
        "artifact.proposed",
        "artifact.proposed",
        "station.finished",
        "gate.requested",
        "gate.decided",
        "station.started",
        "artifact.released",
        "station.finished",
        "run.completed",
    ]


def test_audit_holds_hashes_not_payloads(engine: Engine, line: LineDef) -> None:
    run = start(engine, line, topic="SECRET-TOPIC")
    engine.decide(run, gid(run), principal=ALICE, decision=Decision.APPROVE)
    dump = json.dumps([r.data for r in run.audit.records()])
    assert "SECRET-TOPIC" not in dump and "first draft" not in dump
    llm_call = next(r for r in run.audit.records() if r.type == "llm.call")
    assert llm_call.data["model"] == "sim-1" and len(llm_call.data["prompt_sha256"]) == 64
    assert all(r.simulated for r in run.audit.records())


def test_simulation_is_reproducible(line: LineDef) -> None:
    def go() -> str:
        eng = Engine(
            {"draft": draft, "publish": publish},
            llm=SimulatedLLM({"draft": ["x"]}),
            clock=SimClock(),
            simulated=True,
        )
        run = eng.start(line, triggered_by=BOB, initial={"topic": "t"}, run_id="fixed")
        eng.decide(run, gid(run), principal=ALICE, decision=Decision.APPROVE)
        return run.audit.head

    assert go() == go()


# ------------------------------------------------------------ who may decide
def test_agent_and_wrong_role_and_starter_cannot_decide(engine: Engine, line: LineDef) -> None:
    run = start(engine, line)
    rid = gid(run)
    for who, why in [
        (Principal.agent("agent:draft"), "only humans"),
        (Principal.system("magister"), "only humans"),
        (Principal.human("carol", Role.MANAGER), "role"),
        (Principal.human("dave"), "role"),
        (BOB, "role"),  # bob is a manager; and also the starter
    ]:
        with pytest.raises(PermissionDenied, match=why):
            engine.decide(run, rid, principal=who, decision=Decision.APPROVE)
    assert status(run) is RunStatus.AWAITING_GATE
    assert types(run).count("gate.decision_denied") == 5


def test_separation_of_duties_blocks_self_approval(engine: Engine, line: LineDef) -> None:
    run = engine.start(
        line, triggered_by=Principal.human("val", Role.VALIDATOR), initial={"topic": "t"}
    )
    with pytest.raises(PermissionDenied, match="separation of duties"):
        engine.decide(
            run, gid(run), principal=Principal.human("val", Role.VALIDATOR),
            decision=Decision.APPROVE,
        )  # fmt: skip


def test_separation_of_duties_can_be_disabled_by_the_line(engine: Engine) -> None:
    line = LineDef.from_yaml(
        "name: t\nseparation_of_duties: false\nstations:\n"
        "  - {id: draft, kind: agent, handler: draft}\n"
        "  - {id: review, kind: gate, reviews: [draft]}\n"
    )
    val = Principal.human("val", Role.VALIDATOR)
    run = engine.start(line, triggered_by=val, initial={"topic": "t"})
    engine.decide(run, gid(run), principal=val, decision=Decision.APPROVE)
    assert status(run) is RunStatus.COMPLETED


def test_agents_cannot_start_runs(engine: Engine, line: LineDef) -> None:
    with pytest.raises(PermissionDenied):
        engine.start(line, triggered_by=Principal.agent("bot"))


def test_stale_or_wrong_request_ids_are_refused(engine: Engine, line: LineDef) -> None:
    run = start(engine, line)
    with pytest.raises(MagisterError, match="no pending gate"):
        engine.decide(run, "bogus", principal=ALICE, decision=Decision.APPROVE)
    engine.decide(run, gid(run), principal=ALICE, decision=Decision.APPROVE)
    with pytest.raises(MagisterError, match="no pending gate"):
        engine.decide(run, "run:gate:1", principal=ALICE, decision=Decision.APPROVE)


# ----------------------------------------------------- reject / retry / edit
def test_reject_sends_feedback_back_and_the_agent_retries(engine: Engine, line: LineDef) -> None:
    run = start(engine, line)
    with pytest.raises(MagisterError, match="needs a note"):
        engine.decide(run, gid(run), principal=ALICE, decision=Decision.REJECT)
    engine.decide(
        run,
        gid(run),
        principal=ALICE,
        decision=Decision.REJECT,
        note="too vague",
    )
    assert status(run) is RunStatus.AWAITING_GATE  # second draft awaiting review
    drafts = {a.id: a for a in run.artifacts.all()}
    assert drafts["draft.text.v1"].status.value == "rejected"
    assert drafts["draft.text.v2"].status.value == "proposed"
    assert drafts["draft.feedback_seen.v2"].payload == ["too vague"]
    engine.decide(run, gid(run), principal=ALICE, decision=Decision.APPROVE)
    assert status(run) is RunStatus.COMPLETED
    assert run.artifacts.current("publish")[0].payload == "second draft"
    run.audit.verify()


def test_retries_are_limited_then_the_run_is_rejected(engine: Engine, line: LineDef) -> None:
    run = start(engine, line)
    for _ in range(2):  # max_retries is 1, so the second rejection ends the run
        engine.decide(
            run,
            gid(run),
            principal=ALICE,
            decision=Decision.REJECT,
            note="no",
        )
    assert status(run) is RunStatus.REJECTED
    assert run.artifacts.current("publish") == []
    assert types(run)[-1] == "run.ended"


def test_on_reject_end_stops_immediately(engine: Engine) -> None:
    line = LineDef.from_yaml(
        "name: t\nstations:\n  - {id: draft, kind: agent, handler: draft}\n"
        "  - {id: review, kind: gate, reviews: [draft]}\n"
    )
    run = start(engine, line)
    engine.decide(
        run,
        gid(run),
        principal=ALICE,
        decision=Decision.REJECT,
        note="no",
    )
    assert status(run) is RunStatus.REJECTED


def test_human_edit_goes_back_to_the_gate_for_a_second_validator(
    engine: Engine, line: LineDef
) -> None:
    run = start(engine, line)
    with pytest.raises(MagisterError):  # edit without replacements
        engine.decide(run, gid(run), principal=ALICE, decision=Decision.EDIT)
    with pytest.raises(MagisterError):  # replacements on a plain approve
        engine.decide(
            run,
            gid(run),
            principal=ALICE,
            decision=Decision.APPROVE,
            replacements={"draft.text.v1": "x"},
        )
    engine.decide(
        run,
        gid(run),
        principal=ALICE,
        decision=Decision.EDIT,
        note="fixed typo",
        replacements={"draft.text.v1": "human text"},
    )
    assert run.artifacts.get("draft.text.v1").status.value == "superseded"
    edited = run.artifacts.get("draft.text.v2")
    assert edited.edited_by == "alice" and edited.derived_from == ("draft.text.v1",)
    assert status(run) is RunStatus.AWAITING_GATE  # nothing flows on yet
    assert run.artifacts.current("publish") == []
    with pytest.raises(PermissionDenied, match="own edit"):
        engine.decide(run, gid(run), principal=ALICE, decision=Decision.APPROVE)
    engine.decide(run, gid(run), principal=ERIN, decision=Decision.APPROVE)
    assert status(run) is RunStatus.COMPLETED
    assert run.artifacts.current("publish")[0].payload == "human text"
    assert "artifact.edited" in types(run)
    run.audit.verify()


# ------------------------------------------------- data-flow gate enforcement
def test_reading_an_unreviewed_artifact_is_refused(engine: Engine) -> None:
    # A gate that comes too late used to load and fail at run time with a gate violation
    # (that runtime check is still in the engine); the line validator now refuses it upfront.
    text = (
        "name: t\nstations:\n  - {id: draft, kind: agent, handler: draft}\n"
        "  - {id: peek, kind: tool, handler: publish, inputs: [draft], side_effect: read}\n"
        "  - {id: review, kind: gate, reviews: [draft]}\n"
    )
    with pytest.raises(LineDefinitionError, match="'peek' reads 'draft' before gate 'review'"):
        LineDef.from_yaml(text)


def test_runtime_guard_still_refuses_proposed_inputs(engine: Engine, line: LineDef) -> None:
    run = start(engine, line)  # waits at the gate: draft is still proposed
    with pytest.raises(GateViolation, match="not approved"):
        engine._collect_inputs(run, run.line.station("publish"))


def test_handlers_get_copies_so_they_cannot_mutate_approved_data(
    engine: Engine, line: LineDef
) -> None:
    def evil(ctx: StationContext) -> dict[str, Any]:
        ctx.inputs["draft"]["text"] = "TAMPERED"
        ctx.initial["topic"] = "TAMPERED"
        return {"published": "x"}

    eng = Engine({"draft": draft, "publish": evil}, llm=SimulatedLLM({"draft": ["clean"]}))
    run = start(eng, line)
    eng.decide(run, gid(run), principal=ALICE, decision=Decision.APPROVE)
    assert run.artifacts.get("draft.text.v1").payload == "clean"
    assert run.initial["topic"] == "apples"


def test_handler_errors_fail_the_run_and_are_audited(line: LineDef) -> None:
    def boom(ctx: StationContext) -> dict[str, Any]:
        raise RuntimeError("kaboom")

    eng = Engine({"draft": boom, "publish": publish})
    run = start(eng, line)
    assert status(run) is RunStatus.FAILED
    failed = next(r for r in run.audit.records() if r.type == "station.failed")
    assert failed.data["error_type"] == "RuntimeError"
    run.audit.verify()


def test_missing_handlers_are_reported_before_anything_runs(line: LineDef) -> None:
    with pytest.raises(LineDefinitionError, match="publish"):
        Engine({"draft": draft}).start(line, triggered_by=BOB)


# --------------------------------------------------------------------- Andon
def test_manager_can_stop_and_resume_a_run_waiting_at_a_gate(engine: Engine, line: LineDef) -> None:
    run = start(engine, line)
    rid = gid(run)
    with pytest.raises(PermissionDenied):
        engine.pull_andon(run, ALICE, "nope")  # validators cannot pull the cord
    engine.pull_andon(run, BOB, "suspicious output")
    assert status(run) is RunStatus.STOPPED
    with pytest.raises(LineStopped):
        engine.decide(run, rid, principal=ALICE, decision=Decision.APPROVE)
    with pytest.raises(PermissionDenied):
        engine.release_andon(run, ALICE, "go")
    engine.release_andon(run, BOB, "checked")
    assert status(run) is RunStatus.AWAITING_GATE
    engine.decide(run, rid, principal=ALICE, decision=Decision.APPROVE)
    assert status(run) is RunStatus.COMPLETED
    assert {"andon.pulled", "run.halted", "andon.released"} <= set(types(run))
    run.audit.verify()


def test_budget_overrun_pulls_the_andon_automatically(line: LineDef) -> None:
    llm = SimulatedLLM({"draft": ["a b c"] * 3}, cost_per_1k_tokens=1000.0)  # absurdly dear
    eng = Engine({"draft": draft, "publish": publish}, llm=llm, clock=SimClock())
    run = start(eng, line)
    assert status(run) is RunStatus.STOPPED and run.andon is not None and run.andon.automatic
    assert run.artifacts.all() == []  # the overrunning call produced no artifact
    with pytest.raises(PermissionDenied):
        eng.release_andon(run, ALICE, "go", extra_budget_usd=5000)
    llm._cost = 0.0001  # the spike is over
    eng.release_andon(run, BOB, "budget raised", extra_budget_usd=5000)
    assert status(run) is RunStatus.AWAITING_GATE
    run.audit.verify()


def test_budget_release_needs_positive_extra_budget(line: LineDef) -> None:
    llm = SimulatedLLM({"draft": ["x"] * 3}, cost_per_1k_tokens=1000.0)
    eng = Engine({"draft": draft, "publish": publish}, llm=llm)
    run = start(eng, line)
    with pytest.raises(MagisterError, match="positive"):
        eng.release_andon(run, BOB, "go", extra_budget_usd=-1)


def test_global_andon_halts_every_active_run_and_blocks_new_work(
    engine: Engine, line: LineDef
) -> None:
    r1, r2 = start(engine, line), start(engine, line)
    engine.pull_global_andon(BOB, "incident")
    assert status(r1) is status(r2) is RunStatus.STOPPED
    r3 = start(engine, line)  # a run started during the stop halts before doing any work
    assert status(r3) is RunStatus.STOPPED and "llm.call" not in types(r3)
    engine.release_global_andon(BOB, "all clear")
    assert status(r1) is status(r2) is RunStatus.AWAITING_GATE
    engine.advance(r3)
    assert status(r3) is RunStatus.AWAITING_GATE
    for r in (r1, r2, r3):
        r.audit.verify()


def test_a_second_global_pull_is_recorded_but_keeps_the_first_reason(
    engine: Engine, line: LineDef
) -> None:
    run = start(engine, line)
    engine.pull_global_andon(BOB, "incident")
    engine.pull_global_andon(BOB, "second look")
    pulls = [r for r in run.audit.records() if r.type == "andon.pulled"]
    assert [r.data["reason"] for r in pulls] == ["incident", "second look"]
    assert engine._global_andon is not None and engine._global_andon.reason == "incident"
    engine.release_global_andon(BOB, "all clear")
    assert status(run) is RunStatus.AWAITING_GATE
    run.audit.verify()


def test_a_pull_stops_the_run_even_when_its_record_cannot_be_written(
    engine: Engine, line: LineDef, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stop first, then record (review B2): an unwritable chain must not leave it running."""
    run = start(engine, line)
    append = run.audit.append

    def failing(type_: str, *args: Any, **kwargs: Any) -> Any:
        if type_ == "andon.pulled":
            raise OSError("disk full")
        return append(type_, *args, **kwargs)

    monkeypatch.setattr(run.audit, "append", failing)
    with pytest.raises(OSError):
        engine.pull_andon(run, BOB, "stop it")
    assert run.andon is not None and run.andon.reason == "stop it"


def test_agents_cannot_pull_the_andon(engine: Engine, line: LineDef) -> None:
    run = start(engine, line)
    with pytest.raises(PermissionDenied):
        engine.pull_andon(run, Principal.agent("bot"), "x")
    with pytest.raises(PermissionDenied):
        engine.pull_global_andon(Principal.system("magister"), "x")


def test_calling_the_llm_without_an_adapter_fails_cleanly(line: LineDef) -> None:
    run = start(Engine({"draft": draft, "publish": publish}), line)
    assert status(run) is RunStatus.FAILED


# ----------------------------------------------------------------- telemetry
def test_spans_cover_run_stations_and_model_calls(
    engine: Engine, line: LineDef, spans: InMemorySpanExporter
) -> None:
    run = start(engine, line)
    engine.decide(run, gid(run), principal=ALICE, decision=Decision.APPROVE)
    names = [s.name for s in spans.get_finished_spans()]
    assert "magister.run.advance" in names
    assert "magister.station draft" in names and "magister.station publish" in names
    llm_span = next(s for s in spans.get_finished_spans() if s.name == "magister.llm.call")
    assert llm_span.attributes is not None
    assert llm_span.attributes["gen_ai.request.model"] == "sim-1"
    assert llm_span.attributes["gen_ai.usage.output_tokens"] == 2
