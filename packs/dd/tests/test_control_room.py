"""The DD line in the Control Room's demo mode: what a presenter sees (Architect's rehearsal of
PR #60). The citation check is shown at gate_reviews, the simulated careful person sends the
reviews back over it, and with demo pacing the three reviewers are seen working at once."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest
from magister import Principal, SqliteAuditStore, verify_records
from magister.engine import RunStatus
from magister.principals import Role

from magister_dd.hosted import NAME, vendor_due_diligence

_room: Any = pytest.importorskip("magister.server.room")
_people: Any = pytest.importorskip("magister.server.demo_people")

KEY = b"d" * 32  # test key, obviously fake
ANNA = Principal.human("anna", Role.MANAGER)
VERA = Principal.human("vera", Role.VALIDATOR)
REVIEWERS = ("legal_review", "financial_review", "technical_review")


def _room_for(tmp_path: Path, pace_ms: int = 0) -> Any:
    work = tmp_path / "work"
    work.mkdir(parents=True)
    room = _room.ControlRoom(
        principals=[ANNA, VERA],
        lines={NAME: vendor_due_diligence()},
        store=SqliteAuditStore(tmp_path / "magister.db"),
        audit_key=KEY,
        workspace_dir=work,
        demo_pace_ms=pace_ms,
    )
    room.demo = True
    return room


def _decide_as_careful(room: Any, run: Any) -> tuple[str, str]:
    decision, note = _people._verdict(run, "careful", "")
    gate = run.pending_gate
    room.decide(
        run.id,
        gate.id,
        VERA,
        decision=decision,
        note=note,
        seen_sha256=gate.content_sha256,
        replacements=None,
    )
    return decision, note


def test_the_careful_person_sees_the_citation_check_and_sends_the_reviews_back(
    tmp_path: Path,
) -> None:
    room = _room_for(tmp_path)
    run = room.start_run(ANNA, NAME)
    assert run.pending_gate is not None and run.pending_gate.gate_id == "gate_reviews"
    decision, note = _decide_as_careful(room, run)
    assert decision == "reject"
    assert note == (
        "The checks fail: 1 citation of a page the dossier does not have. Fix them first."
    )
    # All three ran again with the note, and the checks are clean now.
    starts = [r.data["station"] for r in run.audit.records() if r.type == "station.started"]
    assert all(starts.count(s) == 2 for s in REVIEWERS)
    assert run.pending_gate.gate_id == "gate_reviews"
    assert _decide_as_careful(room, run)[0] == "approve"
    assert run.pending_gate.gate_id == "gate_findings"
    assert _decide_as_careful(room, run)[0] == "approve"
    assert run.status is RunStatus.COMPLETED
    verify_records(run.audit.records(), key=KEY)


def test_a_rubber_stamp_is_still_stopped_by_the_check_after_the_gate(tmp_path: Path) -> None:
    room = _room_for(tmp_path)
    run = room.start_run(ANNA, NAME)
    gate = run.pending_gate
    room.decide(
        run.id, gate.id, VERA, decision="approve", note="ok",
        seen_sha256=gate.content_sha256, replacements=None,
    )  # fmt: skip
    assert run.status is RunStatus.FAILED
    failed = next(r for r in run.audit.records() if r.type == "station.failed")
    assert failed.data["station"] == "check_citations"
    assert "T3 cites security_questionnaire p.5" in failed.data["error"]


def test_demo_pacing_shows_the_three_reviewers_working_at_once(tmp_path: Path) -> None:
    """Each simulated call waits 150 ms of wall clock. While `start_run` is still running, the
    room already shows the run, and the three reviewers are seen started and not finished."""
    room = _room_for(tmp_path, pace_ms=150)
    seen: list[int] = []
    done = threading.Event()

    def watch() -> None:
        while not done.is_set():
            for run in room.live_runs():
                records = run.audit.records()
                started = {r.data["station"] for r in records if r.type == "station.started"}
                finished = {r.data["station"] for r in records if r.type == "station.finished"}
                seen.append(len((started - finished) & set(REVIEWERS)))
            time.sleep(0.02)

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    t0 = time.monotonic()
    run = room.start_run(ANNA, NAME)
    elapsed = time.monotonic() - t0
    done.set()
    watcher.join(5)
    assert run.pending_gate is not None
    assert elapsed >= 3 * 0.15  # the three reviewers' calls really waited
    assert max(seen, default=0) == 3


def test_pacing_changes_no_record_and_is_off_outside_demo_mode(tmp_path: Path) -> None:
    heads = []
    for i, (pace, demo) in enumerate([(0, True), (50, True), (5000, False)]):
        room = _room_for(tmp_path / str(i), pace_ms=pace)
        room.demo = demo
        t0 = time.monotonic()
        run = room.start_run(ANNA, NAME)
        if not demo:
            assert time.monotonic() - t0 < 5  # 5 s a call would have taken 30 s
        # The Control Room stamps records with the wall clock; pacing changes nothing else: the
        # same records, the same answers, tokens and costs.
        heads.append(
            [
                (r.type, r.data.get("station"), r.data.get("cost_usd"), r.data.get("tokens_out"))
                for r in run.audit.records()
            ]
        )
    assert heads[0] == heads[1] == heads[2]
