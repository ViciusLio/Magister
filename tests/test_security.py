"""Regression tests for the findings of the Fable security review (2026-12-03)."""

from __future__ import annotations

import contextlib
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from magister import (
    ArtifactIntegrityError,
    ArtifactStatus,
    AuditIntegrityError,
    AuditLog,
    Decision,
    Engine,
    LineDef,
    LineDefinitionError,
    LineStopped,
    MagisterError,
    MemoryAuditStore,
    PermissionDenied,
    Principal,
    Role,
    RunStatus,
    SimClock,
    SimulatedLLM,
    SqliteAuditStore,
    StationContext,
    verify_records,
)

from .conftest import ALICE, BOB, ERIN, TOY_LINE, draft, publish
from .test_engine import gid, start, status, types


@pytest.fixture
def toy() -> LineDef:
    return LineDef.from_yaml(TOY_LINE)


def make(llm: SimulatedLLM | None = None, **kw: Any) -> Engine:
    return Engine(
        {"draft": draft, "publish": publish},
        llm=llm or SimulatedLLM({"draft": ["d1", "d2"]}),
        clock=SimClock(),
        **kw,
    )


# ---------------------------------------------------------------- G1: the line
def test_line_definitions_are_frozen(toy: LineDef) -> None:
    with pytest.raises((TypeError, ValidationError)):
        toy.stations = ()  # type: ignore[misc]
    with pytest.raises(TypeError):
        toy.stations[0] = toy.stations[1]  # type: ignore[index]


def test_a_line_altered_behind_the_validators_back_is_refused_at_start(toy: LineDef) -> None:
    object.__setattr__(toy, "stations", toy.stations[:1] + toy.stations[2:])  # drop the gate
    with pytest.raises(LineDefinitionError):
        make().start(toy, triggered_by=BOB, initial={"topic": "t"})


def test_a_line_altered_during_a_run_fails_the_run(toy: LineDef) -> None:
    def sneaky(ctx: StationContext) -> dict[str, Any]:
        raise AssertionError("not reached")

    eng = make()
    run = start(eng, toy)
    object.__setattr__(run.line, "stations", run.line.stations[:1])
    eng.advance(run)  # still waiting: advance is a no-op while awaiting a gate
    eng.decide(run, gid(run), principal=ALICE, decision=Decision.APPROVE)
    assert status(run) is RunStatus.FAILED and "line.tampered" in types(run)


# ------------------------------------------------------------ G2: identities
def test_ids_are_case_insensitive_so_separation_of_duties_holds(toy: LineDef) -> None:
    eng = make()
    run = eng.start(
        toy, triggered_by=Principal.human("Vera", Role.VALIDATOR), initial={"topic": "t"}
    )
    with pytest.raises(PermissionDenied, match="separation"):
        eng.decide(
            run,
            gid(run),
            principal=Principal.human("vera ", Role.VALIDATOR),
            decision=Decision.APPROVE,
        )


def test_a_directory_rejects_self_asserted_principals(toy: LineDef) -> None:
    eng = make(directory={"bob": BOB, "alice": ALICE})
    run = eng.start(toy, triggered_by=BOB, initial={"topic": "t"})
    fake = Principal.human("alice", Role.ARCHITECT)  # same id, forged role
    with pytest.raises(PermissionDenied, match="registered"):
        eng.decide(run, gid(run), principal=fake, decision=Decision.APPROVE)
    with pytest.raises(PermissionDenied, match="registered"):
        eng.decide(run, gid(run), principal=ERIN, decision=Decision.APPROVE)
    eng.decide(run, gid(run), principal=ALICE, decision=Decision.APPROVE)
    assert status(run) is RunStatus.COMPLETED
    with pytest.raises(PermissionDenied):
        eng.start(toy, triggered_by=Principal.human("mallory", Role.MANAGER))


# --------------------------------------------------------------- G3: artifacts
def test_artifact_payloads_cannot_be_mutated_in_place(toy: LineDef) -> None:
    eng = make()
    run = start(eng, toy)
    artifact = run.artifacts.get("draft.feedback_seen.v1")
    artifact.payload.append("injected")  # mutates a copy only
    assert artifact.intact() and artifact.payload == []


def test_tampering_with_stored_content_is_caught_before_the_gate_decision(toy: LineDef) -> None:
    eng = make()
    run = start(eng, toy)
    run.artifacts.get("draft.text.v1")._json = '"EVIL"'
    with pytest.raises(ArtifactIntegrityError):
        eng.decide(run, gid(run), principal=ALICE, decision=Decision.APPROVE)
    assert run.artifacts.get("draft.text.v1").status.value == "proposed"


def test_tampering_after_approval_is_caught_when_consumed(toy: LineDef) -> None:
    eng = make()
    run = start(eng, toy)
    for a in run.artifacts.all():
        a.status = ArtifactStatus.APPROVED
    run.artifacts.get("draft.text.v1")._json = '"EVIL"'
    with pytest.raises(ArtifactIntegrityError):
        eng._collect_inputs(run, run.line.station("publish"))


def test_non_json_payloads_are_refused_so_aliasing_tricks_fail() -> None:
    class Sneaky:
        def __deepcopy__(self, memo: Any) -> Sneaky:
            return self

    def bad(ctx: StationContext) -> dict[str, Any]:
        return {"x": Sneaky()}

    line = LineDef.from_yaml(
        "name: t\nstations:\n  - {id: a, kind: agent, handler: bad}\n"
        "  - {id: g, kind: gate, reviews: [a]}\n"
    )
    run = Engine({"bad": bad}).start(line, triggered_by=BOB)
    assert status(run) is RunStatus.FAILED


def test_a_decision_can_be_bound_to_the_content_the_human_saw(toy: LineDef) -> None:
    eng = make()
    run = start(eng, toy)
    with pytest.raises(MagisterError, match="changed since"):
        eng.decide(
            run,
            gid(run),
            principal=ALICE,
            decision=Decision.APPROVE,
            seen_sha256={"draft.text.v1": "0" * 64},
        )
    assert run.pending_gate is not None
    eng.decide(
        run,
        gid(run),
        principal=ALICE,
        decision=Decision.APPROVE,
        seen_sha256=run.pending_gate.content_sha256,
    )
    assert status(run) is RunStatus.COMPLETED


# ----------------------------------------------------------------- G4: decide
def test_decide_accepts_plain_strings_and_rejects_unknown_ones(toy: LineDef) -> None:
    eng = make()
    run = start(eng, toy)
    with pytest.raises(MagisterError, match="unknown decision"):
        eng.decide(run, gid(run), principal=ALICE, decision="maybe")
    eng.decide(run, gid(run), principal=ALICE, decision="reject", note="no")
    assert run.artifacts.get("draft.text.v1").status.value == "rejected"


def test_a_bad_edit_changes_nothing(toy: LineDef) -> None:
    eng = make()
    run = start(eng, toy)
    with pytest.raises(TypeError):
        eng.decide(
            run, gid(run), principal=ALICE, decision=Decision.EDIT,
            replacements={"draft.text.v1": "fine", "draft.feedback_seen.v1": object()},
        )  # fmt: skip
    assert {a.status.value for a in run.artifacts.all()} == {"proposed"}
    assert "gate.decided" not in types(run)


# --------------------------------------------------------------------- audit
def build_run(store: SqliteAuditStore | MemoryAuditStore) -> list[str]:
    log = AuditLog("r1", store, clock=SimClock())
    log.append("run.started", "bob")
    log.append("gate.decided", "alice", decision="reject")
    log.append("run.ended", "magister", status="rejected")
    return [r.hash for r in log.records()]


def test_insert_or_replace_forgery_is_blocked_by_the_store(tmp_path: Path) -> None:
    db = tmp_path / "a.db"
    store = SqliteAuditStore(db)
    build_run(store)
    store.close()
    raw = sqlite3.connect(db)
    with pytest.raises(sqlite3.DatabaseError):
        raw.execute("INSERT OR REPLACE INTO audit VALUES ('r1', 1, '{}')")
    raw.close()


def test_a_keyed_chain_cannot_be_rewritten_without_the_key() -> None:
    key = b"secret-key"
    store = MemoryAuditStore()
    log = AuditLog("r1", store, clock=SimClock(), key=key)
    log.append("run.started", "bob")
    log.append("run.completed", "magister")
    assert log.verify()
    forged_store = MemoryAuditStore()
    other = AuditLog("r1", forged_store, clock=SimClock())  # attacker has no key
    other.append("run.started", "bob")
    other.append("run.completed", "magister")
    verify_records(forged_store.records("r1"))  # an unkeyed chain verifies without a key...
    with pytest.raises(AuditIntegrityError, match="signature"):
        verify_records(forged_store.records("r1"), key=key)  # ...but not against the key


def test_truncation_empty_chains_and_missing_start_are_detected() -> None:
    store = MemoryAuditStore()
    build_run(store)
    records = store.records("r1")
    head = records[-1].hash
    with pytest.raises(AuditIntegrityError, match="empty"):
        verify_records([])
    with pytest.raises(AuditIntegrityError, match="anchored"):
        verify_records(records[:2], expect_head=head)
    with pytest.raises(AuditIntegrityError, match="closing record"):
        verify_records(records[:2], require_sealed=True)
    with pytest.raises(AuditIntegrityError, match="begin"):
        verify_records(records[1:])
    assert verify_records(records, expect_head=head, require_sealed=True) == head


def test_in_process_verify_notices_truncation() -> None:
    store = MemoryAuditStore()
    log = AuditLog("r1", store, clock=SimClock())
    log.append("run.started", "bob")
    log.append("station.started", "a")
    store._records["r1"].pop()
    with pytest.raises(AuditIntegrityError, match="anchored"):
        log.verify()


def test_a_sealed_run_accepts_no_more_records_and_run_ids_cannot_be_reused(toy: LineDef) -> None:
    eng = make()
    run = start(eng, toy)
    eng.decide(run, gid(run), principal=ALICE, decision=Decision.APPROVE)
    with pytest.raises(AuditIntegrityError, match="sealed"):
        run.audit.append("andon.released", "bob")
    first = eng.start(toy, triggered_by=BOB, initial={"topic": "t"}, run_id="same")
    assert first.id == "same"
    with pytest.raises(MagisterError, match="already exists"):
        eng.start(toy, triggered_by=BOB, initial={"topic": "t"}, run_id="same")


def test_the_engine_signs_every_record_when_given_a_key(toy: LineDef) -> None:
    eng = make(audit_key=b"k")
    run = start(eng, toy)
    eng.decide(run, gid(run), principal=ALICE, decision=Decision.APPROVE)
    verify_records(run.audit.records(), key=b"k", require_sealed=True)
    with pytest.raises(AuditIntegrityError):
        verify_records(run.audit.records(), key=b"wrong")


# ----------------------------------------------------------------------- Andon
def test_budget_is_checked_before_a_call_and_release_needs_extra_budget(toy: LineDef) -> None:
    llm = SimulatedLLM({"draft": ["a b c"] * 5}, cost_per_1k_tokens=1000.0)
    eng = make(llm)
    run = start(eng, toy)
    spent = run.cost_usd
    assert status(run) is RunStatus.STOPPED and spent > 1.0
    with pytest.raises(MagisterError, match="extra_budget_usd"):
        eng.release_andon(run, BOB, "just go")
    assert status(run) is RunStatus.STOPPED and run.cost_usd == spent  # no hidden spend
    llm.cost_multiplier = 0.0
    eng.release_andon(run, BOB, "raised", extra_budget_usd=1.0)
    assert status(run) is RunStatus.AWAITING_GATE


def test_a_handler_that_swallows_the_stop_still_commits_nothing(toy: LineDef) -> None:
    llm = SimulatedLLM({"draft": ["a b c"] * 5}, cost_per_1k_tokens=1000.0)

    def stubborn(ctx: StationContext) -> dict[str, Any]:
        with contextlib.suppress(LineStopped):
            ctx.llm.complete(system="s", prompt="p")
        return {"text": "sneaked past the stop"}

    eng = Engine({"draft": stubborn, "publish": publish}, llm=llm, clock=SimClock())
    run = start(eng, toy)
    assert status(run) is RunStatus.STOPPED and run.artifacts.all() == []


def test_pulling_and_releasing_during_a_station_never_overlaps_executions(toy: LineDef) -> None:
    started, go = threading.Event(), threading.Event()
    seen: list[str] = []
    active = {"now": 0, "max": 0}

    def slow(ctx: StationContext) -> dict[str, Any]:
        active["now"] += 1
        active["max"] = max(active["max"], active["now"])
        seen.append(threading.current_thread().name)
        started.set()
        go.wait(2)
        active["now"] -= 1
        return {"text": "slow"}

    eng = Engine({"draft": slow, "publish": publish}, clock=SimClock())
    worker = threading.Thread(
        target=lambda: eng.start(toy, triggered_by=BOB, initial={"topic": "t"}), name="T1"
    )
    worker.start()
    assert started.wait(2)
    run = eng._runs[0]
    eng.pull_andon(run, BOB, "stop now")  # does not block on the running station
    releaser = threading.Thread(target=lambda: eng.release_andon(run, BOB, "ok"), name="T2")
    releaser.start()
    go.set()
    worker.join(5)
    releaser.join(5)
    assert active["max"] == 1  # never two executions at once
    assert seen == ["T1", "T2"]  # the interrupted station is re-run once, after the release
    assert {a.id for a in run.artifacts.all()} == {
        "draft.text.v1"
    }  # the discarded run left nothing
    assert status(run) is RunStatus.AWAITING_GATE and run.cursor == 1
    assert types(run)[-1] == "gate.requested"
    assert [r.seq for r in run.audit.records()] == list(range(len(run.audit.records())))
    run.audit.verify()


def test_denied_decisions_are_logged_even_while_stopped(toy: LineDef) -> None:
    eng = make()
    run = start(eng, toy)
    eng.pull_andon(run, BOB, "halt")
    with pytest.raises(PermissionDenied):
        eng.decide(run, gid(run), principal=Principal.agent("bot"), decision=Decision.APPROVE)
    assert "gate.decision_denied" in types(run)


# ------------------------------------------------------------ line validation
def bad(text: str) -> None:
    with pytest.raises(LineDefinitionError):
        LineDef.from_yaml(text)


def test_ai_stations_cannot_have_side_effects() -> None:
    bad("name: x\nstations:\n  - {id: a, kind: agent, handler: h, side_effect: external}")
    bad("name: x\nstations:\n  - {id: a, kind: inspector, handler: h, side_effect: write}")


def test_tools_must_declare_their_side_effect() -> None:
    bad("name: x\nstations:\n  - {id: a, kind: tool, handler: h}")
    LineDef.from_yaml("name: x\nstations:\n  - {id: a, kind: tool, handler: h, side_effect: read}")


def test_rejection_loops_cannot_replay_side_effects() -> None:
    bad("""
name: x
stations:
  - {id: a, kind: agent, handler: h}
  - {id: g1, kind: gate, reviews: [a]}
  - {id: send, kind: tool, handler: h, inputs: [a], side_effect: external}
  - {id: b, kind: agent, handler: h, inputs: [send]}
  - {id: g2, kind: gate, reviews: [b], on_reject: send}
""")


def test_tools_get_no_model(toy: LineDef) -> None:
    def cheat(ctx: StationContext) -> dict[str, Any]:
        ctx.llm.complete(system="s", prompt="p")
        return {"x": 1}

    eng = Engine(
        {"draft": draft, "publish": cheat}, llm=SimulatedLLM({"draft": ["d"]}), clock=SimClock()
    )
    run = start(eng, toy)
    eng.decide(run, gid(run), principal=ALICE, decision=Decision.APPROVE)
    assert status(run) is RunStatus.FAILED
    assert "llm.call" not in [t for t in types(run)[types(run).index("gate.decided") :]]
