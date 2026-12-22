"""The FinOps report on audit databases written by the demo itself (docs/finops.md, demo
section): two runs with different personas, each in its own folder, read together."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from magister.cli import main
from magister.finops import load_report, recommend

from magister_data.scenario import run_scenario


def test_report_and_recommend_on_two_demo_databases(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    careful = run_scenario(tmp_path / "careful", persona="careful", out=io.StringIO())
    hasty = run_scenario(tmp_path / "hasty", persona="hasty", out=io.StringIO())
    dbs = [careful.workspace.audit_db, hasty.workspace.audit_db]

    report = load_report(dbs)
    assert len(report.trusted) == 2 and not report.untrusted and not report.unreconciled
    by_run = {r.run_id: r for r in report.trusted}
    for result in (careful, hasty):
        stats = by_run[result.run.id]
        assert stats.spend.usd == pytest.approx(result.run.cost_usd)  # the engine's own total
        assert stats.sealed and stats.reconciles
    assert by_run[careful.run.id].outcome.rejections == 1  # the planted error was caught
    assert any(i.rule == "high_rework" for i in recommend(report))

    args = [a for db in dbs for a in ("--db", str(db))]
    assert main(["costs", "report", *args, "--by", "run", "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["trustworthy"] is True and payload["simulated_spend"] is True
    assert {row["run"] for row in payload["rows"]} == {careful.run.id, hasty.run.id}
    assert main(["costs", "recommend", *args]) == 0
    assert "a human decides" in capsys.readouterr().out


def test_vitals_of_a_demo_nobody_decides(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """ADR 0032, criterion 3: the run is open and rests at its first gate; it is a rehearsal."""
    db = str(run_scenario(tmp_path / "a", persona="absent", out=io.StringIO()).workspace.audit_db)
    assert main(["vitals", "--db", db, "--runs", "rehearsal", "--format", "json"]) == 0
    (line,) = json.loads(capsys.readouterr().out)["lines"]
    (row,) = line["open_runs"]
    assert (row["rests"], row["at"]) == ("gate", ["gate_profile"])
    assert row["last_record_s"] is None  # the simulated clock is not a real one
    assert main(["vitals", "--db", db]) == 0  # and it is never shown as real
    assert "shown: real 0" in capsys.readouterr().out
