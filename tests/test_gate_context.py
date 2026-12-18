"""ADR 0009: a decision can bind other artifacts the person had on screen
(`seen_context_sha256`); anything that is not current, readable and unchanged is refused before
anything changes, and decisions without it are recorded exactly as before."""

from __future__ import annotations

from typing import Any

import pytest

from magister import (
    ArtifactIntegrityError,
    Decision,
    Engine,
    LineDef,
    MagisterError,
    RunStatus,
    SimClock,
    SimulatedLLM,
    StationContext,
)

from .conftest import ALICE, BOB

LINE = """
name: ctx
version: 1
budget_usd: 1.0
stations:
  - {id: fetch, kind: tool, handler: fetch, side_effect: read}
  - {id: draft, kind: agent, handler: draft, inputs: [fetch]}
  - {id: review, kind: gate, reviews: [draft], on_reject: draft, max_retries: 2}
  - {id: send, kind: tool, handler: send, inputs: [fetch, draft], side_effect: external}
"""


def fetch(ctx: StationContext) -> dict[str, Any]:
    return {"rows": {"n": 3}}


def draft(ctx: StationContext) -> dict[str, Any]:
    return {"text": ctx.llm.complete(system="s", prompt="p").text}


def send(ctx: StationContext) -> dict[str, Any]:
    return {"sent": ctx.inputs["draft"]["text"]}


def start() -> tuple[Engine, Any]:
    llm = SimulatedLLM({"draft": ["one", "two", "three"]})
    engine = Engine({"fetch": fetch, "draft": draft, "send": send}, llm=llm, clock=SimClock())
    run = engine.start(LineDef.from_yaml(LINE), triggered_by=BOB)
    assert run.status is RunStatus.AWAITING_GATE
    return engine, run


def decided(run: Any) -> list[Any]:
    return [r for r in run.audit.records() if r.type == "gate.decided"]


def test_context_hashes_are_checked_and_recorded() -> None:
    engine, run = start()
    rows = run.artifacts.get("fetch.rows.v1")
    request = run.pending_gate
    engine.decide(
        run,
        request.id,
        principal=ALICE,
        decision=Decision.APPROVE,
        seen_sha256=request.content_sha256,
        seen_context_sha256={rows.id: rows.content_hash},
    )
    assert run.status is RunStatus.COMPLETED
    assert decided(run)[0].data["seen_context_sha256"] == {rows.id: rows.content_hash}
    run.audit.verify()


def test_a_decision_without_context_is_recorded_as_before() -> None:
    engine, run = start()
    request = run.pending_gate
    engine.decide(run, request.id, principal=ALICE, decision="approve")
    assert set(decided(run)[0].data) == {
        "gate",
        "request",
        "decision",
        "artifacts",
        "content_sha256",
        "resulting",
        "note",
    }
    engine2, run2 = start()
    engine2.decide(
        run2, run2.pending_gate.id, principal=ALICE, decision="approve", seen_context_sha256={}
    )
    assert "seen_context_sha256" not in decided(run2)[0].data  # empty means none


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        ({"fetch.rows.v1": "0" * 64}, "changed since"),
        ({"nope.v1": "0" * 64}, "no artifact"),
        ({"draft.text.v1": "0" * 64}, "under review"),
    ],
)
def test_wrong_context_is_refused_and_nothing_changes(bad: dict[str, str], message: str) -> None:
    engine, run = start()
    before = len(run.audit.records())
    request = run.pending_gate
    with pytest.raises(MagisterError, match=message):
        engine.decide(run, request.id, principal=ALICE, decision="approve", seen_context_sha256=bad)
    assert run.pending_gate is request and run.status is RunStatus.AWAITING_GATE
    assert len(run.audit.records()) == before
    assert run.artifacts.get("draft.text.v1").status.value == "proposed"


def test_rejected_or_superseded_artifacts_cannot_be_claimed_as_seen() -> None:
    engine, run = start()
    first = run.artifacts.get("draft.text.v1")
    engine.decide(run, run.pending_gate.id, principal=ALICE, decision="reject", note="redo")
    assert run.status is RunStatus.AWAITING_GATE  # draft v2 under review now
    with pytest.raises(MagisterError, match="not a current, readable artifact"):
        engine.decide(
            run,
            run.pending_gate.id,
            principal=ALICE,
            decision="approve",
            seen_context_sha256={first.id: first.content_hash},
        )


def test_an_altered_context_artifact_is_an_integrity_error() -> None:
    engine, run = start()
    rows = run.artifacts.get("fetch.rows.v1")
    digest = rows.content_hash
    rows._json = '{"n":4}'  # tampering in memory
    with pytest.raises(ArtifactIntegrityError):
        engine.decide(
            run,
            run.pending_gate.id,
            principal=ALICE,
            decision="approve",
            seen_context_sha256={rows.id: digest},
        )
    assert run.status is RunStatus.AWAITING_GATE
