"""Parallel stations inside one run (ADR 0016).

Covers the load-time rules, the deterministic rehearsal chain, real concurrency, the budget
race, the Andon during a step, a failing branch, and restarts in the middle of a step. A
"restart" is a new Engine on the same SQLite file, as in tests/test_run_state.py; a crash
inside a branch is a BaseException raised by its handler.
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from magister import (
    Decision,
    Engine,
    LineDef,
    LineDefinitionError,
    SimClock,
    SimulatedLLM,
    SqliteAuditStore,
    StationContext,
    UnboundedSpendError,
    parallel_safe,
    verify_records,
)
from magister.budget import runs_per_station
from magister.engine import Run, RunBinding, RunStatus
from magister.llm import LLMResponse
from magister.state import MemoryRunStateStore, SqliteRunStateStore

from .conftest import ALICE, BOB

KEY = b"p" * 32  # test key, obviously fake

PAR_LINE = """
name: par
version: 1
budget_usd: 1.0
stations:
  - {id: intake, kind: tool, handler: intake, side_effect: read}
  - {id: a, kind: agent, handler: review, inputs: [intake], parallel: reviews}
  - {id: b, kind: agent, handler: review, inputs: [intake], parallel: reviews}
  - {id: c, kind: agent, handler: review, inputs: [intake], parallel: reviews}
  - {id: gate, kind: gate, reviews: [a, b, c], on_reject: a, max_retries: 1}
  - {id: report, kind: tool, handler: report, inputs: [a, b, c], side_effect: write}
"""

SCRIPT = {
    "a": ["a-1", "a-1 fixed", "a-2", "a-2 fixed"],
    "b": ["b-1", "b-1 fixed", "b-2", "b-2 fixed"],
    "c": ["c-1", "c-1 fixed", "c-2", "c-2 fixed"],
}


def intake(ctx: StationContext) -> dict[str, Any]:
    return {"dossier": {"pages": 3, "topic": ctx.initial.get("topic", "x")}}


@parallel_safe
def review(ctx: StationContext) -> dict[str, Any]:
    first = ctx.llm.complete(system="You review.", prompt=f"{ctx.station.id} {ctx.inputs}")
    second = ctx.llm.complete(system="Fix JSON.", prompt=first.text, purpose="json_repair")
    return {"review": {"text": second.text, "feedback": ctx.feedback}}


def report(ctx: StationContext) -> dict[str, Any]:
    return {"report": sorted(v["review"]["text"] for k, v in ctx.inputs.items())}


HANDLERS: dict[str, Any] = {"intake": intake, "review": review, "report": report}


def par_line(text: str = PAR_LINE) -> LineDef:
    return LineDef.from_yaml(text)


def bounds(per_call: float, calls: int = 2, members: str = "abc") -> dict[str, dict[str, Any]]:
    """The per-station worst-case table a host passes for a real model (question 9)."""
    return {s: {"per_call_usd": per_call, "calls": calls} for s in members}


def sim_engine(**extra: Any) -> Engine:
    return Engine(dict(HANDLERS), clock=SimClock(), simulated=True, **extra)


def status(run: Run) -> RunStatus:
    return run.status  # read through a call, so mypy does not narrow between actions


def types(run: Run) -> list[str]:
    return [r.type for r in run.audit.records()]


def approve(engine: Engine, run: Run) -> Run:
    gate = run.pending_gate
    assert gate is not None
    return engine.decide(
        run, gate.id, principal=ALICE, decision=Decision.APPROVE, seen_sha256=gate.content_sha256
    )


# ------------------------------------------------------------------------- load-time rules
def _line(stations: str, **top: Any) -> LineDef:
    head = "".join(f"{k}: {v}\n" for k, v in top.items())
    return LineDef.from_yaml(f"name: t\nversion: 1\n{head}stations:\n{stations}")


INTAKE = "  - {id: intake, kind: tool, handler: h, side_effect: read}\n"


@pytest.mark.parametrize(
    ("stations", "message"),
    [
        (
            INTAKE + "  - {id: a, kind: agent, handler: h, inputs: [intake], parallel: g}\n",
            "at least two",
        ),
        (
            INTAKE
            + "  - {id: a, kind: agent, handler: h, parallel: g}\n"
            + "  - {id: x, kind: tool, handler: h, side_effect: read}\n"
            + "  - {id: b, kind: agent, handler: h, parallel: g}\n",
            "not contiguous",
        ),
        (
            INTAKE
            + "  - {id: a, kind: agent, handler: h, parallel: g}\n"
            + "  - {id: b, kind: agent, handler: h, inputs: [a], parallel: g}\n",
            "cannot read each other",
        ),
        (
            INTAKE
            + "  - {id: a, kind: agent, handler: h, parallel: g}\n"
            + "  - {id: w, kind: tool, handler: h, side_effect: write, parallel: g}\n",
            "only stations with side_effect read",
        ),
        (
            INTAKE
            + "  - {id: a, kind: agent, handler: h, parallel: g}\n"
            + "  - {id: e, kind: tool, handler: h, side_effect: external, parallel: g}\n",
            "only stations with side_effect read",
        ),
        (
            INTAKE
            + "  - {id: a, kind: agent, handler: h, parallel: g}\n"
            + "  - {id: gt, kind: gate, reviews: [intake], parallel: g}\n",
            "cannot be in a parallel group",
        ),
        (
            INTAKE
            + "  - {id: a, kind: agent, handler: h, parallel: g}\n"
            + "  - {id: b, kind: agent, handler: h, parallel: g}\n"
            + "  - {id: gt, kind: gate, reviews: [a, b], on_reject: b}\n",
            "send them to its first member 'a'",
        ),
    ],
)
def test_a_group_that_breaks_a_rule_is_refused(stations: str, message: str) -> None:
    with pytest.raises(LineDefinitionError, match=message):
        _line(stations)


def test_a_bad_group_name_is_refused() -> None:
    with pytest.raises(LineDefinitionError):
        _line(
            INTAKE
            + "  - {id: a, kind: agent, handler: h, parallel: Bad-Name}\n"
            + "  - {id: b, kind: agent, handler: h, parallel: Bad-Name}\n"
        )


def test_a_line_without_groups_keeps_its_fingerprint_and_a_group_changes_it() -> None:
    plain = par_line(PAR_LINE.replace(", parallel: reviews", ""))
    data = plain.model_dump(mode="json")
    for st in data["stations"]:
        for key in ("model", "max_tokens", "parallel", "orchestrates", "evaluate", "prompt"):
            st.pop(key)
        st.pop("save")
    data.pop("model"), data.pop("max_tokens"), data.pop("max_parallel"), data.pop("run_inputs")
    from magister.audit import sha256_hex

    assert plain.fingerprint() == sha256_hex(data)  # the bytes of a line written before 0016
    assert par_line().fingerprint() != plain.fingerprint()
    assert par_line().parallel_groups() == [("reviews", 1, 3)]
    assert par_line().parallel_group(2) == ("reviews", 1, 3)
    assert par_line().parallel_group(0) is None


# ------------------------------------------------- ancestor and fan-out checks (ADR 0005, S6)
def test_an_unreviewed_branch_cannot_reach_a_write_tool_after_the_join() -> None:
    """S6: a sibling reviewed by a gate does not vouch for an unreviewed branch."""
    with pytest.raises(LineDefinitionError, match="depends on AI output of 'b'"):
        _line(
            INTAKE
            + "  - {id: a, kind: agent, handler: h, inputs: [intake], parallel: g}\n"
            + "  - {id: b, kind: agent, handler: h, inputs: [intake], parallel: g}\n"
            + "  - {id: gt, kind: gate, reviews: [a], on_reject: a}\n"
            + "  - {id: w, kind: tool, handler: h, inputs: [a, b], side_effect: write}\n"
        )


def test_an_unreviewed_branch_cannot_reach_a_write_tool_through_a_read_tool() -> None:
    with pytest.raises(LineDefinitionError, match="depends on AI output of 'b'"):
        _line(
            INTAKE
            + "  - {id: a, kind: agent, handler: h, inputs: [intake], parallel: g}\n"
            + "  - {id: b, kind: agent, handler: h, inputs: [intake], parallel: g}\n"
            + "  - {id: gt, kind: gate, reviews: [a], on_reject: a}\n"
            + "  - {id: merge, kind: tool, handler: h, inputs: [a, b], side_effect: read}\n"
            + "  - {id: w, kind: tool, handler: h, inputs: [merge], side_effect: external}\n"
        )


def test_a_write_tool_in_a_group_cannot_act_on_a_sibling_or_upstream_ai_output() -> None:
    with pytest.raises(LineDefinitionError):
        _line(
            "  - {id: a, kind: agent, handler: h}\n"
            + "  - {id: t, kind: tool, handler: h, inputs: [a], side_effect: write, parallel: g}\n"
            + "  - {id: u, kind: tool, handler: h, side_effect: read, parallel: g}\n"
        )


def test_a_member_cannot_read_a_proposed_output_of_an_earlier_unapproved_station() -> None:
    with pytest.raises(LineDefinitionError, match="before gate"):
        _line(
            "  - {id: draft, kind: agent, handler: h}\n"
            + "  - {id: a, kind: agent, handler: h, inputs: [draft], parallel: g}\n"
            + "  - {id: b, kind: agent, handler: h, parallel: g}\n"
            + "  - {id: gt, kind: gate, reviews: [draft, a, b], on_reject: draft}\n"
        )


def test_every_branch_reviewed_lets_the_fan_in_write() -> None:
    line = _line(
        INTAKE
        + "  - {id: a, kind: agent, handler: h, inputs: [intake], parallel: g}\n"
        + "  - {id: b, kind: agent, handler: h, inputs: [intake], parallel: g}\n"
        + "  - {id: gt, kind: gate, reviews: [a, b], on_reject: a}\n"
        + "  - {id: w, kind: tool, handler: h, inputs: [a, b], side_effect: write}\n"
    )
    assert line.parallel_groups() == [("g", 1, 2)]


# -------------------------------------------------------------- a rehearsal (simulated model)
def _rehearsal() -> tuple[Engine, Run]:
    engine = sim_engine()
    run = engine.start(
        par_line(),
        triggered_by=BOB,
        initial={"topic": "vendor"},
        llm=SimulatedLLM(SCRIPT),
        run_id="run-par-golden",
    )
    return engine, run


def test_a_rehearsal_interleaves_the_branches_in_a_fixed_order() -> None:
    engine, run = _rehearsal()
    assert status(run) is RunStatus.AWAITING_GATE
    shown = [
        (r.type, r.data.get("station", r.data.get("group", r.data.get("gate"))))
        for r in run.audit.records()
        if r.type not in ("artifact.proposed", "artifact.released")
    ]
    assert shown == [
        ("run.started", None),
        ("station.started", "intake"),
        ("station.finished", "intake"),
        ("parallel.started", "reviews"),
        ("station.started", "a"),
        ("station.started", "b"),
        ("station.started", "c"),
        ("llm.call", "a"),
        ("llm.call", "b"),
        ("llm.call", "c"),
        ("llm.call", "a"),
        ("llm.call", "b"),
        ("llm.call", "c"),
        ("station.finished", "a"),
        ("station.finished", "b"),
        ("station.finished", "c"),
        ("parallel.joined", "reviews"),
        ("gate.requested", "gate"),
    ]
    started = next(r for r in run.audit.records() if r.type == "parallel.started")
    assert started.data == {"group": "reviews", "stations": ["a", "b", "c"], "max_parallel": 3}
    joined = next(r for r in run.audit.records() if r.type == "parallel.joined")
    assert joined.data == {
        "group": "reviews",
        "outcome": "completed",
        "finished": ["a", "b", "c"],
        "cancelled": [],
        "not_started": [],
    }
    for r in run.audit.records():
        if r.type in ("station.started", "station.finished") and r.data["station"] in "abc":
            assert r.data["parallel"] == "reviews"
        if r.type in ("station.started", "station.finished") and r.data["station"] == "intake":
            assert "parallel" not in r.data
    approve(engine, run)
    assert status(run) is RunStatus.COMPLETED
    report_artifact = run.artifacts.current("report")[0]
    assert report_artifact.payload == ["a-1 fixed", "b-1 fixed", "c-1 fixed"]
    verify_records(run.audit.records(), require_sealed=True)


# The rehearsal's chain (27 records), pinned: the deterministic turns of ADR 0016, section 5.
GOLDEN_PARALLEL = (27, "f7858fedff5166e4acd5bde60ccd817e30fe412ae3fb435d987bdb965b9d0fa4")


def test_a_rehearsal_chain_is_reproducible() -> None:
    heads = set()
    for _ in range(3):
        engine, run = _rehearsal()
        approve(engine, run)
        heads.add((run.audit.length, run.audit.head))
    assert heads == {GOLDEN_PARALLEL}


def test_a_narrow_step_still_runs_every_member_in_order() -> None:
    engine = sim_engine(max_parallel=2)
    run = engine.start(par_line(), triggered_by=BOB, llm=SimulatedLLM(SCRIPT))
    started = next(r for r in run.audit.records() if r.type == "parallel.started")
    assert started.data["max_parallel"] == 2
    order = [r.data["station"] for r in run.audit.records() if r.type == "station.started"]
    assert order == ["intake", "a", "b", "c"]
    assert status(run) is RunStatus.AWAITING_GATE


def test_a_rejection_at_the_gate_runs_the_whole_group_again_with_the_note() -> None:
    engine, run = _rehearsal()
    gate = run.pending_gate
    assert gate is not None
    engine.decide(run, gate.id, principal=ALICE, decision=Decision.REJECT, note="cite pages")
    assert status(run) is RunStatus.AWAITING_GATE
    attempts = [
        (r.data["station"], r.data["attempt"])
        for r in run.audit.records()
        if r.type == "station.started"
    ]
    assert attempts[-3:] == [("a", 2), ("b", 2), ("c", 2)]
    a2 = run.artifacts.current("a")[0].payload
    assert a2 == {"text": "a-2 fixed", "feedback": ["cite pages"]}
    # every member whose artifact the gate reviewed gets the note (question 10)
    assert run.artifacts.current("b")[0].payload["feedback"] == ["cite pages"]
    assert [r.type for r in run.audit.records()].count("parallel.started") == 2


def test_branches_get_their_own_copy_of_their_inputs() -> None:
    @parallel_safe
    def mutating(ctx: StationContext) -> dict[str, Any]:
        ctx.inputs["intake"]["dossier"]["pages"] = 99  # must not reach a sibling
        ctx.initial["topic"] = "changed"
        return review(ctx)

    seen: list[Any] = []

    @parallel_safe
    def reading(ctx: StationContext) -> dict[str, Any]:
        seen.append((ctx.inputs["intake"]["dossier"]["pages"], ctx.initial["topic"]))
        return review(ctx)

    engine = sim_engine()
    handlers = dict(HANDLERS, mutating=mutating, reading=reading)
    text = PAR_LINE.replace(
        "{id: a, kind: agent, handler: review", "{id: a, kind: agent, handler: mutating"
    )
    text = text.replace(
        "{id: b, kind: agent, handler: review", "{id: b, kind: agent, handler: reading"
    )
    run = engine.start(
        par_line(text), triggered_by=BOB, initial={"topic": "t"}, handlers=handlers,
        llm=SimulatedLLM(SCRIPT),
    )  # fmt: skip
    assert status(run) is RunStatus.AWAITING_GATE
    assert seen == [(3, "t")]


# ---------------------------------------------------------------- real concurrency (threads)
class SlowAdapter:
    """A BudgetAware fake: each call waits until `together` calls are in flight at once."""

    provider = "fake"

    def __init__(
        self,
        *,
        cost: float = 0.01,
        worst: float = 0.02,
        admission_worst: float | None = None,
        together: int = 3,
        hold: threading.Event | None = None,
    ) -> None:
        self.cost = cost
        self.worst = worst
        self.admission_worst = worst if admission_worst is None else admission_worst
        self.barrier = threading.Barrier(together) if together > 1 else None
        self.hold = hold
        self.lock = threading.Lock()
        self.in_flight = 0
        self.peak = 0
        self.calls = 0

    def estimate_max_cost_usd(self, *, system: str, prompt: str) -> float:
        return self.admission_worst if system == "" else self.worst

    def remaining_budget_usd(self) -> float | None:
        return None

    def complete_bounded(
        self, *, system: str, prompt: str, station_id: str, max_cost_usd: float | None
    ) -> LLMResponse:
        with self.lock:
            self.in_flight += 1
            self.calls += 1
            self.peak = max(self.peak, self.in_flight)
        try:
            if self.barrier is not None:
                with contextlib.suppress(threading.BrokenBarrierError):
                    self.barrier.wait(timeout=5)
            if self.hold is not None:
                self.hold.wait(timeout=5)
            return LLMResponse(
                text=f"{station_id} ok",
                provider=self.provider,
                model="fake-1",
                model_version="fake-1-2026",
                tokens_in=10,
                tokens_out=5,
                cost_usd=self.cost,
                latency_ms=1,
            )
        finally:
            with self.lock:
                self.in_flight -= 1

    def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse:
        return self.complete_bounded(
            system=system, prompt=prompt, station_id=station_id, max_cost_usd=None
        )


def test_live_branches_really_run_at_the_same_time() -> None:
    adapter = SlowAdapter(together=3)
    engine = Engine(dict(HANDLERS))
    run = engine.start(par_line(), triggered_by=BOB, llm=adapter, station_bounds=bounds(0.02))
    assert status(run) is RunStatus.AWAITING_GATE
    assert adapter.peak == 3  # three calls of one run were in flight at once
    first = run.audit.records()[0]
    assert first.data["station_bounds"] == bounds(0.02)  # recorded for a line with a group
    started = next(r for r in run.audit.records() if r.type == "parallel.started")
    assert started.data["shares_usd"] == {"a": 0.04, "b": 0.04, "c": 0.04}
    assert run.cost_usd == pytest.approx(6 * 0.01)
    assert run.reserved_usd == 0  # every share went back at the join
    verify_records(run.audit.records())
    for sid in "abc":  # each branch's records keep their order
        mine = [
            r.type
            for r in run.audit.records()
            if r.data.get("station") == sid and r.type != "artifact.proposed"
        ]
        assert mine == ["station.started", "llm.call", "llm.call", "station.finished"]


def test_a_live_run_of_a_line_with_a_group_needs_the_table() -> None:
    engine = Engine(dict(HANDLERS))
    with pytest.raises(UnboundedSpendError, match="station_bounds"):
        engine.start(par_line(), triggered_by=BOB, llm=SlowAdapter(together=1))
    with pytest.raises(UnboundedSpendError, match="missing for: c"):
        engine.start(
            par_line(), triggered_by=BOB, llm=SlowAdapter(together=1),
            station_bounds=bounds(0.02, members="ab"),
        )  # fmt: skip
    with pytest.raises(ValueError, match="not an AI station"):
        engine.start(
            par_line(), triggered_by=BOB, llm=SlowAdapter(together=1),
            station_bounds={**bounds(0.02), "intake": {"per_call_usd": 0.1, "calls": 1}},
        )  # fmt: skip
    assert engine.runs() == []  # refused before any record


def test_the_step_does_not_start_when_its_shares_do_not_fit() -> None:
    adapter = SlowAdapter(together=1, worst=0.2)
    engine = Engine(dict(HANDLERS))
    # 3 members x 2 calls x 0.2 = 1.2 > the line's 1.0: all or nothing, nothing starts
    run = engine.start(par_line(), triggered_by=BOB, llm=adapter, station_bounds=bounds(0.2))
    assert status(run) is RunStatus.STOPPED and adapter.calls == 0
    pulled = next(r for r in run.audit.records() if r.type == "andon.pulled")
    assert pulled.data["reason"] == "budget_exceeded"
    assert pulled.data["step_max_usd"] == pytest.approx(1.2)
    assert "parallel.started" not in types(run) and run.reserved_usd == 0
    engine.release_andon(run, BOB, "more budget", extra_budget_usd=1.0)
    assert status(run) is RunStatus.AWAITING_GATE and adapter.calls == 6


class RecordingAdapter(SlowAdapter):
    """Also records the `max_cost_usd` each call was given."""

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self.limits: list[float | None] = []

    def complete_bounded(
        self, *, system: str, prompt: str, station_id: str, max_cost_usd: float | None
    ) -> LLMResponse:
        with self.lock:
            self.limits.append(max_cost_usd)
        return super().complete_bounded(
            system=system, prompt=prompt, station_id=station_id, max_cost_usd=max_cost_usd
        )


def test_each_call_is_checked_against_its_own_member_share_only() -> None:
    """Shares of 0.10 (one call each) in a run of 1.0: each branch's first call fits its
    share and is told so (`max_cost_usd`); each second call does not, whatever the others do,
    and the three refusals give one Andon record."""
    adapter = RecordingAdapter(together=3, worst=0.10, cost=0.10)
    engine = Engine(dict(HANDLERS))
    run = engine.start(
        par_line(), triggered_by=BOB, llm=adapter, station_bounds=bounds(0.10, calls=1)
    )
    records = run.audit.records()
    pulls = [r for r in records if r.type == "andon.pulled"]
    assert len(pulls) == 1  # one automatic Andon, not one per branch
    assert pulls[0].data["reason"] == "budget_exceeded"
    assert pulls[0].data["share_left_usd"] == 0
    assert adapter.calls == 3 and adapter.limits == [pytest.approx(0.10)] * 3
    assert run.cost_usd == pytest.approx(0.30) and run.reserved_usd == 0
    assert status(run) is RunStatus.STOPPED
    joined = next(r for r in records if r.type == "parallel.joined")
    assert joined.data["outcome"] == "stopped"
    verify_records(records)


def test_a_call_dearer_than_its_estimate_uses_up_the_share_and_the_next_is_refused() -> None:
    adapter = SlowAdapter(together=1, worst=0.10, cost=0.25)  # the provider overran
    engine = Engine(dict(HANDLERS), max_parallel=1)
    run = engine.start(par_line(), triggered_by=BOB, llm=adapter, station_bounds=bounds(0.10))
    assert status(run) is RunStatus.STOPPED
    assert adapter.calls == 1  # the share (0.20) went negative: no second call
    pulled = next(r for r in run.audit.records() if r.type == "andon.pulled")
    assert pulled.data["share_left_usd"] == pytest.approx(-0.05)
    assert run.reserved_usd == 0


def test_sequential_calls_are_still_bounded_by_what_is_left() -> None:
    adapter = SlowAdapter(together=1)
    engine = Engine(dict(HANDLERS))
    line = par_line(PAR_LINE.replace(", parallel: reviews", ""))
    run = engine.start(line, triggered_by=BOB, llm=adapter)
    assert status(run) is RunStatus.AWAITING_GATE
    assert "parallel.started" not in types(run) and run.reserved_usd == 0
    assert "station_bounds" not in run.audit.records()[0].data


def test_a_member_handler_must_be_registered_parallel_safe() -> None:
    def plain(ctx: StationContext) -> dict[str, Any]:
        return review(ctx)

    engine = sim_engine()
    text = PAR_LINE.replace(
        "{id: b, kind: agent, handler: review", "{id: b, kind: agent, handler: plain"
    )
    with pytest.raises(LineDefinitionError, match=r"parallel-safe.*plain"):
        engine.start(
            par_line(text), triggered_by=BOB, handlers=dict(HANDLERS, plain=plain),
            llm=SimulatedLLM(SCRIPT),
        )  # fmt: skip
    assert engine.runs() == []


def test_the_line_sets_its_own_max_parallel_outside_the_fingerprint_when_unset() -> None:
    narrow = par_line(PAR_LINE.replace("budget_usd: 1.0", "budget_usd: 1.0\nmax_parallel: 2"))
    assert narrow.fingerprint() != par_line().fingerprint()
    assert "max_parallel" not in par_line().model_dump(exclude_none=True)
    engine = sim_engine()  # the engine would allow 4
    run = engine.start(narrow, triggered_by=BOB, llm=SimulatedLLM(SCRIPT))
    started = next(r for r in run.audit.records() if r.type == "parallel.started")
    assert started.data["max_parallel"] == 2
    assert status(run) is RunStatus.AWAITING_GATE


def test_the_worst_case_counts_every_member_of_a_group_a_gate_sends_back_to() -> None:
    assert runs_per_station(par_line()) == {"a": 2, "b": 2, "c": 2}  # rule 5, review N1


def test_a_branch_that_keeps_the_turn_too_long_fails_the_step() -> None:
    @parallel_safe
    def slow(ctx: StationContext) -> dict[str, Any]:
        time.sleep(1.0)  # holds the turn: no checkpoint
        return review(ctx)

    engine = sim_engine(turn_timeout_s=0.2)
    text = PAR_LINE.replace(
        "{id: a, kind: agent, handler: review", "{id: a, kind: agent, handler: slow"
    )
    run = engine.start(
        par_line(text), triggered_by=BOB, handlers=dict(HANDLERS, slow=slow),
        llm=SimulatedLLM(SCRIPT),
    )  # fmt: skip
    assert status(run) is RunStatus.FAILED
    failed = [r for r in run.audit.records() if r.type == "station.failed"]
    assert failed and "for its turn" in failed[0].data["error"]


def test_a_manual_pull_on_a_pulled_run_is_recorded_and_keeps_the_first_reason() -> None:
    engine = sim_engine()
    run = engine.start(par_line(), triggered_by=BOB, llm=SimulatedLLM(SCRIPT))
    engine.pull_andon(run, BOB, "first")
    engine.pull_andon(run, BOB, "second")
    pulls = [r for r in run.audit.records() if r.type == "andon.pulled"]
    assert [p.data["reason"] for p in pulls] == ["first", "second"]
    assert run.andon is not None and run.andon.reason == "first"


# ---------------------------------------------------------------------- the Andon in a step
def test_an_andon_during_the_step_stops_every_branch_and_reruns_only_the_unfinished() -> None:
    engine = sim_engine()
    pulled = threading.Event()

    @parallel_safe
    def quick(ctx: StationContext) -> dict[str, Any]:  # a tool member: no model call
        return {"review": {"text": "a by code", "feedback": []}}

    @parallel_safe
    def puller(ctx: StationContext) -> dict[str, Any]:
        out = review(ctx)
        if not pulled.is_set():
            pulled.set()
            engine.pull_andon(engine.runs()[0], BOB, "looks wrong")  # from the Control Room
        return out

    text = PAR_LINE.replace(
        "{id: a, kind: agent, handler: review",
        "{id: a, kind: tool, side_effect: read, handler: quick",
    ).replace("{id: b, kind: agent, handler: review", "{id: b, kind: agent, handler: puller")
    handlers = dict(HANDLERS, quick=quick, puller=puller)
    run = engine.start(
        par_line(text), triggered_by=BOB, handlers=handlers, llm=SimulatedLLM(SCRIPT)
    )
    assert status(run) is RunStatus.STOPPED
    records = run.audit.records()
    cancelled = {
        r.data["station"]: r.data["reason"] for r in records if r.type == "station.cancelled"
    }
    assert cancelled == {"b": "andon", "c": "andon"}
    joined = next(r for r in records if r.type == "parallel.joined")
    assert joined.data == {
        "group": "reviews",
        "outcome": "stopped",
        "finished": ["a"],
        "cancelled": ["b", "c"],
        "not_started": [],
    }
    assert records[-1].type == "run.halted"
    assert run.artifacts.current("b") == []  # a stopped branch commits nothing
    assert run.parallel is not None and run.parallel.finished == ["a"]

    engine.release_andon(run, BOB, "checked")
    assert status(run) is RunStatus.AWAITING_GATE
    again = [r for r in run.audit.records() if r.type == "parallel.started"][-1]
    assert again.data["stations"] == ["b", "c"]
    assert again.data["already_finished"] == ["a"]
    attempts = {
        (r.data["station"], r.data["attempt"])
        for r in run.audit.records()
        if r.type == "station.started"
    }
    assert ("a", 2) not in attempts and ("b", 2) in attempts and ("c", 2) in attempts
    approve(engine, run)
    assert status(run) is RunStatus.COMPLETED
    verify_records(run.audit.records(), require_sealed=True)


def test_a_global_andon_also_stops_the_branches() -> None:
    engine = sim_engine()

    pulled = threading.Event()

    @parallel_safe
    def puller(ctx: StationContext) -> dict[str, Any]:
        if not pulled.is_set():
            pulled.set()
            engine.pull_global_andon(BOB, "stop everything")
        return review(ctx)

    text = PAR_LINE.replace(
        "{id: c, kind: agent, handler: review", "{id: c, kind: agent, handler: puller"
    )
    run = engine.start(
        par_line(text), triggered_by=BOB, handlers=dict(HANDLERS, puller=puller),
        llm=SimulatedLLM(SCRIPT),
    )  # fmt: skip
    assert status(run) is RunStatus.STOPPED
    assert run.artifacts.current("a") == [] and run.artifacts.current("c") == []
    engine.release_global_andon(BOB, "go on")
    assert status(run) is RunStatus.AWAITING_GATE


# ------------------------------------------------------------------- a branch fails (fail fast)
def test_a_failing_branch_cancels_its_siblings_and_fails_the_run() -> None:
    @parallel_safe
    def broken(ctx: StationContext) -> dict[str, Any]:
        ctx.llm.complete(system="You review.", prompt="b")
        raise ValueError("the dossier has no page 7")

    engine = sim_engine()
    text = PAR_LINE.replace(
        "{id: b, kind: agent, handler: review", "{id: b, kind: agent, handler: broken"
    )
    run = engine.start(
        par_line(text), triggered_by=BOB, handlers=dict(HANDLERS, broken=broken),
        llm=SimulatedLLM(SCRIPT),
    )  # fmt: skip
    assert status(run) is RunStatus.FAILED
    assert run.end_reason == "station 'b' failed"
    records = run.audit.records()
    failed = next(r for r in records if r.type == "station.failed")
    assert failed.data["station"] == "b" and failed.data["parallel"] == "reviews"
    cancelled = {
        r.data["station"]: r.data["reason"] for r in records if r.type == "station.cancelled"
    }
    assert cancelled == {"a": "sibling_failed:b", "c": "sibling_failed:b"}
    joined = next(r for r in records if r.type == "parallel.joined")
    assert joined.data["outcome"] == "failed" and joined.data["failed"] == "b"
    assert records[-1].type == "run.ended"
    assert all(run.artifacts.current(s) == [] for s in "abc")
    verify_records(records, require_sealed=True)


def test_a_failing_live_branch_stops_the_others_at_their_next_check() -> None:
    adapter = SlowAdapter(together=1)
    engine = Engine(dict(HANDLERS))
    calls: list[str] = []
    together = threading.Barrier(3)

    @parallel_safe
    def broken(ctx: StationContext) -> dict[str, Any]:
        together.wait(timeout=5)
        raise RuntimeError("boom")

    @parallel_safe
    def careful(ctx: StationContext) -> dict[str, Any]:
        together.wait(timeout=5)
        time.sleep(0.3)  # the failure lands while this branch works
        calls.append("before")
        out = review(ctx)
        calls.append("after")
        return out

    text = PAR_LINE.replace(
        "{id: a, kind: agent, handler: review", "{id: a, kind: agent, handler: broken"
    )
    text = text.replace("handler: review", "handler: careful")
    run = engine.start(
        par_line(text), triggered_by=BOB, llm=adapter,
        handlers=dict(HANDLERS, broken=broken, careful=careful), station_bounds=bounds(0.02),
    )  # fmt: skip
    assert status(run) is RunStatus.FAILED and run.end_reason == "station 'a' failed"
    assert adapter.calls == 0 and "after" not in calls
    reasons = {r.data["reason"] for r in run.audit.records() if r.type == "station.cancelled"}
    assert reasons == {"sibling_failed:a"}


def test_branches_that_never_started_are_listed_as_not_started() -> None:
    @parallel_safe
    def broken(ctx: StationContext) -> dict[str, Any]:
        raise RuntimeError("boom")

    engine = Engine(dict(HANDLERS), max_parallel=1)
    text = PAR_LINE.replace(
        "{id: a, kind: agent, handler: review", "{id: a, kind: agent, handler: broken"
    )
    run = engine.start(
        par_line(text), triggered_by=BOB, llm=SlowAdapter(together=1),
        handlers=dict(HANDLERS, broken=broken), station_bounds=bounds(0.02),
    )  # fmt: skip
    joined = next(r for r in run.audit.records() if r.type == "parallel.joined")
    assert joined.data == {
        "group": "reviews",
        "outcome": "failed",
        "finished": [],
        "cancelled": [],
        "not_started": ["b", "c"],
        "failed": "a",
    }
    assert [r.data["station"] for r in run.audit.records() if r.type == "station.started"] == [
        "intake",
        "a",
    ]


# ------------------------------------------------------------------ restarts during a step
class Crash(BaseException):
    """Stands for the process dying: the engine does not catch it."""


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Path]:
    yield tmp_path / "magister.db"


def _site(db: Path, state: Any = None) -> tuple[Engine, SqliteAuditStore, Any]:
    store = SqliteAuditStore(db)
    state = state if state is not None else SqliteRunStateStore(db)
    return (
        Engine({}, audit_store=store, clock=SimClock(), audit_key=KEY, state_store=state),
        store,
        state,
    )


def _rebind(handlers: dict[str, Any]) -> Any:
    return lambda restored: RunBinding(handlers=handlers, llm=SimulatedLLM(SCRIPT))


def test_a_crash_in_the_middle_of_a_step_ends_the_run_and_reruns_no_branch(db: Path) -> None:
    sent: list[str] = []

    @parallel_safe
    def dying(ctx: StationContext) -> dict[str, Any]:
        ctx.llm.complete(system="You review.", prompt="b")
        sent.append("b")
        raise Crash

    handlers = dict(HANDLERS, dying=dying)
    text = PAR_LINE.replace(
        "{id: b, kind: agent, handler: review", "{id: b, kind: agent, handler: dying"
    )
    first, _, _ = _site(db)
    with pytest.raises(Crash):
        first.start(par_line(text), triggered_by=BOB, handlers=handlers, llm=SimulatedLLM(SCRIPT))
    run_id = first.runs()[0].id

    second, store, state = _site(db)
    report = second.restore(_rebind(handlers))
    assert report.restored == []
    assert "not re-run" in report.ended[run_id]
    assert sent == ["b"]  # never executed again
    records = store.records(run_id)
    verify_records(records, key=KEY, require_sealed=True)
    interrupted = [r.data for r in records if r.type == "station.interrupted"]
    assert interrupted == [
        {"station": s, "kind": "agent", "side_effect": "read", "attempt": 1, "parallel": "reviews"}
        for s in "abc"
    ]
    assert records[-1].type == "run.ended" and records[-1].data["status"] == "failed"
    calls = sum(r.data["cost_usd"] for r in records if r.type == "llm.call")
    assert records[-1].data["cost_usd"] == pytest.approx(calls)  # the calls made are charged
    assert state.items() == []


def test_a_crash_after_a_sibling_finished_mid_step_reruns_no_branch(db: Path) -> None:
    """Review N1: the state is saved when a and c finish, while b has started and called its
    model; the process then dies. b's start is in the saved chain: interrupted, never re-run."""
    sent: list[str] = []
    b_called, saved = threading.Event(), threading.Event()

    class Watch(MemoryRunStateStore):
        def put(self, run_id: str, blob: str) -> None:
            super().put(run_id, blob)
            if '"executing":["b"]' in blob:
                saved.set()  # saved mid-step: a and c finished, b still executing

    @parallel_safe
    def racing(ctx: StationContext) -> dict[str, Any]:
        if ctx.station.id == "b":
            ctx.llm.complete(system="You review.", prompt="b")
            sent.append("b")
            b_called.set()
            assert saved.wait(10)
            raise Crash
        assert b_called.wait(10)
        return review(ctx)

    handlers = dict(HANDLERS, review=racing)
    state = Watch()
    store = SqliteAuditStore(db)
    first = Engine(
        {},
        audit_store=store,
        clock=SimClock(),
        audit_key=KEY,
        state_store=state,
        deterministic_parallel=False,
    )
    with pytest.raises(Crash):
        first.start(par_line(), triggered_by=BOB, handlers=handlers, llm=SimulatedLLM(SCRIPT))
    assert saved.is_set()
    run_id = first.runs()[0].id
    survivor = MemoryRunStateStore()
    for rid, blob in state.items():
        survivor.put(rid, blob)
    second = Engine({}, audit_store=store, clock=SimClock(), audit_key=KEY, state_store=survivor)
    report = second.restore(_rebind(handlers))
    assert "not re-run" in report.ended[run_id], report
    assert sent == ["b"]  # never executed again
    records = store.records(run_id)
    interrupted = [r.data for r in records if r.type == "station.interrupted"]
    assert [i["station"] for i in interrupted] == ["b"]
    verify_records(records, key=KEY, require_sealed=True)


def test_a_crash_before_any_branch_started_restores_the_run_stopped(db: Path) -> None:
    class DiesAtTheStep(MemoryRunStateStore):
        """The process dies right after the step's executing marker is saved."""

        def put(self, run_id: str, blob: str) -> None:
            super().put(run_id, blob)
            if '"parallel":{' in blob and '"executing":["a","b","c"]' in blob:
                raise Crash

    state = DiesAtTheStep()
    first, _, _ = _site(db, state)
    with pytest.raises(Crash):
        first.start(par_line(), triggered_by=BOB, handlers=dict(HANDLERS), llm=SimulatedLLM(SCRIPT))
    survivor = MemoryRunStateStore()
    for run_id, blob in state.items():
        survivor.put(run_id, blob)
    second, store, _ = _site(db, survivor)
    report = second.restore(_rebind(dict(HANDLERS)))
    (run,) = second.runs()
    assert report.restored == [run.id]
    assert status(run) is RunStatus.STOPPED and run.andon is not None
    assert run.andon.reason == "restarted"
    assert "parallel.started" not in [r.type for r in store.records(run.id)]
    second.release_andon(run, BOB, "checked")
    assert status(run) is RunStatus.AWAITING_GATE
    approve(second, run)
    assert status(run) is RunStatus.COMPLETED
    verify_records(store.records(run.id), key=KEY, require_sealed=True)


def test_a_crash_after_the_step_started_and_before_any_branch_runs_it_again(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only `parallel.started` follows the saved position: nothing was spent, the step is safe
    to run again (ADR 0016, section 7); restore closes it as `interrupted_before_start`."""
    from magister import telemetry

    real = telemetry.tracer.start_as_current_span

    def dying(name: str, *args: Any, **kwargs: Any) -> Any:
        if name.startswith("magister.parallel "):
            raise Crash  # right after parallel.started, before any branch thread
        return real(name, *args, **kwargs)

    first, _, _ = _site(db)
    monkeypatch.setattr(telemetry.tracer, "start_as_current_span", dying)
    with pytest.raises(Crash):
        first.start(par_line(), triggered_by=BOB, handlers=dict(HANDLERS), llm=SimulatedLLM(SCRIPT))
    monkeypatch.setattr(telemetry.tracer, "start_as_current_span", real)
    second, store, _ = _site(db)
    report = second.restore(_rebind(dict(HANDLERS)))
    (run,) = second.runs()
    assert report.restored == [run.id]
    shown = [(r.type, r.data.get("outcome")) for r in store.records(run.id)][-5:]
    assert shown == [
        ("parallel.started", None),
        ("run.restored", None),
        ("parallel.joined", "interrupted_before_start"),
        ("andon.pulled", None),
        ("run.halted", None),
    ]
    joined = next(r for r in store.records(run.id) if r.type == "parallel.joined")
    assert joined.data["not_started"] == ["a", "b", "c"]
    second.release_andon(run, BOB, "checked")
    assert status(run) is RunStatus.AWAITING_GATE
    approve(second, run)
    assert status(run) is RunStatus.COMPLETED
    verify_records(store.records(run.id), key=KEY, require_sealed=True)


def test_a_step_stopped_by_the_andon_survives_a_restart(db: Path) -> None:
    first, _, _ = _site(db)
    pulled = threading.Event()

    @parallel_safe
    def quick(ctx: StationContext) -> dict[str, Any]:
        return {"review": {"text": "a by code", "feedback": []}}

    @parallel_safe
    def puller(ctx: StationContext) -> dict[str, Any]:
        out = review(ctx)
        if not pulled.is_set():
            pulled.set()
            first.pull_andon(first.runs()[0], BOB, "pause")
        return out

    text = PAR_LINE.replace(
        "{id: a, kind: agent, handler: review",
        "{id: a, kind: tool, side_effect: read, handler: quick",
    ).replace("{id: b, kind: agent, handler: review", "{id: b, kind: agent, handler: puller")
    handlers = dict(HANDLERS, quick=quick, puller=parallel_safe(lambda ctx: review(ctx)))
    run = first.start(
        par_line(text), triggered_by=BOB, handlers=dict(HANDLERS, quick=quick, puller=puller),
        llm=SimulatedLLM(SCRIPT),
    )  # fmt: skip
    assert status(run) is RunStatus.STOPPED

    second, store, _ = _site(db)
    report = second.restore(_rebind(handlers))
    (back,) = second.runs()
    assert report.restored == [back.id]
    assert back.parallel is not None and back.parallel.finished == ["a"]
    second.release_andon(back, BOB, "go on")
    assert status(back) is RunStatus.AWAITING_GATE
    again = [r for r in store.records(back.id) if r.type == "parallel.started"][-1]
    assert again.data["stations"] == ["b", "c"]
    approve(second, back)
    assert status(back) is RunStatus.COMPLETED
    verify_records(store.records(back.id), key=KEY, require_sealed=True)


def test_a_saved_step_that_names_another_group_is_refused(db: Path) -> None:
    import json

    from magister.state import state_mac

    state = MemoryRunStateStore()
    first, _, _ = _site(db, state)
    run = first.start(
        par_line(), triggered_by=BOB, handlers=dict(HANDLERS), llm=SimulatedLLM(SCRIPT)
    )
    ((rid, blob),) = state.items()
    outer = json.loads(blob)
    outer["state"]["parallel"] = {
        "group": "nope", "finished": [], "executing": [], "not_started": [], "shares_usd": {},
    }  # fmt: skip
    from magister.audit import canonical_json

    outer["mac"] = state_mac(KEY, canonical_json(outer["state"]))
    state.put(rid, json.dumps(outer))
    second, _, _ = _site(db, state)
    report = second.restore(_rebind(dict(HANDLERS)))
    assert "names no group" in report.ended[run.id]


def test_a_restore_with_handlers_not_marked_parallel_safe_is_refused(db: Path) -> None:
    first, _, _ = _site(db)
    run = first.start(
        par_line(), triggered_by=BOB, handlers=dict(HANDLERS), llm=SimulatedLLM(SCRIPT)
    )
    second, _, _ = _site(db)
    unmarked = dict(HANDLERS, review=lambda ctx: review(ctx))
    report = second.restore(_rebind(unmarked))
    assert "not marked parallel-safe" in report.ended[run.id]


# ------------------------------------------------- the provider cap at admission (review S1)
class CappedAdapter(SlowAdapter):
    """The provider's cap has `left` USD left."""

    def __init__(self, *, left: float, **kw: Any) -> None:
        super().__init__(**kw)
        self.left = left

    def remaining_budget_usd(self) -> float | None:
        return self.left


def test_a_provider_cap_below_the_first_calls_stops_the_step_before_any_branch() -> None:
    adapter = CappedAdapter(left=0.25, together=1, worst=0.10)
    engine = Engine(dict(HANDLERS))
    run = engine.start(par_line(), triggered_by=BOB, llm=adapter, station_bounds=bounds(0.10))
    assert status(run) is RunStatus.STOPPED and adapter.calls == 0
    records = run.audit.records()
    pulled = next(r for r in records if r.type == "andon.pulled")
    assert pulled.data["reason"] == "provider_budget_exceeded"
    assert pulled.data["provider"] == "fake"
    assert pulled.data["provider_remaining_usd"] == pytest.approx(0.25)
    assert pulled.data["step_first_calls_usd"] == pytest.approx(0.30)  # three first calls
    started = {r.data["station"] for r in records if r.type == "station.started"}
    assert started == {"intake"} and run.reserved_usd == 0  # no member started
    verify_records(records)


def test_a_provider_cap_that_covers_the_first_calls_lets_the_step_run() -> None:
    adapter = CappedAdapter(left=0.30, together=3, worst=0.10)
    engine = Engine(dict(HANDLERS))
    run = engine.start(par_line(), triggered_by=BOB, llm=adapter, station_bounds=bounds(0.10))
    assert status(run) is RunStatus.AWAITING_GATE and adapter.calls == 6


# --------------------------------------------------------- real races (review S2), live order
def test_branches_racing_for_a_tight_budget_always_give_one_andon_and_no_overspend() -> None:
    for _ in range(20):
        adapter = RecordingAdapter(together=1, worst=0.10, cost=0.10)  # no barrier: real races
        engine = Engine(dict(HANDLERS))
        run = engine.start(
            par_line(), triggered_by=BOB, llm=adapter, station_bounds=bounds(0.10, calls=1)
        )
        records = run.audit.records()
        assert [r.data["reason"] for r in records if r.type == "andon.pulled"] == [
            "budget_exceeded"
        ]
        # Each branch's first call fits its share; whichever second call comes first pulls the
        # Andon, and a branch that had not called yet stops before calling. Never more than
        # one call per share, never more than the budget.
        assert 1 <= adapter.calls <= 3
        assert run.cost_usd == pytest.approx(0.10 * adapter.calls)
        assert run.reserved_usd == 0 and status(run) is RunStatus.STOPPED
        verify_records(records)


def _pull_when_in_flight(adapter: SlowAdapter, *pulls: Any) -> threading.Thread:
    """Once three calls are in flight, run every pull at the same time, then let them finish."""

    def main() -> None:
        deadline = time.monotonic() + 5
        while adapter.in_flight < 3 and time.monotonic() < deadline:
            time.sleep(0.001)
        workers = [threading.Thread(target=p) for p in pulls]
        for w in workers:
            w.start()
        for w in workers:
            w.join(5)
        assert adapter.hold is not None
        adapter.hold.set()

    thread = threading.Thread(target=main, daemon=True)
    thread.start()
    return thread


def test_a_manual_pull_mid_call_stops_every_branch_in_flight() -> None:
    adapter = SlowAdapter(together=3, worst=0.10, hold=threading.Event())
    engine = Engine(dict(HANDLERS))
    puller = _pull_when_in_flight(
        adapter, lambda: engine.pull_andon(engine.runs()[0], BOB, "looks wrong")
    )
    run = engine.start(par_line(), triggered_by=BOB, llm=adapter, station_bounds=bounds(0.10))
    puller.join(5)
    assert status(run) is RunStatus.STOPPED and adapter.calls == 3  # sent calls finish...
    records = run.audit.records()
    assert sum(r.type == "llm.call" for r in records) == 3  # ...are charged and recorded
    assert sum(r.type == "station.cancelled" for r in records) == 3
    assert run.cost_usd == pytest.approx(0.03) and run.reserved_usd == 0
    verify_records(records)
    engine.release_andon(run, BOB, "checked")
    assert status(run) is RunStatus.AWAITING_GATE


def test_a_global_and_a_manual_pull_at_once_mid_step() -> None:
    adapter = SlowAdapter(together=3, worst=0.10, hold=threading.Event())
    engine = Engine(dict(HANDLERS))
    puller = _pull_when_in_flight(
        adapter,
        lambda: engine.pull_andon(engine.runs()[0], BOB, "mine"),
        lambda: engine.pull_global_andon(BOB, "everyone"),
    )
    run = engine.start(par_line(), triggered_by=BOB, llm=adapter, station_bounds=bounds(0.10))
    puller.join(5)
    assert status(run) is RunStatus.STOPPED
    records = run.audit.records()
    scopes = sorted(r.data["scope"] for r in records if r.type == "andon.pulled")
    assert scopes == ["global", "run"]
    assert run.andon is not None and run.andon.reason == "mine"
    verify_records(records)
    engine.release_andon(run, BOB, "mine is fine")
    assert status(run) is RunStatus.STOPPED  # the global Andon still holds it
    engine.release_global_andon(BOB, "all clear")
    assert status(run) is RunStatus.AWAITING_GATE
    verify_records(run.audit.records())
