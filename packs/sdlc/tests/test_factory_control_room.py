"""The flagship in the Control Room's demo mode: real people decide every plan, the end gate and
the release; with demo pacing the four workers of round 2 are seen working at once, and the floor
(the "Reparto") draws them as a wave under the master."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest
from magister import Principal, SqliteAuditStore, verify_records
from magister.engine import RunStatus
from magister.principals import Role

from magister_sdlc.factory_hosted import NAME, orchestrated_change

_room: Any = pytest.importorskip("magister.server.room")
_visual: Any = pytest.importorskip("magister.server.visual")

KEY = b"f" * 32  # test key, obviously fake
ANNA = Principal.human("anna", Role.MANAGER)
VERA = Principal.human("vera", Role.VALIDATOR)
ADA = Principal.human("ada", Role.ARCHITECT)


def _room_for(tmp_path: Path, pace_ms: int = 0) -> Any:
    work = tmp_path / "work"
    work.mkdir(parents=True)
    room = _room.ControlRoom(
        principals=[ANNA, VERA, ADA],
        lines={NAME: orchestrated_change()},
        store=SqliteAuditStore(tmp_path / "magister.db"),
        audit_key=KEY,
        workspace_dir=work,
        demo_pace_ms=pace_ms,
    )
    room.demo = True
    return room


def _approve_all(room: Any, run: Any) -> list[str]:
    seen = []
    while run.pending_gate is not None:
        gate = run.pending_gate
        seen.append(gate.gate_id)
        room.decide(
            run.id, gate.id, ADA if gate.gate_id == "gate_architect" else VERA,
            decision="approve", note="ok", seen_sha256=gate.content_sha256, replacements=None,
        )  # fmt: skip
    return seen


def test_people_decide_every_plan_and_the_floor_draws_the_waves(tmp_path: Path) -> None:
    room = _room_for(tmp_path)
    run = room.start_run(ANNA, NAME)
    assert run.pending_gate is not None and run.pending_gate.gate_id == "master:plan:1:1"
    gates = _approve_all(room, run)
    assert gates == [
        "master:plan:1:1",
        "master:plan:2:1",
        "master:plan:3:1",
        "gate_architect",
        "gate_release",
    ]
    assert run.status is RunStatus.COMPLETED
    verify_records(run.audit.records(), key=KEY)
    floor = _visual.floor_for(room, run.id, ADA, [], lang="en")
    (o,) = floor.orchestrations
    assert (o.round, o.max_rounds, o.tasks, o.max_tasks) == (3, 4, 9, 10)
    assert [len(w.tasks) for w in o.waves] == [2, 4, 3]
    assert all(w.verdict == "written" for w in o.waves)
    master = next(s for s in floor.stations if s.id == "master")
    assert master.attempts == 1
    # The Control Room page does not say what was opened: everything is recorded as unopened.
    decided = [r.data for r in run.audit.records() if r.type == "gate.decided"]
    assert [len(d["unopened"]) for d in decided if "unopened" in d] == [25]


def test_demo_pacing_shows_four_workers_at_once(tmp_path: Path) -> None:
    room = _room_for(tmp_path, pace_ms=120)
    run = room.start_run(ANNA, NAME)
    gate = run.pending_gate
    room.decide(
        run.id, gate.id, VERA, decision="approve", note="ok",
        seen_sha256=gate.content_sha256, replacements=None,
    )  # fmt: skip
    seen: list[int] = []
    done = threading.Event()

    def watch() -> None:
        while not done.is_set():
            floor = _visual.floor_for(room, run.id, ADA, [], lang="en")
            seen.append(floor.agents_working)
            time.sleep(0.02)

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    gate = run.pending_gate  # round 2's plan: two coders and two test writers
    room.decide(
        run.id, gate.id, VERA, decision="approve", note="ok",
        seen_sha256=gate.content_sha256, replacements=None,
    )  # fmt: skip
    done.set()
    watcher.join(5)
    assert run.pending_gate is not None and run.pending_gate.gate_id == "master:plan:3:1"
    assert max(seen, default=0) == 4
