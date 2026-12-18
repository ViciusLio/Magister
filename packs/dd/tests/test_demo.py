"""The demo's three stories, and their golden chains (ADR 0016, section 5: a rehearsal's
branches take turns in a fixed order, so its chain head is reproducible)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from magister import RunStatus, verify_records
from magister.audit import AuditRecord

from magister_dd.demo import lanes, main, run_demo

# (records, head) of each rehearsal. A change here is a change of the chain: explain it.
GOLDEN: dict[tuple[str, bool], tuple[int, str]] = {
    ("careful", False): (58, "195253012a1cec66c637a7c48489ba976f07aa2e188b652f0f020c2f94fda945"),
    ("rubberstamp", False): (
        29,
        "5c0630999a04f458bd35ff3c4e5286155a640de8af7984c1c34f151f65dff9f5",
    ),
    ("careful", True): (70, "d23d9c8fcb27d1fae4a580aff143ce983ee1310fa3d04d4f7a956bcaa54dae38"),
}


def _types(records: list[AuditRecord]) -> list[str]:
    return [r.type for r in records]


def test_careful_sends_the_reviews_back_once_and_files_the_report(tmp_path: Path) -> None:
    res = run_demo("careful", tmp_path)
    try:
        run = res.run
        assert run.status is RunStatus.COMPLETED
        records = run.audit.records()
        verify_records(records, require_sealed=True)
        assert _types(records).count("parallel.started") == 2
        assert [r.data["outcome"] for r in records if r.type == "parallel.joined"] == [
            "completed",
            "completed",
        ]
        # every reviewer ran twice and got the note the second time
        second = [r for r in records if r.type == "station.started" and r.data["attempt"] == 2]
        assert {r.data["station"] for r in second} == {
            "legal_review",
            "financial_review",
            "technical_review",
        }
        (filed,) = res.filed
        report = json.loads(filed.read_text(encoding="utf-8"))
        f4 = next(f for f in report["findings"] if f["id"] == "F4")
        assert "no provision" in f4["claim"] and f4["severity"] == "high"
        assert report["open_contradictions"] == []
    finally:
        res.close()


def test_rubberstamp_is_stopped_by_the_citation_check(tmp_path: Path) -> None:
    res = run_demo("rubberstamp", tmp_path)
    try:
        assert res.run.status is RunStatus.FAILED
        failed = next(r for r in res.run.audit.records() if r.type == "station.failed")
        assert failed.data["station"] == "check_citations"
        assert "T3 cites security_questionnaire p.5" in failed.data["error"]
        assert res.filed == []
    finally:
        res.close()


def test_chaos_stops_every_branch_and_reruns_only_the_unfinished(tmp_path: Path) -> None:
    res = run_demo("careful", tmp_path, chaos=True)
    try:
        run = res.run
        assert run.status is RunStatus.COMPLETED
        records = run.audit.records()
        pulls = [r for r in records if r.type == "andon.pulled"]
        assert len(pulls) == 1 and pulls[0].data["reason"] == "budget_exceeded"
        cancelled = {
            r.data["station"]: r.data["reason"] for r in records if r.type == "station.cancelled"
        }
        assert cancelled == {"financial_review": "andon", "technical_review": "andon"}
        started = [r.data for r in records if r.type == "parallel.started"]
        assert started[1]["stations"] == ["financial_review", "technical_review"]
        assert started[1]["already_finished"] == ["legal_review"]
        steps = lanes(records)
        assert "cancelled (andon)" in steps[0][2] and steps[0][-1] == "  joined: stopped"
    finally:
        res.close()


@pytest.mark.parametrize(
    ("persona", "chaos"), [("careful", False), ("rubberstamp", False), ("careful", True)]
)
def test_golden_chains(tmp_path: Path, persona: str, chaos: bool) -> None:
    heads = set()
    for i in range(2):
        res = run_demo(persona, tmp_path / str(i), chaos=chaos)
        try:
            heads.add((res.run.audit.length, res.run.audit.head))
        finally:
            res.close()
    assert heads == {GOLDEN[(persona, chaos)]}


def test_the_cli_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--workdir", str(tmp_path / "a")]) == 0
    assert main(["--persona", "rubberstamp", "--workdir", str(tmp_path / "b")]) == 1
    out = capsys.readouterr().out
    assert "parallel step 'reviews' (3 agents)" in out
    assert "joined: completed" in out


def test_chaos_needs_the_simulated_model() -> None:
    with pytest.raises(SystemExit):
        main(["--live", "--provider", "x", "--chaos"])
