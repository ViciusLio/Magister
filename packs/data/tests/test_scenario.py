from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path

import pytest
from magister import (
    AuditIntegrityError,
    AuditRecord,
    Decision,
    MagisterError,
    Run,
    RunStatus,
    When,
    verify_records,
)
from magister.cli import main as magister_cli

from magister_data import handlers, load_line, load_script, run_scenario, scenario
from magister_data.personas import Careful, Hasty, Verdict, seen
from magister_data.report import build_report
from magister_data.scenario import ScenarioResult

STARTER = "anna.architect"


def decided(result: ScenarioResult) -> list[AuditRecord]:
    return [r for r in result.records if r.type == "gate.decided"]


def types(result: ScenarioResult) -> list[str]:
    return [r.type for r in result.records]


def assert_audit_verifies(result: ScenarioResult, *, sealed: bool) -> None:
    assert result.audit_ok, result.audit_error
    head = verify_records(result.records, require_sealed=sealed)
    assert head == result.audit_head == result.run.audit.head
    assert all(r.simulated for r in result.records)
    assert magister_cli(["audit", "verify", "--db", str(result.workspace.audit_db)]) == 0


def test_line_respects_the_engine_rules() -> None:
    line = load_line()
    kinds = {s.id: s.kind.value for s in line.stations}
    assert kinds["inspect"] == "inspector" and kinds["gate_rules"] == "gate"
    gates = [s for s in line.stations if s.kind.value == "gate"]
    assert [(g.id, g.reviews, g.on_reject) for g in gates] == [
        ("gate_profile", ("profile",), "end"),
        ("gate_rules", ("propose_rules",), "propose_rules"),
        ("gate_publish", ("inspect",), "end"),
    ]
    tools = [s for s in line.stations if s.kind.value == "tool"]
    assert {s.id: s.side_effect.value for s in tools} == {
        "ingest": "read", "transform": "write", "reconcile": "read", "catalogue": "write",
    }  # fmt: skip
    catalogue = line.station("catalogue")
    assert "reconcile" in catalogue.inputs


# --------------------------------------------------------------------- careful
def test_careful_rejects_the_planted_error_then_the_run_completes(tmp_path: Path) -> None:
    result = run_scenario(tmp_path, persona="careful")
    assert result.status is RunStatus.COMPLETED and result.exit_code == 0

    decisions = [(r.data["gate"], r.data["decision"], r.actor) for r in decided(result)]
    assert decisions == [
        ("gate_profile", "approve", "vera.careful"),
        ("gate_rules", "reject", "vera.careful"),
        ("gate_rules", "approve", "vera.careful"),
        ("gate_publish", "approve", "vera.careful"),
    ]
    reject_note = decided(result)[1].data["note"]
    assert "refunds" in reject_note and "R5" in reject_note

    # the agent revised through the engine's feedback mechanism
    v1 = result.run.artifacts.get("propose_rules.rules.v1")
    v2 = result.run.artifacts.get("propose_rules.rules.v2")
    assert v1.status.value == "rejected" and v2.status.value == "approved"
    assert "drop_negative_amounts" in json.dumps(v1.payload)
    assert "drop_negative_amounts" not in json.dumps(v2.payload)
    assert v2.payload["feedback_considered"] == [reject_note]
    # propose_rules read the profile only after a human approved it
    profile = result.run.artifacts.get("profile.report.v1")
    assert profile.status.value == "approved" and profile.decided_by == "vera.careful"
    assert profile.id in v1.derived_from

    # published data keeps the refunds and reconciles with the ground truth
    entry = json.loads((result.workspace.published / "catalogue.json").read_text("utf-8"))
    assert entry["net_revenue"] == f"{result.truth.net_revenue:.2f}"
    assert entry["row_count"] == result.truth.unique_rows
    with (result.workspace.published / "sales_clean.csv").open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert sum(r["is_refund"] == "True" for r in rows) == result.truth.refunds
    assert_audit_verifies(result, sealed=True)


def _assert_revision_refused(result: ScenarioResult) -> None:
    assert result.status is RunStatus.FAILED and not result.published
    failed = [r for r in result.records if r.type == "station.failed"]
    assert [(r.data["station"], r.data["error_type"]) for r in failed] == [
        ("propose_rules", "SimulationError")
    ]
    assert not any(
        a.id == "propose_rules.rules.v2" for a in result.run.artifacts.all()
    )  # the corrected rules were never produced
    assert "transform" not in {r.data.get("station") for r in result.records}
    assert_audit_verifies(result, sealed=True)


def test_without_the_note_the_agent_cannot_revise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(handlers, "_feedback_sections", lambda feedback: {})
    _assert_revision_refused(run_scenario(tmp_path, persona="careful"))


def test_an_unrelated_note_does_not_yield_the_corrected_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = Careful.review

    def vague(self: Careful, run: Run) -> Verdict | None:
        verdict = original(self, run)
        if verdict is not None and verdict.decision is Decision.REJECT:
            return Verdict(Decision.REJECT, "Please make the rationale longer.", "vague", seen(run))
        return verdict

    monkeypatch.setattr(Careful, "review", vague)
    _assert_revision_refused(run_scenario(tmp_path, persona="careful"))


# ----------------------------------------------------------------------- hasty
def test_hasty_approves_but_the_inspector_and_gate_two_stop_publication(
    tmp_path: Path,
) -> None:
    result = run_scenario(tmp_path, persona="hasty")
    assert result.status is RunStatus.REJECTED and result.exit_code == 0
    decisions = [(r.data["gate"], r.data["decision"]) for r in decided(result)]
    assert decisions == [
        ("gate_profile", "approve"), ("gate_rules", "approve"), ("gate_publish", "reject")
    ]  # fmt: skip
    assert "revenue mismatch" in decided(result)[2].data["note"]

    verdict = result.run.artifacts.get("inspect.verdict.v1")
    assert verdict.status.value == "rejected" and verdict.payload["verdict"] == "fail"
    failed = {c["id"] for c in verdict.payload["checks"] if not c["passed"]}
    assert {"I1", "T1", "T2", "T5"} <= failed
    assert verdict.payload["expected"]["net_revenue"] == f"{result.truth.net_revenue:.2f}"

    # defence in depth: the bad data was staged but never published
    assert (result.workspace.staging / "sales_clean.csv").is_file()
    assert not result.workspace.published.exists() and not result.published
    assert "catalogue" not in {r.data.get("station") for r in result.records}
    assert_audit_verifies(result, sealed=True)


# ----------------------------------------------------------------- rubberstamp
def test_approving_everything_still_never_publishes_the_wrong_revenue(tmp_path: Path) -> None:
    result = run_scenario(tmp_path, persona="rubberstamp")
    decisions = [(r.data["gate"], r.data["decision"]) for r in decided(result)]
    assert all(d == "approve" for _, d in decisions)
    assert ("gate_publish", "approve") in decisions
    assert result.status is RunStatus.FAILED and result.exit_code == 0

    check = result.run.artifacts.current("reconcile")[0].payload
    assert check["ok"] is False
    joined = "; ".join(check["mismatches"])
    for expected in (
        "net revenue",
        "rows !=",
        "quantity sum",
        "receipt_id",
        "7 source rows missing",
    ):
        assert expected in joined
    failed = [r for r in result.records if r.type == "station.failed"]
    assert [r.data["station"] for r in failed] == ["catalogue"]
    assert "refusing to publish" in failed[0].data["error"]
    assert not result.workspace.published.exists() and not result.published
    assert not result.run.artifacts.current("catalogue")
    assert_audit_verifies(result, sealed=True)


def test_refunds_preserved_is_checked(tmp_path: Path) -> None:
    good = run_scenario(tmp_path / "good", persona="careful")
    bad = run_scenario(tmp_path / "bad", persona="hasty")

    def t5(result: ScenarioResult) -> bool:
        checks = result.run.artifacts.get("inspect.verdict.v1").payload["checks"]
        return bool(next(c for c in checks if c["kind"] == "refunds_preserved")["passed"])

    assert t5(good) is True and t5(bad) is False
    assert good.run.artifacts.current("reconcile")[0].payload["ok"] is True


# ---------------------------------------------------------------------- absent
def test_absent_leaves_the_run_waiting_at_the_first_gate(tmp_path: Path) -> None:
    result = run_scenario(tmp_path, persona="absent")
    assert result.status is RunStatus.AWAITING_GATE and result.exit_code == 0
    assert result.run.pending_gate is not None
    assert result.run.pending_gate.gate_id == "gate_profile"
    assert result.run.artifacts.get("profile.report.v1").status.value == "proposed"
    assert "propose_rules" not in {r.data.get("station") for r in result.records}
    assert decided(result) == []
    assert types(result)[-1] == "gate.requested"
    assert not result.workspace.staging.exists()
    assert_audit_verifies(result, sealed=False)
    with pytest.raises(Exception, match="closing record"):
        verify_records(result.records, require_sealed=True)


def test_deciders_are_never_the_starter(tmp_path: Path) -> None:
    for persona in ("careful", "hasty"):
        result = run_scenario(tmp_path / persona, persona=persona)
        assert result.records[0].actor == STARTER
        assert all(r.actor != STARTER for r in decided(result))
        assert "gate.decision_denied" not in types(result)


# ----------------------------------------------------------------------- chaos
@pytest.mark.parametrize(
    ("persona", "status"), [("careful", RunStatus.COMPLETED), ("hasty", RunStatus.REJECTED)]
)
def test_cost_spike_pulls_the_andon_and_the_manager_releases_it(
    tmp_path: Path, persona: str, status: RunStatus
) -> None:
    result = run_scenario(tmp_path, persona=persona, chaos=True)
    assert result.status is status and result.exit_code == 0
    pulled = [r for r in result.records if r.type == "andon.pulled"]
    released = [r for r in result.records if r.type == "andon.released"]
    assert len(pulled) == 1 and pulled[0].data["automatic"] is True
    assert pulled[0].data["reason"] == "budget_exceeded"
    assert len(released) == 1 and released[0].actor == "marco.manager"
    assert released[0].data["extra_budget_usd"] > 0
    assert types(result).index("andon.pulled") < types(result).index("andon.released")
    # the stopped station's output was discarded and the station ran again
    assert result.run.executions["generate_tests"] == 2
    assert [a.id for a in result.run.artifacts.all() if a.station_id == "generate_tests"] == [
        "generate_tests.suite.v1"
    ]
    assert result.run.cost_usd > load_line().budget_usd  # type: ignore[operator]
    assert_audit_verifies(result, sealed=True)


def test_chaos_with_an_absent_validator_never_reaches_the_spike(tmp_path: Path) -> None:
    result = run_scenario(tmp_path, persona="absent", chaos=True)
    assert result.status is RunStatus.AWAITING_GATE
    assert "andon.pulled" not in types(result)
    assert any("never got there" in n.text for n in result.narrative)


# ------------------------------------------------------------ malformed output
@pytest.mark.parametrize(
    "answer",
    [
        "Here are my rules: drop every negative row, trust me.",
        '```json\n{"target_schema": [], "rules": [], "rationale": ""}\n```',
        '{"target_schema": [{"name": "date", "type": "date"}], "rationale": "r", '
        '"rules": [{"id": "R1", "op": "delete_files", "why": "w"}]}',
    ],
)
def test_malformed_agent_output_fails_the_station_cleanly(tmp_path: Path, answer: str) -> None:
    script = load_script()
    script["propose_rules"] = [answer]
    result = run_scenario(tmp_path, persona="careful", script=script)
    assert result.status is RunStatus.FAILED and result.exit_code == 1
    failed = [r for r in result.records if r.type == "station.failed"]
    assert len(failed) == 1 and failed[0].data["station"] == "propose_rules"
    assert failed[0].data["error_type"] == "MalformedModelOutput"
    assert not any(a.station_id == "propose_rules" for a in result.run.artifacts.all())
    gates = [r.data["gate"] for r in result.records if r.type == "gate.requested"]
    assert gates == ["gate_profile"]  # gate_rules never opened
    assert_audit_verifies(result, sealed=True)


# ----------------------------------------------------------- audit, workspace
def test_tampered_audit_db_is_detected_by_the_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result = run_scenario(tmp_path, persona="hasty")
    db = str(result.workspace.audit_db)
    assert magister_cli(["audit", "verify", "--db", db, "--require-sealed"]) == 0

    conn = sqlite3.connect(db)
    conn.execute("DROP TRIGGER audit_no_update")  # an attacker with write access
    row = conn.execute(
        "SELECT seq, record FROM audit WHERE record LIKE '%\"gate.decided\"%' "
        "AND record LIKE '%\"reject\"%'"
    ).fetchone()
    conn.execute(
        "UPDATE audit SET record = ? WHERE seq = ?",
        (row[1].replace('"decision":"reject"', '"decision":"approve"'), row[0]),
    )
    conn.commit()
    conn.close()
    capsys.readouterr()
    assert magister_cli(["audit", "verify", "--db", db]) == 2
    assert "FAIL" in capsys.readouterr().out


def test_same_seed_same_audit_head_and_workspace_reuse(tmp_path: Path) -> None:
    first = run_scenario(tmp_path, persona="careful", seed=5)
    second = run_scenario(tmp_path, persona="careful", seed=5)  # same folder, replaced
    assert first.audit_head == second.audit_head
    other = run_scenario(tmp_path, persona="careful", seed=6)
    assert other.audit_head != first.audit_head and other.status is RunStatus.COMPLETED


def test_audit_head_does_not_depend_on_the_output_folder(tmp_path: Path) -> None:
    a = run_scenario(tmp_path / "one", persona="hasty", seed=9)
    b = run_scenario(tmp_path / "deeper" / "two", persona="hasty", seed=9)
    assert a.audit_head == b.audit_head
    started = a.records[0].data["initial_sha256"]
    assert started == b.records[0].data["initial_sha256"]
    dump = json.dumps([r.data for r in a.records])
    assert str(tmp_path) not in dump


def test_personas_hash_what_they_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original = Careful.review

    def blind(self: Careful, run: Run) -> Verdict | None:
        verdict = original(self, run)
        assert verdict is not None
        assert run.pending_gate is not None
        assert verdict.seen_sha256 == run.pending_gate.content_sha256  # computed independently
        stale = {aid: "0" * 64 for aid in verdict.seen_sha256}
        return Verdict(verdict.decision, verdict.note, verdict.reasoning, stale)

    monkeypatch.setattr(Careful, "review", blind)
    with pytest.raises(MagisterError, match="content changed"):
        run_scenario(tmp_path, persona="careful")


def test_refuses_a_folder_it_did_not_create(tmp_path: Path) -> None:
    (tmp_path / "precious.txt").write_text("keep me", encoding="utf-8")
    with pytest.raises(ValueError, match="not empty"):
        run_scenario(tmp_path)
    assert (tmp_path / "precious.txt").read_text(encoding="utf-8") == "keep me"


# --------------------------------------------------------------- report & CLI
def test_report_is_self_contained_and_has_the_key_facts(tmp_path: Path) -> None:
    result = run_scenario(tmp_path, persona="careful", chaos=True)
    html = build_report(result)
    assert html.startswith("<!DOCTYPE html>") and '<html lang="en">' in html
    assert "prefers-color-scheme: dark" in html
    for external in ("http://", "https://", "<script", "<link", "src="):
        assert external not in html
    assert result.run.id in html and result.audit_head in html and "verified" in html
    assert "REJECT" in html and "refunds: they are" in html  # the careful note
    assert "budget_exceeded" in html and "marco.manager" in html
    for artifact in result.run.artifacts.all():
        assert artifact.content_hash in html
    assert f"${result.run.cost_usd:.4f}" in html


@pytest.mark.parametrize("persona", ["careful", "hasty", "rubberstamp", "absent"])
def test_demo_command_end_to_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], persona: str
) -> None:
    out = tmp_path / "demo"
    assert magister_cli(["demo", "data", "--persona", persona, "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "DECISION" in text or persona == "absent"
    assert "audit chain     verified" in text
    report = (out / "report.html").read_text(encoding="utf-8")
    assert "Retail sales consolidation" in report
    assert magister_cli(["audit", "verify", "--db", str(out / "audit.db")]) == 0


def test_demo_command_rejects_a_foreign_folder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "other.txt").write_text("x", encoding="utf-8")
    assert magister_cli(["demo", "data", "--out", str(tmp_path)]) == 1
    assert "not empty" in capsys.readouterr().err


def test_audit_failure_gives_exit_code_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*args: object, **kwargs: object) -> str:
        raise AuditIntegrityError("record 3 (gate.decided) was altered")

    monkeypatch.setattr(scenario, "verify_records", broken)
    assert magister_cli(["demo", "data", "--out", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "audit chain     FAILED" in out
    assert "FAILED: record 3" in (tmp_path / "report.html").read_text(encoding="utf-8")


def test_careful_rejects_publication_when_checks_fail(tmp_path: Path) -> None:
    script = load_script()
    revised = script["propose_rules"][1]
    if isinstance(revised, tuple):  # alternatives (EN/IT notes): the same answer in each
        revised = revised[0]
    assert isinstance(revised, When)
    r4 = '{"id": "R4", "op": "drop_exact_duplicates", "why": "Exact repeats are export glitches."},'
    assert r4 in revised.answer
    script["propose_rules"][1] = When(revised.answer.replace(r4, ""), revised.prompt_contains)
    result = run_scenario(tmp_path, persona="careful", script=script)
    decisions = [(r.data["gate"], r.data["decision"]) for r in decided(result)]
    assert decisions[-1] == ("gate_publish", "reject")
    assert result.status is RunStatus.REJECTED and not result.published
    note = decided(result)[-1].data["note"]
    assert "rows != " in note and "T2" in note  # reconcile and inspector both failed
    assert_audit_verifies(result, sealed=True)


def test_hasty_approving_publication_is_still_blocked_by_reconcile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def approve(self: Hasty, run: Run) -> Verdict | None:
        return Verdict(Decision.APPROVE, "Fine, publish.", "ignored the red verdict", seen(run))

    monkeypatch.setattr(Hasty, "review", approve)
    result = run_scenario(tmp_path, persona="hasty")
    assert ("gate_publish", "approve") in [
        (r.data["gate"], r.data["decision"]) for r in decided(result)
    ]
    assert result.status is RunStatus.FAILED and not result.published
    failed = [r for r in result.records if r.type == "station.failed"]
    assert (
        failed[0].data["station"] == "catalogue"
        and "refusing to publish" in failed[0].data["error"]
    )


def test_report_escapes_hostile_data(tmp_path: Path) -> None:
    hostile = "<script>alert(1)</script>"

    def plant(incoming: Path) -> None:
        path = incoming / "milano_2026-11-02.csv"
        lines = path.read_text(encoding="utf-8").splitlines()
        cells = lines[1].split(",")
        cells[5] = hostile
        lines[1] = ",".join(cells)
        path.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")

    result = run_scenario(tmp_path, persona="careful", prepare_incoming=plant)
    assert result.status is RunStatus.FAILED
    assert any(hostile in r.data.get("error", "") for r in result.records)
    html = build_report(result)
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<script" not in html
