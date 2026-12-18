"""The automatic evaluator before a gate (ADR 0027, phase 1: the deterministic check).

Covers the load rules, the loop (pass, send back, exhausted, no improvement, evaluator error,
too large), the records and their order, the gate binding (`seen_evaluation_sha256`), a human
rejection starting a fresh loop, the worst case, a parallel member's loop, the Andon inside a
loop, restarts at the gate and in the middle of a loop, and FinOps.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from magister import (
    ArtifactStatus,
    Decision,
    Engine,
    LineDef,
    LineDefinitionError,
    MagisterError,
    SimClock,
    SimulatedLLM,
    SqliteAuditStore,
    StationContext,
    parallel_safe,
    verify_records,
)
from magister.budget import attempts_per_station, max_model_calls, station_bounds, worst_case
from magister.engine import Run, RunBinding, RunStatus
from magister.evaluation import EvaluationContext, notes_text, retry_prompt_bytes
from magister.finops import analyse_run
from magister.state import SqliteRunStateStore

from .conftest import ALICE, BOB, ERIN

KEY = b"e" * 32  # test key, obviously fake

EV_LINE = """
name: ev
version: 1
budget_usd: 1.0
stations:
  - id: draft
    kind: agent
    handler: draft
    evaluate: {max_auto_retries: 2, max_attempt_bytes: 4000, check: no_todo, items: text.items}
  - {id: review, kind: gate, reviews: [draft], on_reject: draft, max_retries: 1}
  - {id: publish, kind: tool, handler: publish, inputs: [draft], side_effect: write}
"""

SEEN: list[str] = []  # what each draft call was shown of its evaluation


def draft(ctx: StationContext) -> dict[str, Any]:
    SEEN.append(notes_text(ctx.evaluation))
    reply = ctx.llm.complete(system="You draft.", prompt=f"topic={ctx.initial['topic']}")
    items = [w for w in reply.text.split() if w != "TODO"]
    return {"text": {"body": reply.text, "items": items, "feedback": ctx.feedback}}


def no_todo(ctx: EvaluationContext) -> list[dict[str, str]]:
    body = ctx.attempt["text"]["body"]
    return [
        {"code": "todo", "detail": f"TODO number {n} is still in the draft"}
        for n in range(1, body.split().count("TODO") + 1)
    ]


def publish(ctx: StationContext) -> dict[str, Any]:
    return {"published": ctx.inputs["draft"]["text"]["body"]}


HANDLERS: dict[str, Any] = {"draft": draft, "no_todo": no_todo, "publish": publish}


@pytest.fixture(autouse=True)
def _clear() -> Iterator[None]:
    SEEN.clear()
    yield


def ev_line(text: str = EV_LINE) -> LineDef:
    return LineDef.from_yaml(text)


def start(
    answers: list[str], *, line: LineDef | None = None, **handlers: Any
) -> tuple[Engine, Run]:
    engine = Engine({**HANDLERS, **handlers}, clock=SimClock(), simulated=True)
    run = engine.start(
        line or ev_line(),
        triggered_by=BOB,
        initial={"topic": "x"},
        llm=SimulatedLLM({"draft": answers}),
    )
    return engine, run


def status(run: Run) -> RunStatus:
    return run.status


def types(run: Run) -> list[str]:
    return [r.type for r in run.audit.records()]


def records(run: Run, type_: str) -> list[dict[str, Any]]:
    return [r.data for r in run.audit.records() if r.type == type_]


def approve(engine: Engine, run: Run, **extra: Any) -> Run:
    gate = run.pending_gate
    assert gate is not None
    seen = extra.pop("seen_evaluation_sha256", gate.evaluation_sha256 or None)
    return engine.decide(
        run,
        gate.id,
        principal=ALICE,
        decision=Decision.APPROVE,
        seen_sha256=gate.content_sha256,
        seen_evaluation_sha256=seen,
        **extra,
    )


# ------------------------------------------------------------------------- load-time rules
def _line(station: str) -> LineDef:
    return LineDef.from_yaml(
        f"name: t\nversion: 1\nstations:\n  - {station}\n  - {{id: g, kind: gate, reviews: [a]}}\n"
    )


@pytest.mark.parametrize(
    ("station", "message"),
    [
        (
            "{id: a, kind: tool, handler: h, side_effect: read, evaluate: "
            "{max_auto_retries: 1, max_attempt_bytes: 10, check: c}}",
            "only AI stations",
        ),
        (
            "{id: a, kind: agent, handler: h, evaluate: "
            "{max_auto_retries: 4, max_attempt_bytes: 10, check: c}}",
            "max_auto_retries",
        ),
        (
            "{id: a, kind: agent, handler: h, evaluate: "
            "{max_auto_retries: 0, max_attempt_bytes: 10, check: c}}",
            "max_auto_retries",
        ),
        (
            "{id: a, kind: agent, handler: h, evaluate: "
            "{max_auto_retries: 1, max_attempt_bytes: 200001, check: c}}",
            "max_attempt_bytes",
        ),
        (
            "{id: a, kind: agent, handler: h, evaluate: {max_auto_retries: 1, check: c}}",
            "max_attempt_bytes",
        ),
        (  # phase 2: the AI judge does not exist yet
            "{id: a, kind: agent, handler: h, evaluate: "
            "{max_auto_retries: 1, max_attempt_bytes: 10, check: c, judge: {handler: j}}}",
            "judge",
        ),
    ],
)
def test_an_evaluate_block_that_breaks_a_rule_is_refused(station: str, message: str) -> None:
    with pytest.raises(LineDefinitionError, match=message):
        _line(station)


def test_only_a_station_a_gate_reviews_can_be_evaluated() -> None:
    with pytest.raises(LineDefinitionError, match="no gate reviews it"):
        LineDef.from_yaml(
            "name: t\nversion: 1\nstations:\n"
            "  - {id: a, kind: agent, handler: h, evaluate: "
            "{max_auto_retries: 1, max_attempt_bytes: 10, check: c}}\n"
        )


def test_evaluate_counts_in_the_fingerprint_only_when_set() -> None:
    plain = LineDef.from_yaml(
        EV_LINE.replace(
            "    evaluate: {max_auto_retries: 2, max_attempt_bytes: 4000, check: no_todo, items: "
            "text.items}\n",
            "",
        )
    )
    assert plain.stations[0].evaluate is None
    assert plain.fingerprint() != ev_line().fingerprint()
    # Absent means absent: the same line written before ADR 0027 keeps its fingerprint.
    data = plain.model_dump(mode="json")
    for s in data["stations"]:
        s.pop("evaluate", None)
    assert LineDef.from_dict(data).fingerprint() == plain.fingerprint()


# ------------------------------------------------------------------------------- the loop
def test_a_first_attempt_that_passes_goes_to_the_gate_with_its_verdict() -> None:
    _, run = start(["a clean draft"])
    assert status(run) is RunStatus.AWAITING_GATE
    assert types(run)[1:7] == [
        "station.started",
        "llm.call",
        "artifact.proposed",
        "station.finished",
        "evaluation.recorded",
        "evaluation.ended",
    ]
    (rec,) = records(run, "evaluation.recorded")
    assert rec["outcome"] == "pass" and rec["failing"] == [] and rec["station"] == "draft"
    assert records(run, "evaluation.ended") == [
        {"station": "draft", "attempts": 1, "reason": "passed", "artifacts": ["draft.text.v1"]}
    ]
    gate = run.pending_gate
    assert gate is not None and gate.artifact_ids == ["draft.text.v1"]
    assert gate.evaluation[0]["ended"] == "passed"
    assert list(gate.evaluation_sha256) == ["draft:eval.verdict.v1"]
    verdict = run.artifacts.get("draft:eval.verdict.v1")
    assert verdict.status is ArtifactStatus.RELEASED and verdict.payload["outcome"] == "pass"
    assert verdict.derived_from == ("draft.text.v1",)
    requested = records(run, "gate.requested")[0]
    assert requested["evaluation_sha256"] == gate.evaluation_sha256


def test_failed_attempts_are_sent_back_with_the_notes_until_one_passes() -> None:
    _, run = start(["TODO TODO one", "TODO two", "three"])
    assert status(run) is RunStatus.AWAITING_GATE
    assert SEEN == [
        "none",
        "todo: TODO number 1 is still in the draft\ntodo: TODO number 2 is still in the draft",
        "todo: TODO number 1 is still in the draft",
    ]
    assert [r["outcome"] for r in records(run, "evaluation.recorded")] == ["fail", "fail", "pass"]
    returned = records(run, "artifact.returned")
    assert [(r["auto_attempt"], r["artifacts"], r["next_attempt"]) for r in returned] == [
        (1, ["draft.text.v1"], 2),
        (2, ["draft.text.v2"], 3),
    ]
    assert run.artifacts.get("draft.text.v1").status is ArtifactStatus.RETURNED
    assert run.artifacts.get("draft.text.v2").status is ArtifactStatus.RETURNED
    assert [a.id for a in run.artifacts.current("draft")] == ["draft.text.v3"]
    # Executions count executions: the retries are the same one, numbered apart.
    assert run.executions["draft"] == 1
    started = records(run, "station.started")
    assert [s.get("auto_attempt") for s in started] == [None, 2, 3]
    assert [s["attempt"] for s in started] == [1, 1, 1]
    # Everything shown to the retry is in its provenance.
    assert run.artifacts.get("draft.text.v3").derived_from == ("draft:eval.verdict.v2",)
    gate = run.pending_gate
    assert gate is not None and gate.artifact_ids == ["draft.text.v3"]
    assert sorted(gate.evaluation_sha256) == [
        "draft.text.v1",
        "draft.text.v2",
        "draft:eval.verdict.v1",
        "draft:eval.verdict.v2",
        "draft:eval.verdict.v3",
    ]
    (summary,) = gate.evaluation
    assert summary["ended"] == "passed"
    assert [a["outcome"] for a in summary["attempts"]] == ["fail", "fail", "pass"]
    # No gate opened while the loop ran.
    kinds = types(run)
    assert kinds.index("gate.requested") > kinds.index("evaluation.ended")
    assert "items_removed" not in records(run, "evaluation.ended")[0]  # 2 items, then 2


def test_the_loop_ends_exhausted_and_the_last_attempt_goes_to_the_gate() -> None:
    _, run = start(["TODO TODO TODO", "TODO TODO", "TODO"])
    assert status(run) is RunStatus.AWAITING_GATE
    assert records(run, "evaluation.ended")[0]["reason"] == "exhausted"
    assert run.pending_gate is not None and run.pending_gate.artifact_ids == ["draft.text.v3"]
    assert len(records(run, "llm.call")) == 3  # 1 + max_auto_retries, never more


def test_no_improvement_stops_the_loop_early() -> None:
    _, run = start(["TODO a", "TODO b", "c"])
    ended = records(run, "evaluation.ended")[0]
    assert ended["reason"] == "no_improvement" and ended["attempts"] == 2
    assert len(records(run, "llm.call")) == 2


def test_a_retry_with_fewer_items_is_flagged() -> None:
    _, run = start(["TODO one two three", "one"])
    ended = records(run, "evaluation.ended")[0]
    assert ended["reason"] == "passed" and ended["items_removed"] == 2
    gate = run.pending_gate
    assert gate is not None and gate.evaluation[0]["items_removed"] == 2  # review item 5
    assert [r["items"] for r in records(run, "evaluation.recorded")] == [3, 1]


def test_an_evaluator_failure_goes_to_the_gate_not_evaluated() -> None:
    def broken(ctx: EvaluationContext) -> list[dict[str, str]]:
        raise RuntimeError("the check crashed")

    _, run = start(["TODO a"], no_todo=broken)
    assert status(run) is RunStatus.AWAITING_GATE  # never a failed run...
    (rec,) = records(run, "evaluation.recorded")
    assert rec["outcome"] == "error" and rec["error_type"] == "RuntimeError"
    assert records(run, "evaluation.ended")[0]["reason"] == "evaluator_error"  # ...never a pass


@pytest.mark.parametrize(
    "answer",
    [
        [{"code": "Bad Code", "detail": "x"}],
        [{"code": "ok", "detail": ""}],
        [{"code": "ok", "detail": "x" * 301}],
        [{"code": "ok", "detail": "x", "extra": 1}],
        [{"code": "ok", "detail": "x"}] * 51,
        "not a list",
    ],
)
def test_a_malformed_check_answer_is_an_evaluator_error(answer: Any) -> None:
    _, run = start(["a"], no_todo=lambda ctx: answer)
    assert records(run, "evaluation.ended")[0]["reason"] == "evaluator_error"


def test_an_attempt_too_large_to_show_back_is_still_checked_then_goes_to_the_gate() -> None:
    small = ev_line(EV_LINE.replace("max_attempt_bytes: 4000", "max_attempt_bytes: 20"))
    _, run = start(["TODO a long enough draft to pass twenty bytes"], line=small)
    (rec,) = records(run, "evaluation.recorded")
    assert rec["outcome"] == "fail"  # the check ran on it
    assert records(run, "evaluation.ended")[0]["reason"] == "too_large_to_retry"


# ------------------------------------------------------------------------------- the gate
def test_a_decision_must_bind_the_evaluation() -> None:
    engine, run = start(["TODO x", "y"])
    gate = run.pending_gate
    assert gate is not None
    with pytest.raises(MagisterError, match="seen_evaluation_sha256"):
        approve(engine, run, seen_evaluation_sha256=None)
    wrong = dict(gate.evaluation_sha256)
    wrong["draft.text.v1"] = "0" * 64
    with pytest.raises(MagisterError, match="evaluation changed"):
        approve(engine, run, seen_evaluation_sha256=wrong)
    with pytest.raises(MagisterError, match="unopened"):
        approve(engine, run, unopened=["draft.text.v2"])  # under review, not an attempt
    assert status(run) is RunStatus.AWAITING_GATE
    approve(engine, run, unopened=["draft:eval.verdict.v1"])
    assert status(run) is RunStatus.COMPLETED
    decided = records(run, "gate.decided")[0]
    assert decided["seen_evaluation_sha256"] == gate.evaluation_sha256
    assert decided["unopened"] == ["draft:eval.verdict.v1"]
    # Returned attempts are never approved.
    assert run.artifacts.get("draft.text.v1").status is ArtifactStatus.RETURNED
    assert run.artifacts.get("draft.text.v2").status is ArtifactStatus.APPROVED
    verify_records(run.audit.records())


def test_an_omitted_unopened_records_that_nothing_was_opened() -> None:
    """Review item 1: a client that does not say what was opened opened nothing (as ADR 0025's
    `opened`), so the record never reads as if every attempt was looked at."""
    engine, run = start(["TODO x", "y"])
    gate = run.pending_gate
    assert gate is not None
    approve(engine, run)  # seen_evaluation_sha256 given, unopened omitted
    decided = records(run, "gate.decided")[0]
    assert (
        decided["unopened"]
        == sorted(gate.evaluation_sha256)
        == [
            "draft.text.v1",
            "draft:eval.verdict.v1",
            "draft:eval.verdict.v2",
        ]
    )


def test_an_empty_unopened_records_that_everything_was_opened() -> None:
    engine, run = start(["TODO x", "y"])
    approve(engine, run, unopened=[])
    assert "unopened" not in records(run, "gate.decided")[0]


def test_an_edit_keeps_the_evaluation_for_the_second_person() -> None:
    """Review item 2: after an edit, the next person still sees every attempt, the verdicts and
    how the loop ended, and binds them, including the attempt the edit replaced."""
    engine, run = start(["TODO x", "TODO y"])  # the retry fails as before: no improvement
    first = run.pending_gate
    assert first is not None and first.evaluation[0]["ended"] == "no_improvement"
    engine.decide(
        run,
        first.id,
        principal=ALICE,
        decision=Decision.EDIT,
        note="removed the TODO",
        replacements={"draft.text.v2": {"body": "y", "items": ["y"], "feedback": []}},
        seen_sha256=first.content_sha256,
        seen_evaluation_sha256=first.evaluation_sha256,
        unopened=[],
    )
    second = run.pending_gate
    assert second is not None and second.artifact_ids == ["draft.text.v3"]
    [loop] = second.evaluation
    assert loop["ended"] == "no_improvement" and len(loop["attempts"]) == 2
    # The edited attempt is no longer under review: it is bound with the returned ones.
    assert {"draft.text.v1", "draft.text.v2"} <= set(second.evaluation_sha256)
    assert "draft.text.v3" not in second.evaluation_sha256  # under review: bound by seen_sha256
    with pytest.raises(MagisterError, match="seen_evaluation_sha256"):
        engine.decide(
            run,
            second.id,
            principal=ERIN,
            decision=Decision.APPROVE,
            seen_sha256=second.content_sha256,
        )
    engine.decide(
        run,
        second.id,
        principal=ERIN,
        decision=Decision.APPROVE,
        seen_sha256=second.content_sha256,
        seen_evaluation_sha256=second.evaluation_sha256,
    )
    assert status(run) is RunStatus.COMPLETED
    assert records(run, "gate.requested")[1]["evaluation"] == second.evaluation
    verify_records(run.audit.records())


def test_a_gate_with_no_evaluation_refuses_an_evaluation_binding() -> None:
    from .conftest import TOY_LINE
    from .conftest import draft as toy_draft
    from .conftest import publish as toy_publish

    engine = Engine({"draft": toy_draft, "publish": toy_publish}, clock=SimClock(), simulated=True)
    run = engine.start(
        LineDef.from_yaml(TOY_LINE),
        triggered_by=BOB,
        initial={"topic": "x"},
        llm=SimulatedLLM({"draft": ["d"]}),
    )
    gate = run.pending_gate
    assert gate is not None and gate.evaluation == [] and gate.evaluation_sha256 == {}
    with pytest.raises(MagisterError, match="no automatic evaluation"):
        engine.decide(
            run,
            gate.id,
            principal=ALICE,
            decision=Decision.APPROVE,
            seen_sha256=gate.content_sha256,
            seen_evaluation_sha256={},
        )
    requested = records(run, "gate.requested")[0]
    assert "evaluation" not in requested and "evaluation_sha256" not in requested


def test_a_human_rejection_starts_a_fresh_loop() -> None:
    engine, run = start(["TODO a", "b", "TODO c", "d"])
    gate = run.pending_gate
    assert gate is not None
    engine.decide(
        run,
        gate.id,
        principal=ALICE,
        decision=Decision.REJECT,
        note="say more",
        seen_sha256=gate.content_sha256,
        seen_evaluation_sha256=gate.evaluation_sha256,
    )
    assert status(run) is RunStatus.AWAITING_GATE
    started = records(run, "station.started")
    assert [(s["attempt"], s.get("auto_attempt")) for s in started] == [
        (1, None),
        (1, 2),
        (2, None),
        (2, 2),
    ]
    again = run.pending_gate
    assert again is not None and again.artifact_ids == ["draft.text.v4"]
    # The new request carries the new loop only.
    assert [a["evaluation"] for a in again.evaluation[0]["attempts"]] == [
        "draft:eval.verdict.v3",
        "draft:eval.verdict.v4",
    ]
    assert run.artifacts.get("draft.text.v4").payload["feedback"] == ["say more"]


# ------------------------------------------------------------------------------ the budget
def test_the_worst_case_counts_every_automatic_attempt() -> None:
    line = ev_line()
    # draft: (1 + 1 human retry) x (1 + 2 automatic retries)
    assert attempts_per_station(line) == {"draft": 6}
    assert max_model_calls(line, asks_per_run=1, json_repairs=1) == 12

    class Priced:
        provider = "fake"
        model = "m"
        max_tokens = 100

        def estimate_max_cost_usd(self, *, system: str, prompt: str) -> float:
            return len(prompt) / 1_000_000

        def remaining_budget_usd(self) -> float | None:
            return None

        def complete(self, **kw: Any) -> Any:  # pragma: no cover - never called
            raise AssertionError

        def complete_bounded(self, **kw: Any) -> Any:  # pragma: no cover - never called
            raise AssertionError

    bounds = station_bounds(line, Priced(), prompt_bytes=1000)
    assert bounds["draft"]["calls"] == 2 * 3
    size = 1000 + retry_prompt_bytes(line, "draft")
    assert bounds["draft"]["per_call_usd"] == round(size / 1_000_000, 8)
    worst = worst_case(line, Priced(), prompt_bytes=1000)
    assert worst.calls == 12
    assert worst.total_usd == round(12 * size / 1_000_000, 6)
    assert retry_prompt_bytes(line, "draft") > 4000
    assert retry_prompt_bytes(line, "publish") == 0


# ---------------------------------------------------------------------- a parallel member
PAR_LINE = """
name: evpar
version: 1
budget_usd: 1.0
stations:
  - {id: intake, kind: tool, handler: intake, side_effect: read}
  - id: a
    kind: agent
    handler: review
    inputs: [intake]
    parallel: reviews
    evaluate: {max_auto_retries: 1, max_attempt_bytes: 4000, check: par_check}
  - {id: b, kind: agent, handler: review, inputs: [intake], parallel: reviews}
  - {id: gate, kind: gate, reviews: [a, b], on_reject: a, max_retries: 1}
"""


def intake(ctx: StationContext) -> dict[str, Any]:
    return {"dossier": {"topic": "x"}}


@parallel_safe
def review(ctx: StationContext) -> dict[str, Any]:
    reply = ctx.llm.complete(
        system="You review.", prompt=f"{ctx.station.id} {notes_text(ctx.evaluation)}"
    )
    return {"review": {"text": reply.text}}


@parallel_safe  # it runs in the member's branch
def par_check(ctx: EvaluationContext) -> list[dict[str, str]]:
    text = ctx.attempt["review"]["text"]
    return [{"code": "bad", "detail": "the review is bad"}] if "bad" in text else []


def _par_run(run_id: str) -> tuple[Engine, Run]:
    engine = Engine(
        {"intake": intake, "review": review, "par_check": par_check},
        clock=SimClock(),
        simulated=True,
    )
    run = engine.start(
        LineDef.from_yaml(PAR_LINE),
        triggered_by=BOB,
        initial={},
        llm=SimulatedLLM({"a": ["a bad", "a good"], "b": ["b good"]}),
        run_id=run_id,
    )
    return engine, run


def test_a_parallel_member_loops_inside_its_branch_only() -> None:
    _, run = _par_run("run-evpar")
    assert status(run) is RunStatus.AWAITING_GATE
    started = [
        (r.data["station"], r.data.get("auto_attempt"))
        for r in run.audit.records()
        if r.type == "station.started"
    ]
    assert sorted(started, key=str) == sorted(
        [("intake", None), ("a", None), ("b", None), ("a", 2)], key=str
    )
    for type_ in ("evaluation.recorded", "artifact.returned", "evaluation.ended"):
        assert all(r["parallel"] == "reviews" for r in records(run, type_))
    gate = run.pending_gate
    assert gate is not None and sorted(gate.artifact_ids) == ["a.review.v2", "b.review.v1"]
    assert [e["station"] for e in gate.evaluation] == ["a"]
    # The deterministic scheduler makes the chain a pure function of line and script.
    _, again = _par_run("run-evpar")
    assert [(r.type, r.actor) for r in run.audit.records()] == [
        (r.type, r.actor) for r in again.audit.records()
    ]


def test_a_parallel_members_check_must_be_parallel_safe() -> None:
    def unsafe(ctx: EvaluationContext) -> list[dict[str, str]]:
        return []

    engine = Engine(
        {"intake": intake, "review": review, "par_check": unsafe}, clock=SimClock(), simulated=True
    )
    with pytest.raises(LineDefinitionError, match="par_check"):
        engine.start(
            LineDef.from_yaml(PAR_LINE), triggered_by=BOB, initial={}, llm=SimulatedLLM({})
        )


def test_a_missing_check_handler_is_refused_at_start() -> None:
    engine = Engine({"draft": draft, "publish": publish}, clock=SimClock(), simulated=True)
    with pytest.raises(LineDefinitionError, match="no_todo"):
        engine.start(ev_line(), triggered_by=BOB, initial={"topic": "x"}, llm=SimulatedLLM({}))


def test_a_parallel_members_share_covers_its_attempts() -> None:
    line = LineDef.from_yaml(PAR_LINE)
    assert attempts_per_station(line) == {"a": 4, "b": 2}


# ------------------------------------------------------------------- the Andon in a loop
def test_an_andon_inside_the_loop_resumes_with_the_attempts_left() -> None:
    calls: list[int] = []

    def stopping(ctx: StationContext) -> dict[str, Any]:
        calls.append(1)
        if len(calls) == 2:  # the first retry: a manager pulls the cord meanwhile
            (run,) = [r for r in engine.runs() if r.id == ctx.run_id]
            puller = threading.Thread(target=engine.pull_andon, args=(run, BOB, "look"))
            puller.start()
            puller.join()
        return draft(ctx)

    engine = Engine({**HANDLERS, "draft": stopping}, clock=SimClock(), simulated=True)
    run = engine.start(
        ev_line(),
        triggered_by=BOB,
        initial={"topic": "x"},
        llm=SimulatedLLM({"draft": ["TODO TODO", "TODO", "TODO", "clean"]}),
    )
    assert status(run) is RunStatus.STOPPED
    assert run.evaluations["draft"].open and run.evaluations["draft"].next == 2
    engine.release_andon(run, BOB, "carry on")
    started = [s.get("auto_attempt") for s in records(run, "station.started")]
    # The interrupted retry runs again as the same attempt; the counter was not reset.
    assert started == [None, 2, 2, 3]
    assert records(run, "evaluation.ended")[0]["attempts"] == 3


# ------------------------------------------------------------------------------- restarts
class World:
    def __init__(self, answers: list[str]) -> None:
        self.answers = answers
        self.crash_on: int | None = None
        self.calls = 0

    def handlers(self) -> dict[str, Any]:
        def crashing(ctx: StationContext) -> dict[str, Any]:
            self.calls += 1
            if self.calls == self.crash_on:
                raise KeyboardInterrupt  # stands for the process dying mid-loop
            return draft(ctx)

        return {**HANDLERS, "draft": crashing}

    def rebind(self, restored: Any) -> RunBinding:
        return RunBinding(handlers=self.handlers(), llm=SimulatedLLM({"draft": self.answers}))


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Path]:
    yield tmp_path / "magister.db"


def _engine(path: Path, opened: list[Any]) -> tuple[Engine, SqliteAuditStore]:
    store = SqliteAuditStore(path)
    state = SqliteRunStateStore(path)
    opened += [store, state]
    return Engine({}, audit_store=store, clock=SimClock(), audit_key=KEY, state_store=state), store


def test_a_gate_with_an_evaluation_survives_a_restart(db: Path) -> None:
    opened: list[Any] = []
    try:
        world = World(["TODO x", "y"])
        first, _ = _engine(db, opened)
        run = first.start(
            ev_line(),
            triggered_by=BOB,
            initial={"topic": "x"},
            handlers=world.handlers(),
            llm=SimulatedLLM({"draft": world.answers}),
            people_simulated=False,
        )
        gate = run.pending_gate
        assert gate is not None
        second, store = _engine(db, opened)
        report = second.restore(world.rebind)
        assert report.restored == [run.id], report.ended
        (again,) = second.runs()
        restored = again.pending_gate
        assert restored is not None
        assert restored.evaluation == gate.evaluation
        assert restored.evaluation_sha256 == gate.evaluation_sha256
        assert again.artifacts.get("draft.text.v1").status is ArtifactStatus.RETURNED
        assert not again.evaluations["draft"].open
        approve(second, again)
        assert status(again) is RunStatus.COMPLETED
        verify_records(store.records(run.id), key=KEY)
    finally:
        for thing in opened:
            thing.close()


def test_a_crash_inside_the_loop_ends_the_run_and_nothing_runs_again(db: Path) -> None:
    opened: list[Any] = []
    try:
        world = World(["TODO x", "y"])
        world.crash_on = 2  # the process dies during the automatic retry
        first, _ = _engine(db, opened)
        with pytest.raises(KeyboardInterrupt):
            first.start(
                ev_line(),
                triggered_by=BOB,
                initial={"topic": "x"},
                handlers=world.handlers(),
                llm=SimulatedLLM({"draft": world.answers}),
                people_simulated=False,
            )
        second, store = _engine(db, opened)
        world.calls = 0
        report = second.restore(world.rebind)
        assert report.restored == [] and len(report.ended) == 1
        assert world.calls == 0  # never re-run
        (run_id,) = report.ended
        assert any(r.type == "station.interrupted" for r in store.records(run_id))
    finally:
        for thing in opened:
            thing.close()


# ---------------------------------------------------------------------------------- FinOps
def test_finops_counts_returned_attempts_as_automatic_rework() -> None:
    engine, run = start(["TODO a", "b"])
    approve(engine, run)
    stats = analyse_run(run.audit.records())
    assert stats is not None
    outcome = stats.stations["draft"].outcome
    assert outcome.attempts == 2
    assert outcome.auto_rework_usd == outcome.rework_usd  # simulated calls cost what they cost
