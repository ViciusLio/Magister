"""The spec line end to end, offline: the stories, the gates, and the defences in `publish`
that do not depend on the people at the gates."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from magister import (
    Decision,
    Engine,
    LineDef,
    LineDefinitionError,
    PermissionDenied,
    Principal,
    Role,
    Run,
    RunStatus,
    SimClock,
    SimulatedLLM,
    verify_records,
)

from magister_spec import demo
from magister_spec.demo import copy_sample, line_definition, run_demo
from magister_spec.handlers import Workspace, make_handlers
from magister_spec.personas import (
    EVERYONE,
    PRODUCT_OWNER,
    SECOND_REVIEWER,
    STARTER,
    Careful,
    seen,
    shown_context,
)
from magister_spec.stories import STORIES


def quiet(_: str) -> None:
    pass


# ------------------------------------------------------------------ the line itself
def test_the_line_loads_with_four_gates() -> None:
    line = line_definition()
    gates = [s.id for s in line.stations if s.kind.value == "gate"]
    assert gates == ["gate_clarify", "gate_requirements", "gate_criteria", "gate_spec"]
    assert line.station("publish").side_effect.value == "write"
    assert all(s.side_effect.value == "read" for s in line.stations if s.id != "publish")


def test_the_engine_refuses_the_line_without_a_gate_between_spec_and_acceptance() -> None:
    """Why the line has four gates: acceptance cannot read a spec nobody approved."""
    data = line_definition().model_dump(mode="json")
    data["stations"] = [s for s in data["stations"] if s["id"] != "gate_requirements"]
    for s in data["stations"]:
        if s["id"] == "gate_criteria":
            s["reviews"] = ["spec", "acceptance"]  # one gate over spec and criteria
    with pytest.raises(LineDefinitionError, match="before gate"):
        LineDef.from_dict(data)


# ------------------------------------------------------------------ the stories
@pytest.mark.parametrize("sample", sorted(STORIES))
def test_careful_people_publish_a_complete_spec(tmp_path: Path, sample: str) -> None:
    res = run_demo("careful", tmp_path, sample=sample, out=quiet)
    assert res.run.status is RunStatus.COMPLETED, res.run.end_reason
    assert res.audit_ok and res.published
    doc = json.loads((res.workspace.outbox / f"{sample}.spec.json").read_text("utf-8"))
    assert doc["format"] == "magister-spec/spec@1"  # versioned: part of the approved hash
    assert all(r["acceptance_criteria"] for r in doc["requirements"])  # R4 was added
    assert all(q["resolution"] != "open" for q in doc["clarifications"])
    md = (res.workspace.outbox / f"{sample}.spec.md").read_text("utf-8")
    assert md.startswith(f"# {sample}: ")
    decided = [r for r in res.records if r.type == "gate.decided"]
    edits = [r for r in decided if r.data["decision"] == "edit"]
    assert [r.actor for r in edits] == [PRODUCT_OWNER.id]
    approved_edit = decided[decided.index(edits[0]) + 1]
    assert approved_edit.actor == SECOND_REVIEWER.id  # four eyes on the owner's answers
    assert [r.data["gate"] for r in decided if r.data["decision"] == "reject"] == ["gate_criteria"]
    assert all("seen_context_sha256" in r.data for r in decided)


def test_the_rubber_stamp_cannot_publish_an_incomplete_spec(tmp_path: Path) -> None:
    res = run_demo("rubberstamp", tmp_path, out=quiet)
    assert res.run.status is RunStatus.FAILED
    assert not res.published and not res.workspace.outbox.exists()
    assert res.audit_ok
    decided = [r for r in res.records if r.type == "gate.decided"]
    assert {r.data["decision"] for r in decided} == {"approve"} and len(decided) == 4
    report = next(a for a in res.run.artifacts.all() if a.station_id == "consistency").payload
    assert {p["code"] for p in report["problems"]} == {
        "open_question",
        "uncovered_requirement",
        "open_marker",
    }
    failed = [r.data for r in res.records if r.type == "station.failed"]
    assert failed[0]["station"] == "publish"
    assert "open question" in failed[0]["error"] and "open marker" in failed[0]["error"]


def test_the_spec_depends_on_what_the_owner_answered(tmp_path: Path) -> None:
    """The simulated model gives the full spec only if the owner's answers reached it."""
    careful = run_demo("careful", tmp_path / "a", out=quiet)
    stamped = run_demo("rubberstamp", tmp_path / "b", out=quiet)

    def r2(res: demo.Result) -> str:
        spec = next(a for a in res.run.artifacts.all() if a.station_id == "spec").payload
        return str(spec["requirements"][1]["text"])

    assert "36 months" in r2(careful) and "TODO" in r2(stamped)


def test_main_exit_codes_and_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert demo.main(["--workdir", str(tmp_path / "c")]) == 0
    out = capsys.readouterr().out
    assert "published" in out and "SHOP-311.spec.md" in out and "verified" in out
    assert demo.main(["--persona", "rubberstamp", "--workdir", str(tmp_path / "r")]) == 1
    out = capsys.readouterr().out
    assert "published      nothing" in out and "What stopped it" in out
    assert demo.main(["--sample", "CRM-58", "--workdir", str(tmp_path / "i")]) == 0


@pytest.mark.parametrize(
    "argv",
    [
        ["--sample", "HR-12"],  # no script: needs --live
        ["--request", "x.md"],
        ["--provider", "p"],
        ["--live"],
        ["--persona", "nobody"],
        ["--live", "--provider", "p", "--budget-usd", "nan"],
    ],
)
def test_argument_errors(argv: list[str]) -> None:
    with pytest.raises(SystemExit):
        demo.main(argv)


def test_unscripted_requests_need_a_model(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="--live"):
        run_demo("careful", tmp_path, sample="HR-12", out=quiet)


# ------------------------------------------------------------------ manual driving
Decide = Callable[[Engine, Run], bool]  # returns False to stop driving


def start(tmp_path: Path, sample: str = "SHOP-311") -> tuple[Engine, Run, Workspace]:
    ws = Workspace(inbox=tmp_path / "inbox", outbox=tmp_path / "outbox")
    name = copy_sample(sample, ws.inbox)
    engine = Engine(
        make_handlers(ws),
        llm=SimulatedLLM(dict(STORIES[sample].script)),
        clock=SimClock(),
        people_simulated=True,
        directory={p.id: p for p in EVERYONE},
    )
    run = engine.start(line_definition(), triggered_by=STARTER, initial={"request_file": name})
    return engine, run, ws


def decide(
    engine: Engine,
    run: Run,
    who: Principal,
    decision: Decision,
    note: str = "",
    replacements: dict[str, Any] | None = None,
) -> None:
    assert run.pending_gate is not None
    engine.decide(
        run,
        run.pending_gate.id,
        principal=who,
        decision=decision,
        note=note,
        replacements=replacements,
        seen_sha256=seen(run),
        seen_context_sha256=shown_context(run),
    )


def drive_careful_until(engine: Engine, run: Run, gate: str) -> None:
    persona = Careful(STORIES["SHOP-311"].answers)
    while run.pending_gate is not None and run.pending_gate.gate_id != gate:
        v = persona.review(run)
        assert v is not None
        decide(engine, run, v.principal, v.decision, v.note, dict(v.replacements or {}) or None)


def pending(run: Run) -> tuple[str, Any]:
    assert run.pending_gate is not None
    (aid,) = run.pending_gate.artifact_ids
    return aid, run.artifacts.get(aid).payload


def test_the_owner_cannot_approve_their_own_answers(tmp_path: Path) -> None:
    engine, run, _ = start(tmp_path)
    aid, payload = pending(run)
    items = [{**i, "accept_assumption": True} for i in payload["items"]]
    decide(engine, run, PRODUCT_OWNER, Decision.EDIT, "all accepted",
           {aid: {**payload, "items": items}})  # fmt: skip
    with pytest.raises(PermissionDenied, match="own edit"):
        decide(engine, run, PRODUCT_OWNER, Decision.APPROVE)


def test_an_edited_report_cannot_unlock_publish(tmp_path: Path) -> None:
    """Rubber-stamped gates, then someone edits the failed report to say passed."""
    engine, run, ws = start(tmp_path)
    stamp = Principal.human("rita.rubberstamp", Role.VALIDATOR)
    for _ in range(3):
        decide(engine, run, stamp, Decision.APPROVE)
    aid, report = pending(run)
    assert report["passed"] is False
    decide(engine, run, PRODUCT_OWNER, Decision.EDIT, "looks fine",
           {aid: {**report, "passed": True, "problems": []}})  # fmt: skip
    decide(engine, run, stamp, Decision.APPROVE)
    assert run.status is RunStatus.FAILED
    assert not ws.outbox.exists()
    failed = [r.data for r in run.audit.records() if r.type == "station.failed"]
    assert "consistency checks failed" in failed[0]["error"]


def test_an_edited_document_is_refused(tmp_path: Path) -> None:
    engine, run, ws = start(tmp_path)
    drive_careful_until(engine, run, "gate_spec")
    aid, report = pending(run)
    assert report["passed"] is True
    doc = json.loads(json.dumps(report["document"]))
    doc["requirements"][0]["text"] = "Something nobody reviewed."
    decide(
        engine, run, PRODUCT_OWNER, Decision.EDIT, "small fix", {aid: {**report, "document": doc}}
    )
    decide(engine, run, SECOND_REVIEWER, Decision.APPROVE)
    assert run.status is RunStatus.FAILED and not ws.outbox.exists()
    failed = [r.data for r in run.audit.records() if r.type == "station.failed"]
    assert "differs from the one approved" in failed[0]["error"]


def test_a_changed_source_file_is_refused(tmp_path: Path) -> None:
    engine, run, ws = start(tmp_path)
    drive_careful_until(engine, run, "gate_spec")
    (ws.inbox / "SHOP-311.json").write_text('{"key": "SHOP-311"}', encoding="utf-8")
    decide(engine, run, PRODUCT_OWNER, Decision.APPROVE)
    failed = [r.data for r in run.audit.records() if r.type == "station.failed"]
    assert "changed since it was read" in failed[0]["error"]


def test_publish_never_overwrites(tmp_path: Path) -> None:
    engine, run, ws = start(tmp_path)
    drive_careful_until(engine, run, "gate_spec")
    ws.outbox.mkdir()
    (ws.outbox / "SHOP-311.spec.md").write_text("earlier", encoding="utf-8")
    decide(engine, run, PRODUCT_OWNER, Decision.APPROVE)
    assert run.status is RunStatus.FAILED
    assert (ws.outbox / "SHOP-311.spec.md").read_text(encoding="utf-8") == "earlier"
    assert not (ws.outbox / "SHOP-311.spec.json").exists()  # no half-published spec


def test_a_person_editing_requirements_is_checked_too(tmp_path: Path) -> None:
    """Edits at a gate go through the same checks: a duplicated id is reported."""
    engine, run, _ = start(tmp_path)
    drive_careful_until(engine, run, "gate_requirements")
    aid, spec = pending(run)
    reqs = [*spec["requirements"], {**spec["requirements"][0], "text": "Again."}]
    decide(
        engine, run, PRODUCT_OWNER, Decision.EDIT, "added", {aid: {**spec, "requirements": reqs}}
    )
    decide(engine, run, SECOND_REVIEWER, Decision.APPROVE)
    drive_careful_until(engine, run, "gate_spec")
    _, report = pending(run)
    assert "duplicate_requirement" in {p["code"] for p in report["problems"]}


def test_an_invalid_edit_fails_the_next_step(tmp_path: Path) -> None:
    engine, run, _ = start(tmp_path)
    aid, payload = pending(run)
    decide(engine, run, PRODUCT_OWNER, Decision.EDIT, "oops",
           {aid: {**payload, "items": "not a list"}})  # fmt: skip
    decide(engine, run, SECOND_REVIEWER, Decision.APPROVE)
    assert run.status is RunStatus.FAILED
    failed = [r.data for r in run.audit.records() if r.type == "station.failed"]
    assert failed[0]["station"] == "spec" and "clarifications is invalid" in failed[0]["error"]


def test_audit_chain_verifies(tmp_path: Path) -> None:
    res = run_demo("careful", tmp_path, out=quiet)
    assert verify_records(res.records, require_sealed=True) == res.audit_head
