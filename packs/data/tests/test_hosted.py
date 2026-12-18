"""The retail line as a hosted line: entry point, fresh workspace and model per run."""

from __future__ import annotations

from pathlib import Path

from magister import Decision, Engine, Principal, Role, RunStatus
from magister.hosting import discover_lines

from magister_data.hosted import NAME, build, retail_sales

STARTER = Principal.human("anna", Role.ARCHITECT)
VALIDATOR = Principal.human("vera", Role.VALIDATOR)


def test_entry_point_registers_the_line() -> None:
    lines, _ = discover_lines()
    assert NAME in lines and lines[NAME].simulated


def test_each_run_gets_its_own_workspace_and_model(tmp_path: Path) -> None:
    spec = retail_sales()
    engine = Engine({})
    runs = []
    for name in ("a", "b"):
        bundle = build(tmp_path / name)
        assert len(list((tmp_path / name / "incoming").iterdir())) == 9
        runs.append(
            engine.start(
                spec.line,
                triggered_by=STARTER,
                initial=bundle.initial,
                handlers=bundle.handlers,
                llm=bundle.llm,
                simulated=True,
            )
        )
    for run in runs:  # both start from the first scripted answer: no shared model state
        assert run.status is RunStatus.AWAITING_GATE
        assert run.pending_gate is not None and run.pending_gate.gate_id == "gate_profile"
        engine.decide(run, run.pending_gate.id, principal=VALIDATOR, decision=Decision.APPROVE)
        assert run.pending_gate is not None and run.pending_gate.gate_id == "gate_rules"
        rules = run.artifacts.get(run.pending_gate.artifact_ids[0]).payload
        assert any(r["op"] == "drop_negative_amounts" for r in rules["ruleset"]["rules"])
    assert all(r.simulated for r in runs[0].audit.records())
