"""The due diligence with the automatic evaluator (ADR 0027, decision 11).

The scripted chain end to end: the citation check sends the technical review back before the
person sees it, the person still rejects over the provision, the three reviewers run again with
a fresh check each, and the report is filed. Also the worst case, and the shipped line untouched.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from magister import (
    ArtifactStatus,
    Decision,
    Engine,
    Principal,
    Role,
    SimClock,
    verify_records,
)
from magister.budget import attempts_per_station, runs_per_station
from magister.engine import Run, RunStatus
from magister.llm import LLMAdapter, LLMResponse

from magister_dd import budget
from magister_dd.demo import load_dd_line, load_evaluated_line
from magister_dd.hosted import build_evaluated, vendor_due_diligence_evaluated


class Priced:
    """A BudgetAware adapter whose per-call bound depends only on its tier (as test_dd_line)."""

    provider = "fake"

    def __init__(self, tier: str | None) -> None:
        self.tier = tier

    def estimate_max_cost_usd(self, *, system: str, prompt: str) -> float:
        return 0.10 if self.tier == "large" else 0.005

    def remaining_budget_usd(self) -> float | None:
        return None

    def complete_bounded(self, **kw: Any) -> LLMResponse:
        raise AssertionError("no call in this test")

    def complete(self, **kw: Any) -> LLMResponse:
        raise AssertionError("no call in this test")

    def routed(self, *, model: str | None, max_tokens: int | None) -> LLMAdapter:
        return Priced(model)


BOB = Principal.human("bob", Role.MANAGER)
ALICE = Principal.human("alice", Role.VALIDATOR)
REVIEWERS = ("legal_review", "financial_review", "technical_review")


def _run(root: Path, run_id: str) -> tuple[Engine, Run]:
    bundle = build_evaluated(root)
    engine = Engine(dict(bundle.handlers), clock=SimClock(), simulated=True)
    run = engine.start(
        load_evaluated_line(),
        triggered_by=BOB,
        initial=bundle.initial,
        llm=bundle.llm,
        run_id=run_id,
    )
    return engine, run


def _status(run: Run) -> RunStatus:
    return run.status  # read through a call: mypy must not narrow it across engine calls


def _data(run: Run, type_: str) -> list[dict[str, Any]]:
    return [r.data for r in run.audit.records() if r.type == type_]


def _decide(engine: Engine, run: Run, decision: Decision, note: str = "") -> None:
    gate = run.pending_gate
    assert gate is not None
    engine.decide(
        run,
        gate.id,
        principal=ALICE,
        decision=decision,
        note=note,
        seen_sha256=gate.content_sha256,
        seen_evaluation_sha256=gate.evaluation_sha256 or None,
    )


def test_the_check_sends_the_technical_review_back_before_the_person_sees_it(
    tmp_path: Path,
) -> None:
    engine, run = _run(tmp_path / "w", "run-dd-evaluated")
    assert run.status is RunStatus.AWAITING_GATE
    gate = run.pending_gate
    assert gate is not None and gate.gate_id == "gate_reviews"
    returned = _data(run, "artifact.returned")
    assert [(r["station"], r["artifacts"]) for r in returned] == [
        ("technical_review", ["technical_review.review.v1", "technical_review.report.v1"])
    ]
    (fail,) = [r for r in _data(run, "evaluation.recorded") if r["outcome"] == "fail"]
    assert fail["station"] == "technical_review" and fail["failing"] == ["citation_page_missing"]
    ended = {r["station"]: r["reason"] for r in _data(run, "evaluation.ended")}
    assert ended == dict.fromkeys(REVIEWERS, "passed")
    # The person sees the reviews' last attempts, and every attempt and verdict to bind.
    assert sorted(gate.artifact_ids) == sorted(
        [f"{s}.{n}.v1" for s in ("legal_review", "financial_review") for n in ("report", "review")]
        + ["technical_review.report.v2", "technical_review.review.v2"]
    )
    assert [e["station"] for e in gate.evaluation] == list(REVIEWERS)
    technical = run.artifacts.get("technical_review.review.v2").payload
    t3 = [c for f in technical["findings"] if f["id"] == "T3" for c in f["citations"]]
    assert [c["page"] for c in t3] == [3]  # the second attempt cites the right page
    assert run.artifacts.get("technical_review.report.v2").payload["passed"] is True
    assert run.artifacts.get("technical_review.review.v1").status is ArtifactStatus.RETURNED

    # The check proves no claim: the person still catches the missing provision.
    _decide(engine, run, Decision.REJECT, "Financial review: say whether there is a provision.")
    assert run.status is RunStatus.AWAITING_GATE and run.pending_gate is not None
    assert run.pending_gate.gate_id == "gate_reviews"
    second = [r for r in _data(run, "evaluation.ended")][3:]
    assert {r["station"]: (r["reason"], r["attempts"]) for r in second} == dict.fromkeys(
        REVIEWERS, ("passed", 1)
    )
    _decide(engine, run, Decision.APPROVE)
    assert run.pending_gate is not None and run.pending_gate.gate_id == "gate_findings"
    assert run.pending_gate.evaluation == []  # cross_check is not evaluated
    _decide(engine, run, Decision.APPROVE)
    assert _status(run) is RunStatus.COMPLETED, run.end_reason
    verify_records(run.audit.records())


def test_the_evaluated_chain_is_reproducible(tmp_path: Path) -> None:
    _, one = _run(tmp_path / "a", "run-dd-ev")
    _, two = _run(tmp_path / "b", "run-dd-ev")
    assert [(r.type, r.actor, r.data) for r in one.audit.records()] == [
        (r.type, r.actor, r.data) for r in two.audit.records()
    ]


def test_each_reviewer_may_run_four_times_in_the_worst_case() -> None:
    line = load_evaluated_line()
    assert runs_per_station(line) == dict.fromkeys([*REVIEWERS, "cross_check"], 2)
    assert attempts_per_station(line) == {**dict.fromkeys(REVIEWERS, 4), "cross_check": 2}
    assert budget.max_model_calls(line, json_repairs=1) == 2 * (3 * 4 + 2)
    shipped = budget.worst_case(load_dd_line(), Priced(None), json_repairs=1)
    evaluated = budget.worst_case(line, Priced(None), json_repairs=1)
    # Prediction 3 of ADR 0027: the reviewers' share doubles, the total less than doubles.
    assert evaluated.total_usd == pytest.approx(2 * 2 * (0.10 + 0.10 + 0.005) * 2 + 2 * 2 * 0.005)
    assert shipped.total_usd < evaluated.total_usd < 2 * shipped.total_usd
    table = budget.station_bounds(line, Priced(None), json_repairs=1)
    assert table["legal_review"]["calls"] == 4 and table["cross_check"]["calls"] == 2


def test_the_shipped_line_is_untouched() -> None:
    assert all(s.evaluate is None for s in load_dd_line().stations)
    spec = vendor_due_diligence_evaluated()
    assert spec.simulated and spec.name == "vendor_due_diligence_evaluated"
    assert [s.id for s in spec.line.stations] == [s.id for s in load_dd_line().stations]
