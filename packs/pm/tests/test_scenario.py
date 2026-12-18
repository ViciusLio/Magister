"""The line end to end with the simulated model and the personas."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from magister import RunStatus, StationKind, When, verify_records
from magister.simulation import ScriptEntry

from magister_pm import sim
from magister_pm.generator import generate
from magister_pm.scenario import load_line, run_scenario


def audit_types(result_records: list[object]) -> list[str]:
    return [r.type for r in result_records]  # type: ignore[attr-defined]


def test_the_line_places_the_authoritative_check_after_the_first_gate() -> None:
    line = load_line()
    ids = [s.id for s in line.stations]
    assert ids.index("gate_report") < ids.index("grounding_check") < ids.index("gate_send")
    assert ids.index("gate_send") < ids.index("publish")
    publish = line.station("publish")
    assert publish.side_effect.value == "write"
    assert {s.id for s in line.stations if s.kind is StationKind.GATE} == {
        "gate_report",
        "gate_send",
    }


def test_careful_rejects_the_ungrounded_draft_and_publishes_the_revision(tmp_path: Path) -> None:
    r = run_scenario(tmp_path / "w", persona="careful")
    assert r.status is RunStatus.COMPLETED and r.exit_code == 0 and r.published
    decisions = [x.data["decision"] for x in r.records if x.type == "gate.decided"]
    assert decisions == ["reject", "approve", "approve"]
    note = next(x.data["note"] for x in r.records if x.type == "gate.decided")
    assert "not grounded" in note and "PORT-" in note
    assert r.audit_ok and r.exit_code == 0
    names = sorted(p.name for p in r.workspace.outbox.iterdir())
    assert names == [
        "weekly_status_2026-11-27.html",
        "weekly_status_2026-11-27.json",
        "weekly_status_2026-11-27.md",
    ]
    # the gate decisions are bound to what was shown, including the context of the write step
    last = [x.data for x in r.records if x.type == "gate.decided"][-1]
    assert last["seen_context_sha256"]


def test_rubberstamp_approves_everything_and_the_check_still_stops_the_line(tmp_path: Path) -> None:
    r = run_scenario(tmp_path / "w", persona="rubberstamp")
    assert r.status is RunStatus.FAILED and r.exit_code == 0 and not r.published
    assert [x.data["decision"] for x in r.records if x.type == "gate.decided"] == ["approve"]
    failed = [x.data for x in r.records if x.type == "station.failed"]
    assert failed[-1]["station"] == "grounding_check"
    assert "not grounded" in failed[-1]["error"]
    assert not (tmp_path / "w" / "outbox").exists() or not list(
        (tmp_path / "w" / "outbox").iterdir()
    )
    assert r.audit_ok


def test_absent_waits_and_never_auto_approves(tmp_path: Path) -> None:
    r = run_scenario(tmp_path / "w", persona="absent")
    assert r.status is RunStatus.AWAITING_GATE and r.exit_code == 0 and not r.published
    assert not [x for x in r.records if x.type == "gate.decided"]


def _good_script(inbox: Path) -> dict[str, list[ScriptEntry]]:
    return sim.build_script(inbox)


def test_an_ungrounded_executive_report_is_stopped_at_publish(tmp_path: Path) -> None:
    """Everything before gate_send is grounded; the executive text invents a number. The
    rubber stamp approves it, and publish (which recomputes the check) writes nothing."""
    probe = tmp_path / "probe"
    generate(probe)
    script = _good_script(probe)
    good = sim.build_script(probe)
    export_metrics = json.loads(
        re.search(r"```json\n(.*)\n```", str(script["raid"][1]), re.S).group(1)  # type: ignore[union-attr]
    )
    assert export_metrics["items"]
    bad_report = json.loads(
        re.search(r"```json\n(.*)\n```", str(good["stakeholder_report"][0]), re.S).group(1)  # type: ignore[union-attr]
    )
    bad_report["key_points"][0]["text"] = "47 tickets were completed this week."
    clean_draft = good["status_draft"][1]
    if isinstance(clean_draft, tuple):  # alternatives (EN/IT notes): the same answer in each
        clean_draft = clean_draft[0]
    assert isinstance(clean_draft, When)
    script["status_draft"] = [clean_draft.answer]
    script["raid"] = [str(script["raid"][1])]
    script["stakeholder_report"] = ["```json\n" + json.dumps(bad_report) + "\n```"]
    r = run_scenario(tmp_path / "w", persona="rubberstamp", script=script)
    assert r.status is RunStatus.FAILED and not r.published
    decisions = [x.data["decision"] for x in r.records if x.type == "gate.decided"]
    assert decisions == ["approve", "approve"]  # both gates approved
    failed = [x.data for x in r.records if x.type == "station.failed"]
    assert failed[-1]["station"] == "publish" and "47" in failed[-1]["error"]
    assert r.audit_ok


def test_publish_never_overwrites_a_published_report(tmp_path: Path) -> None:
    r = run_scenario(tmp_path / "w", persona="careful")
    assert r.status is RunStatus.COMPLETED
    before = {p.name: p.read_bytes() for p in r.workspace.outbox.iterdir()}
    again = run_scenario(tmp_path / "w2", persona="careful")  # a fresh folder works
    assert again.status is RunStatus.COMPLETED
    # a second run into the same outbox is refused
    from magister_pm.handlers import _write_exclusively

    with pytest.raises(ValueError, match="already exists"):
        _write_exclusively(r.workspace.outbox, {"weekly_status_2026-11-27.md": b"x"})
    assert {p.name: p.read_bytes() for p in r.workspace.outbox.iterdir()} == before


def test_published_files_escape_hostile_text(tmp_path: Path) -> None:
    probe = tmp_path / "probe"
    generate(probe)
    script = _good_script(probe)
    evil = "<script>alert(x)</script> [x](http://evil.example) | `tick`"
    for station in ("raid",):
        text = str(script[station][1]).replace("Scope creep", evil)
        script[station] = [text, text]
    r = run_scenario(tmp_path / "w", persona="careful", script=script)
    assert r.status is RunStatus.COMPLETED
    html_text = (r.workspace.outbox / "weekly_status_2026-11-27.html").read_text(encoding="utf-8")
    md_text = (r.workspace.outbox / "weekly_status_2026-11-27.md").read_text(encoding="utf-8")
    assert "<script>" not in html_text and "&lt;script&gt;" in html_text
    assert "<script>" not in md_text and "[x](" not in md_text  # no live link survives
    assert r"\[x\]" in md_text and r"\<script\>" in md_text
    assert "Content-Security-Policy" in html_text


def test_the_published_json_is_next_weeks_previous_report(tmp_path: Path) -> None:
    from magister_pm.loader import PreviousReport

    r = run_scenario(tmp_path / "w", persona="careful")
    data = (r.workspace.outbox / "weekly_status_2026-11-27.json").read_text(encoding="utf-8")
    prev = PreviousReport.model_validate_json(data)
    assert len(prev.scope_keys) == 32 and prev.rag == "red"


def test_the_audit_chain_verifies_from_disk_and_is_flagged_simulated(tmp_path: Path) -> None:
    from magister import SqliteAuditStore

    r = run_scenario(tmp_path / "w", persona="careful")
    store = SqliteAuditStore(r.workspace.audit_db)
    try:
        verify_records(store.records(r.run.id), expect_head=r.run.audit.head, require_sealed=True)
    finally:
        store.close()
    assert r.run.model_simulated and r.run.people_simulated
    assert all(rec.simulated for rec in r.records)


def test_demo_folder_safety(tmp_path: Path) -> None:
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "keep.txt").write_text("mine")
    with pytest.raises(ValueError, match="not empty"):
        run_scenario(tmp_path / "x")
    run_scenario(tmp_path / "y", persona="absent")
    run_scenario(tmp_path / "y", persona="absent")  # a folder of a previous demo is reusable
    with pytest.raises(ValueError, match="unknown persona"):
        run_scenario(tmp_path / "z", persona="nobody")


def test_csv_export_runs_the_same_story(tmp_path: Path) -> None:
    r = run_scenario(tmp_path / "w", persona="careful", fmt="csv")
    assert r.status is RunStatus.COMPLETED and r.published


def test_the_published_json_carries_a_versioned_format_id(tmp_path: Path) -> None:
    r = run_scenario(tmp_path / "w", persona="careful")
    data = json.loads((r.workspace.outbox / "weekly_status_2026-11-27.json").read_text("utf-8"))
    assert data["format"] == "magister-pm.weekly-status/1"
