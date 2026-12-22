"""Run state, pending gates and the Andon across restarts (ADR 0013).

A "restart" is a new Engine on the same SQLite file: the old engine is dropped without any
shutdown hook, as after a crash. A crash *inside* a station is a BaseException raised by a
handler, which the engine does not catch (like a killed process, nothing is saved after it).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from magister import (
    Decision,
    Engine,
    LineDef,
    LineStopped,
    SimClock,
    SimulatedLLM,
    SqliteAuditStore,
    StationContext,
    verify_records,
)
from magister.engine import CONTROL_CHAIN_KEY, RestoredRun, Run, RunBinding, RunStatus
from magister.state import STATE_FORMAT as STATE_FORMAT_NOW
from magister.state import MemoryRunStateStore, SqliteRunStateStore, state_mac

from .conftest import ALICE, BOB, TOY_LINE

KEY = b"t" * 32  # test key, obviously fake
ANSWERS = ["first draft", "second draft", "third draft"]

TWO_TOOLS = """
name: two_tools
version: 1
stations:
  - {id: a, kind: tool, handler: a, side_effect: read}
  - {id: b, kind: tool, handler: b, inputs: [a], side_effect: write}
"""


class Crash(BaseException):
    """Stands for the process dying: the engine does not catch it."""


class World:
    """Side effects the handlers had, shared by every engine of a test (the outside world)."""

    def __init__(self) -> None:
        self.published: list[str] = []
        self.crash_on_publish = False
        self.binds: list[RestoredRun] = []

    def handlers(self) -> dict[str, Any]:
        def draft(ctx: StationContext) -> dict[str, Any]:
            reply = ctx.llm.complete(system="You draft.", prompt=f"topic={ctx.initial['topic']}")
            return {"text": reply.text, "feedback_seen": ctx.feedback}

        def publish(ctx: StationContext) -> dict[str, Any]:
            self.published.append(ctx.inputs["draft"]["text"])  # the side effect happens
            if self.crash_on_publish:
                self.crash_on_publish = False
                raise Crash  # ...and the process dies before the station finishes
            return {"published": ctx.inputs["draft"]["text"]}

        return {"draft": draft, "publish": publish}

    def rebind(self, restored: RestoredRun) -> RunBinding:
        self.binds.append(restored)
        return RunBinding(handlers=self.handlers(), llm=SimulatedLLM({"draft": ANSWERS}))


class Site:
    """One database file; each `engine()` call is a new process on it."""

    def __init__(self, path: Path, *, key: bytes | None = KEY) -> None:
        self.path = path
        self.key = key
        self.closers: list[Callable[[], None]] = []

    def engine(self, state: Any = None) -> tuple[Engine, SqliteAuditStore, Any]:
        store = SqliteAuditStore(self.path)
        state = state if state is not None else SqliteRunStateStore(self.path)
        self.closers += [store.close, getattr(state, "close", lambda: None)]
        engine = Engine(
            {}, audit_store=store, clock=SimClock(), audit_key=self.key, state_store=state
        )
        return engine, store, state


@pytest.fixture
def site(tmp_path: Path) -> Iterator[Site]:
    s = Site(tmp_path / "magister.db")
    yield s
    for close in s.closers:
        close()


@pytest.fixture
def line() -> LineDef:
    return LineDef.from_yaml(TOY_LINE)


def _start(engine: Engine, line: LineDef, world: World, **extra: Any) -> Run:
    return engine.start(
        line,
        triggered_by=BOB,
        initial={"topic": "x"},
        handlers=world.handlers(),
        llm=SimulatedLLM({"draft": ANSWERS}),
        people_simulated=False,
        host_data={"workspace": "w1"},
        **extra,
    )


def _status(run: Run) -> RunStatus:
    return run.status  # read through a call, so mypy does not narrow between actions


def _only(engine: Engine) -> Run:
    (run,) = engine.runs()
    return run


def _types(store: SqliteAuditStore, run_id: str) -> list[str]:
    return [r.type for r in store.records(run_id)]


def _approve(engine: Engine, run: Run, who: Any = ALICE, **extra: Any) -> Run:
    gate = run.pending_gate
    assert gate is not None
    return engine.decide(
        run,
        gate.id,
        principal=who,
        decision=Decision.APPROVE,
        seen_sha256=gate.content_sha256,
        **extra,
    )


# ------------------------------------------------------------- pending gate across a restart
def test_a_pending_gate_survives_a_restart_and_the_run_completes(site: Site, line: LineDef) -> None:
    world = World()
    first, _, _ = site.engine()
    run = _start(first, line, world)
    assert _status(run) is RunStatus.AWAITING_GATE
    request = run.pending_gate
    assert request is not None

    second, store, state = site.engine()  # the first process is gone, without any shutdown
    report = second.restore(world.rebind)
    assert report.restored == [run.id] and report.ended == {}
    assert world.binds[0].host_data == {"workspace": "w1"} and world.binds[0].model_simulated
    again = _only(second)
    assert _status(again) is RunStatus.AWAITING_GATE
    assert again.pending_gate == request  # same request id and content hashes

    done = _approve(second, again)
    assert _status(done) is RunStatus.COMPLETED
    assert world.published == ["first draft"]
    records = store.records(run.id)
    verify_records(records, key=KEY, require_sealed=True)
    assert "run.restored" in _types(store, run.id)
    assert state.items() == []  # an ended run's state is removed


def test_a_rejection_after_a_restart_continues_the_simulated_script(
    site: Site, line: LineDef
) -> None:
    world = World()
    first, _, _ = site.engine()
    run = _start(first, line, world)
    second, store, _ = site.engine()
    second.restore(world.rebind)
    again = _only(second)
    gate = again.pending_gate
    assert gate is not None
    second.decide(again, gate.id, principal=ALICE, decision="reject", note="too short")
    # The fresh simulator skipped the answer the run already had (counted from the chain).
    drafts = {a.name: a.payload for a in again.artifacts.current("draft")}
    assert drafts == {"text": "second draft", "feedback_seen": ["too short"]}
    assert _approve(second, again).status is RunStatus.COMPLETED
    verify_records(store.records(run.id), key=KEY, require_sealed=True)


def test_refusals_after_the_last_save_do_not_block_a_restore(site: Site, line: LineDef) -> None:
    world = World()
    first, _, _ = site.engine()
    run = _start(first, line, world)
    with pytest.raises(Exception, match="role does not allow"):
        _approve(first, run, who=BOB)  # a manager: refused and recorded, state not saved
    second, store, _ = site.engine()
    assert second.restore(world.rebind).restored == [run.id]
    assert _approve(second, _only(second)).status is RunStatus.COMPLETED
    verify_records(store.records(run.id), key=KEY, require_sealed=True)


# --------------------------------------------------------------------------- the Andon
def test_a_pulled_global_andon_stays_pulled_across_a_restart(site: Site, line: LineDef) -> None:
    world = World()
    first, _, _ = site.engine()
    run = _start(first, line, world)
    first.pull_global_andon(BOB, "incident 42")
    assert _status(run) is RunStatus.STOPPED
    control = first.control_chain_id

    second, store, state = site.engine()
    report = second.restore(world.rebind)
    assert report.global_andon and report.restored == [run.id]
    andon = second.global_andon
    assert andon is not None and andon.reason == "incident 42" and andon.by == BOB.id
    assert second.control_chain_id == control == state.get_value(CONTROL_CHAIN_KEY)
    again = _only(second)
    assert _status(again) is RunStatus.STOPPED
    with pytest.raises(LineStopped):
        _approve(second, again)
    # A run started now is stopped before its first station.
    fresh = _start(second, line, world)
    assert _status(fresh) is RunStatus.STOPPED and world.published == []

    second.release_global_andon(BOB, "incident closed")
    assert _status(again) is RunStatus.AWAITING_GATE
    assert _approve(second, again).status is RunStatus.COMPLETED
    assert control is not None
    verify_records(store.records(control), key=KEY)
    assert "engine.restored" in _types(store, control)
    verify_records(store.records(run.id), key=KEY, require_sealed=True)


def test_a_released_global_andon_stays_released(site: Site, line: LineDef) -> None:
    world = World()
    first, _, _ = site.engine()
    _start(first, line, world)
    first.pull_global_andon(BOB, "check")
    first.release_global_andon(BOB, "fine")
    second, _, _ = site.engine()
    assert not second.restore(world.rebind).global_andon
    assert second.global_andon is None
    assert _only(second).status is RunStatus.AWAITING_GATE


def test_an_unverifiable_control_chain_means_the_andon_is_pulled(site: Site, line: LineDef) -> None:
    world = World()
    first, _, state = site.engine()
    first.pull_global_andon(BOB, "x")
    first.release_global_andon(BOB, "y")
    state.set_value(CONTROL_CHAIN_KEY, "control-gone")  # the chain is missing (truncated)

    second, store, _ = site.engine()
    assert second.restore(world.rebind).global_andon
    andon = second.global_andon
    assert andon is not None and andon.reason == "control_chain_unverifiable" and andon.automatic
    new = second.control_chain_id
    assert new is not None and new != "control-gone"
    assert state.get_value(CONTROL_CHAIN_KEY) == new
    verify_records(store.records(new), key=KEY)


def test_a_run_andon_stays_pulled_across_a_restart(site: Site, line: LineDef) -> None:
    world = World()
    first, _, _ = site.engine()
    run = _start(first, line, world)
    first.pull_andon(run, BOB, "looks odd")
    second, _, _ = site.engine()
    second.restore(world.rebind)
    again = _only(second)
    assert _status(again) is RunStatus.STOPPED and again.andon is not None
    assert again.andon.reason == "looks odd"
    second.release_andon(again, BOB, "checked")
    assert _status(again) is RunStatus.AWAITING_GATE


def test_a_second_pull_keeps_the_first_reason_across_a_restart(site: Site, line: LineDef) -> None:
    """Every pull is recorded, the first reason stays, and restore reads it so (review B1)."""
    world = World()
    first, store, _ = site.engine()
    run = _start(first, line, world)
    first.pull_andon(run, BOB, "first")
    first.pull_andon(run, BOB, "second")
    assert _types(store, run.id).count("andon.pulled") == 2
    second, _, _ = site.engine()
    second.restore(world.rebind)
    again = _only(second)
    assert _status(again) is RunStatus.STOPPED and again.andon is not None
    assert again.andon.reason == "first"
    second.release_andon(again, BOB, "checked")
    assert _status(again) is RunStatus.AWAITING_GATE


def test_a_manual_pull_after_an_automatic_one_survives_a_restart(site: Site, line: LineDef) -> None:
    world = World()
    first, _, _ = site.engine()
    run = _start(first, line, world)
    first._auto_andon(run, "budget_exceeded")
    first.pull_andon(run, BOB, "and I agree")
    second, _, _ = site.engine()
    second.restore(world.rebind)
    again = _only(second)
    assert _status(again) is RunStatus.STOPPED and again.andon is not None
    assert again.andon.reason == "budget_exceeded" and again.andon.automatic


# ---------------------------------------------------------- a station executing at the crash
def test_a_station_with_side_effects_interrupted_by_a_crash_is_never_re_run(
    site: Site, line: LineDef
) -> None:
    world = World()
    first, _, _ = site.engine()
    run = _start(first, line, world)
    world.crash_on_publish = True
    with pytest.raises(Crash):
        _approve(first, run)
    assert world.published == ["first draft"]  # the side effect happened once

    second, store, state = site.engine()
    report = second.restore(world.rebind)
    assert report.restored == []
    assert "not re-run" in report.ended[run.id]
    assert world.published == ["first draft"]  # never executed again
    records = store.records(run.id)
    verify_records(records, key=KEY, require_sealed=True)
    interrupted = next(r for r in records if r.type == "station.interrupted")
    assert interrupted.data == {
        "station": "publish",
        "kind": "tool",
        "side_effect": "write",
        "attempt": 1,
    }
    assert records[-1].type == "run.ended" and records[-1].data["status"] == "failed"
    assert state.items() == [] and second.runs() == []


def test_a_run_between_stations_comes_back_stopped_until_a_manager_releases_it(
    site: Site,
) -> None:
    line = LineDef.from_yaml(TWO_TOOLS)
    calls: list[str] = []

    def handlers() -> dict[str, Any]:
        def a(ctx: StationContext) -> dict[str, Any]:
            calls.append("a")
            return {"value": 1}

        def b(ctx: StationContext) -> dict[str, Any]:
            calls.append("b")
            return {"written": ctx.inputs["a"]["value"]}

        return {"a": a, "b": b}

    class DiesBeforeB(MemoryRunStateStore):
        """The process dies right after `a` finished, before `b` is marked as executing."""

        def put(self, run_id: str, blob: str) -> None:
            if json.loads(blob)["state"]["executing"] == "b":
                raise Crash
            super().put(run_id, blob)

    state = DiesBeforeB()
    first, _, _ = site.engine(state)
    with pytest.raises(Crash):
        first.start(line, triggered_by=BOB, handlers=handlers())
    assert calls == ["a"]

    survivor = MemoryRunStateStore()
    for run_id, blob in state.items():
        survivor.put(run_id, blob)
    second, store, _ = site.engine(survivor)
    report = second.restore(lambda r: RunBinding(handlers=handlers(), llm=None))
    run = _only(second)
    assert report.restored == [run.id]
    assert _status(run) is RunStatus.STOPPED and run.andon is not None
    assert run.andon.reason == "restarted" and run.andon.automatic
    assert calls == ["a"]  # nothing ran at boot
    second.release_andon(run, BOB, "checked the workspace")
    assert _status(run) is RunStatus.COMPLETED and calls == ["a", "b"]
    verify_records(store.records(run.id), key=KEY, require_sealed=True)


# ------------------------------------------------------------------- tampered or stale state
def _tamper(state: Any, run_id: str, change: Callable[[dict[str, Any]], None]) -> None:
    ((rid, blob),) = state.items()
    assert rid == run_id
    outer = json.loads(blob)
    change(outer["state"])
    state.put(run_id, json.dumps(outer))


def _ended_reason(site: Site, world: World, run_id: str) -> str:
    engine, store, state = site.engine()
    report = engine.restore(world.rebind)
    assert report.restored == [] and state.items() == []
    records = store.records(run_id)
    verify_records(records, key=site.key, require_sealed=True)
    assert records[-1].type == "run.ended" and records[-1].data["status"] == "failed"
    return report.ended[run_id]


def test_an_edited_state_fails_its_integrity_check(site: Site, line: LineDef) -> None:
    world = World()
    first, _, state = site.engine()
    run = _start(first, line, world)

    def approve_quietly(doc: dict[str, Any]) -> None:
        doc["artifacts"][0]["status"] = "approved"
        doc["status"] = "running"
        doc["cursor"] = 2
        doc["pending_gate"] = None

    _tamper(state, run.id, approve_quietly)
    assert "integrity check" in _ended_reason(site, world, run.id)
    assert world.published == []  # the gate was not skipped


def test_a_rolled_back_state_is_refused(site: Site, line: LineDef) -> None:
    world = World()
    first, _, state = site.engine()
    run = _start(first, line, world)
    ((_, old_blob),) = state.items()  # at the first gate request
    gate = run.pending_gate
    assert gate is not None
    first.decide(run, gate.id, principal=ALICE, decision="reject", note="redo")
    state.put(run.id, old_blob)  # an old, correctly signed state
    assert "does not reflect" in _ended_reason(site, world, run.id)


def test_restore_is_refused_without_an_audit_key(tmp_path: Path, line: LineDef) -> None:
    """Architect's decision (2026-12-17): without a key nothing authenticates the saved state."""
    site = Site(tmp_path / "nokey.db", key=None)
    world = World()
    try:
        first, _, _ = site.engine()
        _start(first, line, world)
        second, _, state = site.engine()
        with pytest.raises(Exception, match="needs an audit key"):
            second.restore(world.rebind)
        assert len(state.items()) == 1  # nothing ended, nothing restored
    finally:
        for close in site.closers:
            close()


def _tamper_signed(state: Any, run_id: str, change: Callable[[dict[str, Any]], None]) -> None:
    """Change the document and sign it again with the right key (a bug, or someone holding
    the key): the cross-checks with the chain must still catch it."""
    ((_, blob),) = state.items()
    doc = json.loads(blob)["state"]
    change(doc)
    raw = json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    state.put(run_id, json.dumps({"mac": state_mac(KEY, raw), "state": doc}))


def test_a_signed_state_with_less_spend_than_the_chain_is_refused(
    site: Site, line: LineDef
) -> None:
    world = World()
    first, _, state = site.engine()
    run = _start(first, line, world)
    assert run.cost_usd > 0
    _tamper_signed(state, run.id, lambda doc: doc.update(cost_usd=0.0))
    assert "lower than what the audit chain recorded" in _ended_reason(site, world, run.id)


def test_a_signed_state_without_the_run_andon_is_refused(site: Site, line: LineDef) -> None:
    world = World()
    first, _, state = site.engine()
    run = _start(first, line, world)
    first.pull_andon(run, BOB, "stop it")
    _tamper_signed(state, run.id, lambda doc: doc.update(andon=None))
    assert "saved Andon" in _ended_reason(site, world, run.id)


def test_a_signed_state_with_another_budget_is_refused(site: Site, line: LineDef) -> None:
    world = World()
    first, _, state = site.engine()
    run = _start(first, line, world)
    _tamper_signed(state, run.id, lambda doc: doc.update(budget_usd=1000.0))
    assert "saved budget" in _ended_reason(site, world, run.id)


def test_a_deleted_control_chain_record_keeps_the_andon_pulled(site: Site, line: LineDef) -> None:
    import sqlite3

    world = World()
    first, _, _ = site.engine()
    _start(first, line, world)
    first.pull_global_andon(BOB, "incident")
    conn = sqlite3.connect(site.path)
    with conn:
        conn.execute("DELETE FROM engine_state WHERE name = ?", (CONTROL_CHAIN_KEY,))
    conn.close()
    second, _, _ = site.engine()
    assert second.restore(world.rebind).global_andon
    andon = second.global_andon
    assert andon is not None and andon.reason == "control_chain_unverifiable"
    assert _status(_only(second)) is RunStatus.STOPPED


def test_a_record_naming_an_older_control_chain_keeps_the_andon_pulled(
    site: Site, line: LineDef
) -> None:
    world = World()
    first, _, state = site.engine()
    first.pull_global_andon(BOB, "old")
    first.release_global_andon(BOB, "old done")
    old = first.control_chain_id
    assert old is not None
    second, _, _ = site.engine()
    second.restore(world.rebind)  # continues the same chain
    third_chain = MemoryRunStateStore()  # a later process with its own, newer chain
    third, _, _ = site.engine(third_chain)
    third.pull_global_andon(BOB, "current incident")
    assert third.control_chain_id != old
    # Someone points the record back at the older chain, where the Andon was released.
    state.set_value(CONTROL_CHAIN_KEY, old)
    fourth, _, _ = site.engine()
    fourth.restore(world.rebind)
    andon = fourth.global_andon
    assert andon is not None and andon.reason == "control_chain_unverifiable"


def test_a_mac_from_another_key_is_refused(site: Site, line: LineDef) -> None:
    world = World()
    first, _, state = site.engine()
    run = _start(first, line, world)
    ((_, blob),) = state.items()
    outer = json.loads(blob)
    raw = json.dumps(outer["state"], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    outer["mac"] = state_mac(b"x" * 32, raw.encode())
    state.put(run.id, json.dumps(outer))
    assert "integrity check" in _ended_reason(site, world, run.id)


def test_a_host_that_cannot_resume_the_line_ends_the_run(site: Site, line: LineDef) -> None:
    world = World()
    first, _, _ = site.engine()
    run = _start(first, line, world)
    engine, store, _ = site.engine()

    def refuse(restored: RestoredRun) -> RunBinding:
        raise LookupError("line not hosted any more")

    report = engine.restore(refuse)
    assert report.ended[run.id] == "the host cannot resume this run (LookupError)"
    verify_records(store.records(run.id), key=KEY, require_sealed=True)


def test_a_real_adapter_cannot_replace_a_simulated_model_at_restore(
    site: Site, line: LineDef
) -> None:
    world = World()
    first, _, _ = site.engine()
    run = _start(first, line, world)
    engine, _, _ = site.engine()

    class NotSimulated:
        provider = "somebody"

        def complete(self, *, system: str, prompt: str, station_id: str) -> Any:
            raise AssertionError("never called")

    report = engine.restore(lambda r: RunBinding(handlers=world.handlers(), llm=NotSimulated()))
    assert "ADR 0008" in report.ended[run.id]


def test_restore_needs_a_state_store_and_comes_first(site: Site, line: LineDef) -> None:
    world = World()
    with pytest.raises(Exception, match="no run-state store"):
        Engine({}).restore(world.rebind)
    engine, _, _ = site.engine()
    _start(engine, line, world)
    with pytest.raises(Exception, match="before starting"):
        engine.restore(world.rebind)


def test_without_a_state_store_nothing_is_saved_or_recorded(line: LineDef) -> None:
    world = World()
    engine = Engine({}, clock=SimClock())
    run = _start(engine, line, world)
    _approve(engine, run)
    types = [r.type for r in run.audit.records()]
    assert "run.restored" not in types and "station.interrupted" not in types


# ------------------------------------------------------------ format and schema versions
def test_a_document_of_the_previous_format_is_migrated_not_ended(
    site: Site, line: LineDef, monkeypatch: pytest.MonkeyPatch
) -> None:
    import magister.state as state_module

    world = World()
    first, _, _ = site.engine()
    run = _start(first, line, world)  # saved with the current format
    now = state_module.STATE_FORMAT

    def to_next(doc: dict[str, Any]) -> dict[str, Any]:
        return {**doc, "format": now + 1}

    monkeypatch.setattr(state_module, "STATE_FORMAT", now + 1)  # the next release
    monkeypatch.setattr(state_module, "STATE_MIGRATIONS", {now: to_next})
    second, store, state = site.engine()
    assert second.restore(world.rebind).restored == [run.id]
    ((_, blob),) = state.items()
    assert json.loads(blob)["state"]["format"] == now + 1  # saved again in the current format
    assert _approve(second, _only(second)).status is RunStatus.COMPLETED
    verify_records(store.records(run.id), key=KEY, require_sealed=True)


def test_a_document_written_by_the_previous_release_format_1_is_restored(
    site: Site, line: LineDef
) -> None:
    """ADR 0016, question 12: format 2 adds `parallel` and `station_bounds`; a format-1
    document (as the release before it wrote it, without them, nor ADR 0027's format-3 fields)
    is migrated and restored."""
    import magister.state as state_module
    from magister.audit import canonical_json
    from magister.state import state_mac

    world = World()
    first, _, state = site.engine()
    run = _start(first, line, world)
    ((rid, blob),) = state.items()
    outer = json.loads(blob)
    doc = outer["state"]
    assert doc["format"] == state_module.STATE_FORMAT
    assert doc["parallel"] is None and doc["station_bounds"] is None
    later = ("parallel", "station_bounds", "orchestrations", "evaluations")
    old = {k: v for k, v in doc.items() if k not in later}
    old["pending_gate"] = {
        k: v
        for k, v in doc["pending_gate"].items()
        if k not in ("evaluation", "evaluation_sha256", "closure", "writes")
    }
    old["format"] = 1
    state.put(rid, json.dumps({"mac": state_mac(KEY, canonical_json(old)), "state": old}))
    second, store, state2 = site.engine()
    assert second.restore(world.rebind).restored == [run.id]
    ((_, again),) = state2.items()
    assert json.loads(again)["state"]["format"] == state_module.STATE_FORMAT
    assert _approve(second, _only(second)).status is RunStatus.COMPLETED
    verify_records(store.records(run.id), key=KEY, require_sealed=True)


def test_a_document_written_by_the_previous_release_format_2_is_restored(
    site: Site, line: LineDef
) -> None:
    """ADR 0025, section 6: format 3 adds `orchestrations`; a format-2 document (as the release
    before it wrote it, nor ADR 0027's format-4 fields) is migrated and restored."""
    from magister.audit import canonical_json
    from magister.state import state_mac

    world = World()
    first, _, state = site.engine()
    run = _start(first, line, world)
    ((rid, blob),) = state.items()
    doc = json.loads(blob)["state"]
    old = {k: v for k, v in doc.items() if k not in ("orchestrations", "evaluations")}
    old["format"] = 2
    assert old["pending_gate"] is not None  # a format-2 gate request had no closure
    old["pending_gate"] = {
        k: v
        for k, v in old["pending_gate"].items()
        if k not in ("evaluation", "evaluation_sha256", "closure", "writes")
    }
    state.put(rid, json.dumps({"mac": state_mac(KEY, canonical_json(old)), "state": old}))
    second, store, state2 = site.engine()
    assert second.restore(world.rebind).restored == [run.id]
    ((_, again),) = state2.items()
    assert json.loads(again)["state"]["format"] == STATE_FORMAT_NOW
    assert _approve(second, _only(second)).status is RunStatus.COMPLETED
    verify_records(store.records(run.id), key=KEY, require_sealed=True)


def test_a_document_written_by_format_3_is_restored(site: Site, line: LineDef) -> None:
    """ADR 0027: format 4 adds `evaluations` and a pending gate's `evaluation` and
    `evaluation_sha256`; a format-3 document (written before them) is migrated and restored."""
    from magister.audit import canonical_json
    from magister.state import state_mac

    world = World()
    first, _, state = site.engine()
    run = _start(first, line, world)
    ((rid, blob),) = state.items()
    doc = json.loads(blob)["state"]
    assert doc["format"] == STATE_FORMAT_NOW and doc["evaluations"] == {}
    assert (
        doc["pending_gate"]["evaluation"] == [] and doc["pending_gate"]["evaluation_sha256"] == {}
    )
    old = {k: v for k, v in doc.items() if k != "evaluations"}
    old["pending_gate"] = {
        k: v for k, v in doc["pending_gate"].items() if k not in ("evaluation", "evaluation_sha256")
    }
    old["format"] = 3
    state.put(rid, json.dumps({"mac": state_mac(KEY, canonical_json(old)), "state": old}))
    second, store, state2 = site.engine()
    assert second.restore(world.rebind).restored == [run.id]
    ((_, again),) = state2.items()
    assert json.loads(again)["state"]["format"] == STATE_FORMAT_NOW
    assert _approve(second, _only(second)).status is RunStatus.COMPLETED
    verify_records(store.records(run.id), key=KEY, require_sealed=True)


def test_a_format_without_a_migration_or_newer_is_refused(
    site: Site, line: LineDef, monkeypatch: pytest.MonkeyPatch
) -> None:
    import magister.state as state_module

    world = World()
    first, _, _ = site.engine()
    run = _start(first, line, world)
    now = state_module.STATE_FORMAT
    monkeypatch.setattr(state_module, "STATE_FORMAT", now + 1)
    monkeypatch.setattr(state_module, "STATE_MIGRATIONS", {})
    assert "no migration" in _ended_reason(site, world, run.id)

    second, _, _ = site.engine()
    run2 = _start(second, line, world)  # saved with format now + 1
    monkeypatch.setattr(state_module, "STATE_FORMAT", now)  # an older Magister reads it
    assert "newer than this Magister" in _ended_reason(site, world, run2.id)


def test_the_state_tables_carry_a_schema_version(tmp_path: Path) -> None:
    import sqlite3

    from magister.state import SCHEMA_VERSION, StateSchemaError

    path = tmp_path / "s.db"
    store = SqliteRunStateStore(path)
    assert store.schema_version() == SCHEMA_VERSION
    store.close()
    SqliteRunStateStore(path).close()  # reopening keeps it
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("UPDATE run_state_schema SET version = ?", (SCHEMA_VERSION + 1,))
    conn.close()
    with pytest.raises(StateSchemaError, match="upgrade Magister"):
        SqliteRunStateStore(path)
