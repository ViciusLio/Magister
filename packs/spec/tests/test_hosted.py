"""The spec line as a hosted line (Control Room, ADR 0006 and 0010)."""

from __future__ import annotations

from pathlib import Path

import pytest
from magister import Decision, Engine, MagisterError, Principal, Role, RunStatus
from magister.hosting import discover_lines

from magister_spec.hosted import (
    LIVE_NAME,
    NAME,
    build,
    change_request_spec,
    change_request_spec_live,
)

STARTER = Principal.human("anna", Role.ARCHITECT)
VALIDATOR = Principal.human("vera", Role.VALIDATOR)


def test_entry_points_register_both_variants(tmp_path: Path) -> None:
    lines, problems = discover_lines()
    assert not [p for p in problems if "change_request_spec" in p]
    assert lines[NAME].simulated and not lines[NAME].live_variant
    assert lines[LIVE_NAME].live_variant
    assert lines[NAME].line.fingerprint() == lines[LIVE_NAME].line.fingerprint()
    with pytest.raises(MagisterError, match="needs a real model"):
        change_request_spec_live().build(tmp_path)


def test_each_run_gets_its_own_workspace_and_model(tmp_path: Path) -> None:
    spec = change_request_spec()
    engine = Engine({})
    for name in ("a", "b"):
        bundle = build(tmp_path / name)
        assert (tmp_path / name / "inbox" / "SHOP-311.json").is_file()
        run = engine.start(
            spec.line,
            triggered_by=STARTER,
            initial=bundle.initial,
            handlers=bundle.handlers,
            llm=bundle.llm,
            people_simulated=True,
        )
        assert run.pending_gate is not None and run.pending_gate.gate_id == "gate_clarify"
        # no answers: the simulated model writes TODOs, as the line's description says
        engine.decide(run, run.pending_gate.id, principal=VALIDATOR, decision=Decision.APPROVE)
        assert run.pending_gate is not None and run.pending_gate.gate_id == "gate_requirements"
        assert run.status is RunStatus.AWAITING_GATE
        spec_payload = run.artifacts.get(run.pending_gate.artifact_ids[0]).payload
        assert "TODO" in spec_payload["requirements"][1]["text"]
