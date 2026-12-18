from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from magister import Decision, RunStatus

from magister_sdlc.demo import VALIDATOR, run_demo
from magister_sdlc.handlers import FileChange, patch_sha256

# Acceptance checks run in a sandboxed child process (process groups, rlimits): POSIX only by
# design, and `run_check` refuses any other host (see tests/test_platform_refusal.py).
posix_only = pytest.mark.skipif(
    os.name != "posix", reason="SDLC check runs need a POSIX host (Linux/macOS); use WSL or Docker"
)


@posix_only
def test_careful_validator_gets_a_pr_with_the_fixed_patch(tmp_path: Path) -> None:
    res = run_demo("careful", tmp_path)
    assert res.run.status is RunStatus.COMPLETED
    pr = json.loads((res.outbox / "SHOP-142.pr.json").read_text())
    assert "quantize" in pr["changes"][0]["content"]
    assert pr["patch_sha256"] == patch_sha256(pr["changes"])


@posix_only
def test_rubberstamp_cannot_open_a_pr_for_a_failing_patch(tmp_path: Path) -> None:
    res = run_demo("rubberstamp", tmp_path)
    assert res.run.status is RunStatus.FAILED
    assert not res.pr_opened
    failed = [r.data for r in res.run.audit.records() if r.type == "station.failed"]
    assert failed and "acceptance checks failed" in failed[0]["error"]


def test_original_repository_is_never_modified(tmp_path: Path) -> None:
    run_demo("careful", tmp_path)
    assert "amount > THRESHOLD" in (tmp_path / "repo" / "pricing.py").read_text()


@posix_only
def test_audit_chain_verifies_and_names_the_validator(tmp_path: Path) -> None:
    res = run_demo("careful", tmp_path)
    res.run.audit.verify()
    decided = [r for r in res.run.audit.records() if r.type == "gate.decided"]
    assert len(decided) == 4
    assert all(VALIDATOR.id in json.dumps(r.__dict__, default=str) for r in decided)
    assert Decision.REJECT.value in json.dumps([r.data for r in decided])


@pytest.mark.parametrize("path", ["../etc/passwd", "/abs.py", "a/../../b.py", ".hidden"])
def test_unsafe_paths_are_rejected(path: str) -> None:
    with pytest.raises(ValueError):
        FileChange(path=path, content="x")
