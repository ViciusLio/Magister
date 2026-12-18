"""Narration of every audit record type, in English and Italian, and the rule that free text
(notes, errors, reasons) is told only to readers allowed to see payloads."""

# ruff: noqa: E501  (the table of cases keeps one record per line)

from __future__ import annotations

from typing import Any

import pytest

from magister import LineDef
from magister.audit import AuditRecord
from magister.server.models import RunSummary
from magister.server.story import (
    TEMPLATES,
    build_story,
    money,
    narrate,
    narrate_all,
    steps,
    stopped_by,
    stopped_kind,
    tokens,
)

LINE = LineDef.from_yaml(
    """
name: toy
version: 1
budget_usd: 1.0
stations:
  - {id: draft, kind: agent, handler: draft}
  - {id: review, kind: gate, reviews: [draft], on_reject: draft, max_retries: 2}
  - {id: publish, kind: tool, handler: publish, inputs: [draft], side_effect: write}
"""
)


def rec(seq: int, type_: str, actor: str = "magister", **data: Any) -> AuditRecord:
    return AuditRecord(
        seq=seq,
        ts=f"2026-12-17T10:00:{seq:02d}+00:00",
        run_id="toy-1",
        type=type_,
        actor=actor,
        data=data,
        simulated=False,
        prev_hash="0" * 64,
        hash=f"{seq:064x}",
        mac="",
    )


def text(record: AuditRecord, lang: str = "en", detail: bool = True) -> str:
    return narrate(record, lang=lang, detail=detail).text


# One case per record type the engine writes (and the ones PR #18 adds), with the words the
# English sentence must contain. Free text marked SECRET must disappear without detail.
CASES: list[tuple[AuditRecord, list[str], str]] = [
    (rec(0, "run.started", "marco", line="toy", budget_usd=1.0), ["marco started", "toy", "$1.00"], "human"),
    (rec(1, "station.started", "agent:draft", station="draft", kind="agent", side_effect="read", attempt=1), ["Agent `draft` started"], "ai"),
    (rec(2, "station.started", "tool:publish", station="publish", kind="tool", side_effect="write", attempt=2), ["Tool `publish` started, attempt 2 (it writes)"], "system"),
    (rec(3, "llm.call", "agent:draft", station="draft", provider="groq", model="llama", tokens_in=1000, tokens_out=200, cost_usd=0.003), ["Agent `draft` called model llama (groq)", "1.2k tokens", "$0.003"], "ai"),
    (rec(4, "llm.call_failed", "agent:draft", station="draft", provider="groq", error_type="Timeout", error="SECRET", charged_usd=0.01), ["failed (Timeout)", "$0.01"], "bad"),
    (rec(5, "artifact.proposed", "agent:draft", artifact="draft.text.v1", ai_generated=True), ["draft.text.v1 proposed for review (AI-generated)"], "ai"),
    (rec(6, "artifact.released", "tool:publish", artifact="publish.out.v1", ai_generated=False), ["publish.out.v1 released without review"], "info"),
    (rec(7, "station.finished", "agent:draft", station="draft", artifacts=["a", "b"]), ["`draft` finished: 2 artifact(s)"], "ok"),
    (rec(8, "gate.requested", gate="review", request="toy-1:gate:1", artifacts=["draft.text.v1"]), ["Gate `review` is waiting for a validator (1 artifact(s)"], "warn"),
    (rec(9, "gate.decided", "vera", gate="review", decision="approve", note="SECRET"), ["vera approved at gate `review`"], "ok"),
    (rec(10, "gate.decided", "vera", gate="review", decision="reject", note="SECRET"), ["vera rejected at gate `review`", "retry 1/"], "bad"),
    (rec(11, "gate.decided", "hugo", gate="review", decision="edit", note="SECRET"), ["hugo edited the work at gate `review`", "returns to the gate"], "human"),
    (rec(12, "artifact.edited", "hugo", artifact="draft.text.v2", replaces="draft.text.v1"), ["hugo edited draft.text.v1", "second validator"], "human"),
    (rec(13, "gate.decision_denied", "marco", gate="review", reason="SECRET", repeats_not_recorded=3), ["Refused: marco may not decide at `review`", "3 more identical"], "warn"),
    (rec(14, "gate.violation", station="review", detail="SECRET"), ["Gate check failed at `review`", "the run stops"], "bad"),
    (rec(15, "station.failed", "agent:publish", station="publish", error_type="ValueError", error="SECRET"), ["`publish` failed (ValueError)"], "bad"),
    (rec(16, "andon.pulled", "system:magister", scope="run", automatic=True, reason="budget_exceeded", spent_usd=0.1, budget_usd=0.05), ["Andon pulled automatically: budget (spent $0.10 of $0.05)"], "bad"),
    (rec(17, "andon.pulled", "system:magister", scope="run", automatic=True, reason="provider_budget_exceeded", provider="groq"), ["Andon pulled automatically: the provider's spend cap"], "bad"),
    (rec(18, "andon.pulled", "marco", scope="global", automatic=False, reason="SECRET"), ["marco pulled the Andon for every run"], "bad"),
    (rec(19, "andon.released", "marco", reason="SECRET", extra_budget_usd=0.05, budget_usd=0.1), ["marco released the Andon, adding $0.05 of budget"], "ok"),
    (rec(20, "andon.denied", "vera", action="pull_andon", scope="run", reason="role", repeats_not_recorded=0), ["Refused: vera may not pull the Andon"], "warn"),
    (rec(21, "run.halted", reason="SECRET"), ["The line stopped"], "bad"),
    (rec(22, "run.completed", status="completed", reason="all stations done", cost_usd=0.0123), ["Run completed. Total cost $0.0123"], "ok"),
    (rec(23, "run.ended", status="rejected", reason="SECRET", cost_usd=0.02), ["Run ended: rejected", "Total cost $0.02"], "bad"),
    (rec(24, "line.tampered", expected="abc"), ["line definition changed"], "bad"),
    (rec(25, "run.start_denied", "vera", reason="SECRET", line="toy_live", real_model=True), ["Refused: vera may not start toy_live"], "warn"),
    (rec(26, "gate.decision_denied", "marco", coalesced="role does not allow", repeats_not_recorded=4), ["4 more identical refusal(s) by marco"], "warn"),
    (rec(27, "run.restored", "magister"), ["restored after a server restart"], "system"),
    (rec(28, "station.interrupted", station="draft"), ["`draft` was interrupted by a server restart"], "warn"),
    (rec(29, "demo.started", "magister", tokens_shown=True, personas=["anna"]), ["DEMO mode (not for real use)", "shows the demo people's tokens"], "warn"),
    (rec(30, "something.new", "bot"), ["something.new by bot"], "system"),
]  # fmt: skip


@pytest.mark.parametrize("record,words,tone", CASES, ids=lambda c: getattr(c, "type", None))
def test_each_record_type_is_narrated(record: AuditRecord, words: list[str], tone: str) -> None:
    told = narrate(record, lang="en", detail=True)
    for word in words:
        assert word in told.text, (word, told.text)
    assert told.tone == tone
    assert told.seq == record.seq and told.type == record.type
    if "SECRET" in str(record.data):
        assert "SECRET" in told.text  # people with a role read the free text
        hidden = text(record, detail=False)
        assert "SECRET" not in hidden
        assert hidden  # still a sentence


@pytest.mark.parametrize("record,words,tone", CASES, ids=lambda c: getattr(c, "type", None))
def test_each_record_type_is_narrated_in_italian(
    record: AuditRecord, words: list[str], tone: str
) -> None:
    it, en = text(record, "it"), text(record, "en")
    assert (it and it != en) or record.type == "something.new"
    assert "{" not in it and "}" not in it  # every placeholder filled
    assert narrate(record, lang="it").tone == tone


def test_unknown_language_falls_back_to_english() -> None:
    assert text(CASES[0][0], "fr") == text(CASES[0][0], "en")


def test_templates_have_the_same_keys_and_placeholders() -> None:
    import re

    assert set(TEMPLATES["en"]) == set(TEMPLATES["it"])
    for key, value in TEMPLATES["en"].items():
        assert set(re.findall(r"\{\w+\}", value)) == set(
            re.findall(r"\{\w+\}", TEMPLATES["it"][key])
        ), key


def test_long_free_text_is_clipped_and_whitespace_collapsed() -> None:
    told = text(rec(1, "gate.decided", "vera", gate="review", decision="approve", note="a\n" * 400))
    assert "\n" not in told and len(told) < 400 and "…" in told


def test_hostile_text_is_kept_verbatim_as_text() -> None:
    hostile = '<img src=x onerror="alert(1)">'
    told = text(rec(1, "gate.decided", "vera", gate="review", decision="approve", note=hostile))
    assert hostile in told  # escaping is the renderer's job (textContent, html.escape)


def test_odd_record_contents_never_raise() -> None:
    for data in ({"station": 3}, {"tokens_in": "many"}, {"artifacts": "x"}, {"cost_usd": True}):
        for type_ in ("llm.call", "station.finished", "gate.requested", "station.started"):
            assert narrate(rec(1, type_, **data)).text


def test_retry_counts_and_the_last_rejection() -> None:
    records = [
        rec(i, "gate.decided", "vera", gate="review", decision="reject", note="n") for i in range(3)
    ]
    told = narrate_all(records, line=LINE, lang="en")
    assert "retry 1/2" in told[0].text and "retry 2/2" in told[1].text
    assert "no retries left" in told[2].text


def test_money_and_tokens() -> None:
    assert money(0.003) == "$0.003" and money(1) == "$1.00" and money(0.12345) == "$0.1235"
    assert money(0.5, "it") == "$0,50"
    assert tokens(999) == "999" and tokens(1234) == "1.2k" and tokens(2000) == "2k"
    assert tokens(1234, "it") == "1,2k"


def _summary(status: str, **extra: Any) -> RunSummary:
    return RunSummary.model_validate(
        {
            "id": "toy-1",
            "line": "toy",
            "line_title": "Toy",
            "live": True,
            "status": status,
            "simulated": False,
            "model_simulated": True,
            "people_simulated": False,
            "provenance_declared": True,
            "model_provider": None,
            "model_name": None,
            "triggered_by": "marco",
            "started_at": "2026-12-17T10:00:00+00:00",
            "cost_usd": 0.0,
            "budget_usd": 1.0,
            "andon": None,
            "pending_gate": None,
            "end_reason": None,
            **extra,
        }
    )


def test_story_without_the_line_rebuilds_stations_from_the_records() -> None:
    records = [
        rec(0, "run.started", "marco", line="toy", budget_usd=1.0),
        rec(1, "station.started", station="draft", kind="agent", side_effect="read", attempt=1),
        rec(2, "station.finished", station="draft", artifacts=["d1"]),
        rec(3, "gate.requested", gate="review", request="r1", artifacts=["d1"]),
    ]
    story = build_story(_summary("awaiting_gate"), records, line=None)
    assert story.stations_from == "audit"
    assert [(s.id, s.kind, s.state) for s in story.stations] == [
        ("draft", "agent", "done"),
        ("review", "gate", "waiting"),
    ]
    assert story.current == "review" and story.waiting_since == records[3].ts


def test_story_of_a_failed_check_and_its_stopper() -> None:
    records = [
        rec(0, "run.started", "marco", line="toy", budget_usd=1.0),
        rec(1, "station.started", station="draft", kind="agent", side_effect="read", attempt=1),
        rec(2, "station.finished", station="draft", artifacts=["d1"]),
        rec(3, "gate.requested", gate="review", request="r1", artifacts=["d1"]),
        rec(4, "gate.decided", "vera", gate="review", request="r1", decision="approve", note="ok"),
        rec(5, "station.started", station="publish", kind="tool", side_effect="write", attempt=1),
        rec(6, "station.failed", station="publish", error_type="ValueError", error="mismatch"),
        rec(7, "run.ended", status="failed", reason="station 'publish' failed", cost_usd=0.0),
    ]
    story = build_story(_summary("failed"), records, line=LINE)
    states = {s.id: s.state for s in story.stations}
    assert states == {"draft": "done", "review": "approved", "publish": "failed"}
    assert story.current == "publish"
    assert stopped_kind(story) == "check"
    assert "mismatch" in (stopped_by(story) or "")
    assert steps(story) == ["draft:ok", "review:approve", "publish:failed"]


def test_story_without_detail_hides_notes_in_gate_history() -> None:
    records = [
        rec(0, "gate.requested", gate="review", request="r1", artifacts=["d1"]),
        rec(1, "gate.decided", "vera", gate="review", request="r1", decision="reject", note="SECRET"),
    ]  # fmt: skip
    story = build_story(_summary("running"), records, line=LINE, detail=False)
    assert story.gates[0].rounds[0].note is None
    assert "SECRET" not in story.model_dump_json()
