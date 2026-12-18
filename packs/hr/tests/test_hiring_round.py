"""The hiring round end to end: the personas' stories and the structural guarantees."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from magister import (
    Decision,
    PermissionDenied,
    Run,
    RunStatus,
    SimulatedLLM,
    StationKind,
    verify_records,
)
from magister.line import AI_KINDS, SideEffect

from magister_hr import generator
from magister_hr.demo import Result, load_hiring_line, main, run_demo
from magister_hr.personas import HIRING_MANAGER, HR_REVIEWER, PERSONAS, Careful, Verdict
from magister_hr.schemas import Lang
from magister_hr.script import build_script

ROUND = generator.ROUND_ID
FORBIDDEN_KEYS = {"rank", "ranking", "score", "scores", "rating", "recommendation", "reject"}


def _keys(obj: Any) -> set[str]:
    if isinstance(obj, dict):
        return set(obj) | {k for v in obj.values() for k in _keys(v)}
    if isinstance(obj, list):
        return {k for v in obj for k in _keys(v)}
    return set()


def _failed(run: Run) -> list[dict[str, Any]]:
    return [r.data for r in run.audit.records() if r.type == "station.failed"]


_OPEN: list[Result] = []


@pytest.fixture(autouse=True)
def _close_stores() -> Iterator[None]:
    yield
    while _OPEN:
        _OPEN.pop().close()


def _demo(persona: str, root: Path, **kw: Any) -> Result:
    res = run_demo(persona, root, **kw)
    _OPEN.append(res)
    return res


@pytest.mark.parametrize("lang", ["en", "it"])
def test_careful_round_publishes_a_human_decision_and_a_clean_kit(
    tmp_path: Path, lang: Lang
) -> None:
    res = _demo("careful", tmp_path, lang=lang)
    assert res.run.status is RunStatus.COMPLETED
    record = json.loads((tmp_path / "outbox" / f"{ROUND}.decision.json").read_text("utf-8"))
    assert [c["id"] for c in record["approved_criteria"]] == ["C1", "C2", "C3", "C4"]
    shortlisted = {d["candidate_id"] for d in record["decision"]["shortlisted"]}
    data = generator.build(lang, 7)
    full = {cid for cid, f in data.truth.items() if all(f[c] for c in ("C1", "C2", "C3", "C4"))}
    assert shortlisted == full and len(full) == 3
    assert record["synthetic_data"] is True
    assert record["format"] == "magister-hr/decision-record/v1"
    questions = record["interview_kit"]["questions"]
    assert {q["criterion_id"] for q in questions} == {"C1", "C2", "C3", "C4"}
    kit = (tmp_path / "outbox" / f"{ROUND}.interview-kit.md").read_text("utf-8")
    assert "origin" not in kit.lower() and "madre" not in kit.lower()
    assert kit.startswith("<!-- format: magister-hr/interview-kit/v1 -->")
    assert not FORBIDDEN_KEYS & _keys(record)


def test_careful_decisions_are_four_eyes_and_bound_to_what_was_seen(tmp_path: Path) -> None:
    res = _demo("careful", tmp_path)
    records = res.run.audit.records()
    verify_records(records)
    decided = [r for r in records if r.type == "gate.decided"]
    assert [(r.data["gate"], r.data["decision"], r.actor) for r in decided] == [
        ("gate_criteria", "reject", HR_REVIEWER.id),
        ("gate_criteria", "approve", HR_REVIEWER.id),
        ("gate_shortlist", "edit", HIRING_MANAGER.id),
        ("gate_shortlist", "approve", HR_REVIEWER.id),
        ("gate_kit", "reject", HIRING_MANAGER.id),
        ("gate_kit", "approve", HIRING_MANAGER.id),
    ]
    assert all("seen_context_sha256" in r.data for r in decided)
    edited = [r for r in records if r.type == "artifact.edited"]
    assert len(edited) == 1 and edited[0].actor == HIRING_MANAGER.id
    # the schema refused the model's ranking; the repair call is in the audit
    repairs = [r for r in records if r.type == "llm.call" and r.data.get("purpose")]
    assert [(r.data["station"], r.data["purpose"]) for r in repairs] == [
        ("evidence", "json_repair")
    ]


def test_rubberstamp_cannot_shortlist_rank_or_reject_anyone(tmp_path: Path) -> None:
    res = _demo("rubberstamp", tmp_path)
    run = res.run
    assert run.status is RunStatus.FAILED
    assert not (tmp_path / "outbox").exists()
    (failure,) = _failed(run)
    assert failure["station"] == "shortlist"
    assert "nobody filled in the shortlist form" in failure["error"]
    for station in ("shortlist", "interview_kit", "publish"):
        assert run.artifacts.current(station) == []
    for station in [s.id for s in run.line.stations if s.kind is not StationKind.GATE]:
        for artifact in run.artifacts.current(station):
            assert not FORBIDDEN_KEYS & _keys(artifact.payload), station
    verify_records(run.audit.records())


def test_rubberstamp_lets_a_not_job_related_criterion_through(tmp_path: Path) -> None:
    """The honest limit: only a person reading C5 can tell it is not needed for the job."""
    res = _demo("rubberstamp", tmp_path)
    lock = res.run.artifacts.current("criteria_lock")[0].payload
    assert "C5" in [c["id"] for c in lock["criteria"]]


def test_the_editor_cannot_approve_their_own_shortlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class SoloManager(Careful):
        def review(self, run: Run) -> Verdict | None:
            verdict = super().review(run)
            assert verdict is not None
            gate = run.pending_gate.gate_id if run.pending_gate else None
            if verdict.principal == HR_REVIEWER and gate == "gate_shortlist":
                return Verdict(HIRING_MANAGER, Decision.APPROVE, "mine", "own edit")
            return verdict

    monkeypatch.setitem(PERSONAS, "careful", SoloManager)
    with pytest.raises(PermissionDenied, match="cannot approve their own edit"):
        run_demo("careful", tmp_path)


def test_evidence_feeds_no_side_effect() -> None:
    """Evidence is advisory: it is not an ancestor of any write step, and every AI station
    that is an ancestor of publish is reviewed by an earlier gate."""
    line = load_hiring_line()
    publish = line.station("publish")
    assert publish.side_effect is SideEffect.WRITE
    ancestors = line._ancestors("publish")
    assert "evidence" not in ancestors and "fairness_check" not in ancestors
    for sid in ancestors:
        if line.station(sid).kind in AI_KINDS:
            gate = line.reviewing_gate(sid)
            assert gate is not None and line.index_of(gate.id) < line.index_of("publish")
    assert line.reviewing_gate("evidence") is None


def _script_with(lang: Lang, **override: list[Any]) -> SimulatedLLM:
    script = dict(build_script(generator.build(lang, 7)))
    script.update(override)
    return SimulatedLLM(script)


def _jd(criteria: list[dict[str, str]], flags: list[dict[str, str]] | None = None) -> str:
    body = {"job_description": "A data engineer.", "criteria": criteria, "flags": flags or []}
    return "```json\n" + json.dumps(body) + "\n```"


C1 = {"id": "C1", "name": "Python", "description": "Python pipelines.", "why_necessary": "Job."}


@pytest.mark.parametrize(
    "criterion",
    [
        {**C1, "id": "C2", "name": "Native English speaker"},
        {**C1, "id": "C2", "name": "Inglese madrelingua"},
        {**C1, "id": "C2", "description": "Young and dynamic."},
        {**C1, "id": "C2", "why_necessary": "Bella presenza per i clienti."},
    ],
)
def test_criteria_lock_refuses_protected_traits_even_when_approved(
    tmp_path: Path, criterion: dict[str, str]
) -> None:
    llm = _script_with("en", job_description=[_jd([C1, criterion])])
    res = _demo("rubberstamp", tmp_path, llm=llm)
    (failure,) = _failed(res.run)
    assert failure["station"] == "criteria_lock"
    assert "protected traits or proxies" in failure["error"]
    assert res.run.artifacts.current("evidence") == []


def test_criteria_lock_refuses_criteria_still_flagged(tmp_path: Path) -> None:
    flag = {"criterion_id": "C1", "concern": "Could exclude career changers."}
    llm = _script_with("en", job_description=[_jd([C1], [flag])])
    res = _demo("rubberstamp", tmp_path, llm=llm)
    (failure,) = _failed(res.run)
    assert failure["station"] == "criteria_lock" and "still flagged" in failure["error"]


def test_evidence_citing_a_rejected_criterion_stops_the_line(tmp_path: Path) -> None:
    """The careful reviewer removed C5. A model that still quotes evidence for C5 is stopped
    by the deterministic fairness check before any person sees it."""
    data = generator.build("en", 7)
    script = build_script(data)
    with_c5 = script["evidence"][1][0].answer  # type: ignore[index,union-attr]
    llm = _script_with("en", evidence=[with_c5])
    res = _demo("careful", tmp_path, llm=llm)
    (failure,) = _failed(res.run)
    assert failure["station"] == "fairness_check"
    assert "criteria not approved: ['C5']" in failure["error"]
    assert res.run.status is RunStatus.FAILED
    assert res.run.artifacts.current("shortlist_form") == []


def test_invented_quotes_stop_the_line(tmp_path: Path) -> None:
    data = generator.build("en", 7)
    first = sorted(data.truth)[0]
    candidates = [
        {
            "candidate_id": cid,
            "items": [
                {
                    "criterion_id": c,
                    "found": True,
                    "quotes": ["Ten years leading data teams" if cid == first else "Python"],
                }
                for c in ("C1", "C2", "C3", "C4")
            ],
        }
        for cid in sorted(data.truth)
    ]
    answer = "```json\n" + json.dumps({"candidates": candidates}) + "\n```"
    res = _demo("careful", tmp_path, llm=_script_with("en", evidence=[answer]))
    (failure,) = _failed(res.run)
    assert failure["station"] == "fairness_check"
    assert f"{first}/C1: a quote is not in the profile" in failure["error"]


def test_the_models_candidate_order_is_discarded(tmp_path: Path) -> None:
    data = generator.build("en", 7)
    clean = build_script(data)["evidence"][1][1].answer  # type: ignore[index,union-attr]
    body = json.loads(clean.split("```json\n", 1)[1].rsplit("```", 1)[0])
    body["candidates"].reverse()
    answer = "```json\n" + json.dumps(body) + "\n```"
    res = _demo("careful", tmp_path, llm=_script_with("en", evidence=[answer]))
    assert res.run.status is RunStatus.COMPLETED
    evidence = res.run.artifacts.current("evidence")[0].payload
    ids = [c["candidate_id"] for c in evidence["candidates"]]
    assert ids == sorted(ids)


def test_a_protected_question_is_refused_at_publish_whoever_approved_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class ApprovesKit(Careful):
        def review(self, run: Run) -> Verdict | None:
            assert run.pending_gate is not None
            if run.pending_gate.gate_id == "gate_kit":
                return Verdict(HIRING_MANAGER, Decision.APPROVE, "ok", "did not read")
            return super().review(run)

    monkeypatch.setitem(PERSONAS, "careful", ApprovesKit)
    res = _demo("careful", tmp_path)
    (failure,) = _failed(res.run)
    assert failure["station"] == "publish"
    assert "the interview questions mention protected traits" in failure["error"]
    assert not (tmp_path / "outbox").exists() or not any((tmp_path / "outbox").iterdir())


@pytest.mark.parametrize("seed", [1, 2, 3, 42])
@pytest.mark.parametrize("lang", ["en", "it"])
def test_the_story_holds_for_other_seeds(tmp_path: Path, seed: int, lang: Lang) -> None:
    assert _demo("careful", tmp_path / "c", lang=lang, seed=seed).run.status is (
        RunStatus.COMPLETED
    )
    assert _demo("rubberstamp", tmp_path / "r", lang=lang, seed=seed).run.status is (
        RunStatus.FAILED
    )


def test_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--workdir", str(tmp_path / "c")]) == 0
    out = capsys.readouterr().out
    assert "NOT a compliant product" in out and "completed" in out
    assert main(["--persona", "rubberstamp", "--workdir", str(tmp_path / "r")]) == 1
    assert "Nothing published" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["--provider", "x"])
    with pytest.raises(SystemExit):
        main(["--live"])
    with pytest.raises(SystemExit):
        main(["--live", "--provider", "x", "--budget-usd", "nan"])


def test_publish_never_overwrites(tmp_path: Path) -> None:
    (tmp_path / "outbox").mkdir()
    (tmp_path / "outbox" / f"{ROUND}.decision.json").write_text("earlier", encoding="utf-8")
    res = _demo("careful", tmp_path)
    (failure,) = _failed(res.run)
    assert failure["station"] == "publish" and "already in the outbox" in failure["error"]
    assert (tmp_path / "outbox" / f"{ROUND}.decision.json").read_text("utf-8") == "earlier"
