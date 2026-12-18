"""A run still starting (`engine.start` has not returned: it runs the line until its first gate)
is a live run in every view, never history "interrupted by a restart" (Architect's rehearsal of
#61, with demo pacing: that is the moment the presenter is looking)."""

from __future__ import annotations

import threading
import time
from typing import Any

from magister.server.demo import DemoMode, enable_demo

from .conftest import MakeServer, bearer
from .test_guide import _loopback


def test_a_starting_run_shows_as_running_in_the_list_the_detail_and_the_floor(
    make_server: MakeServer,
) -> None:
    server = make_server(demo_pace_ms=600)
    enable_demo(server.client.app, DemoMode(port=8000))  # type: ignore[arg-type]
    local = _loopback(server)
    started: dict[str, Any] = {}

    def start() -> None:
        res = local.post("/api/v1/runs", json={"line": "toy"}, headers=bearer("marco"))
        started["res"] = res

    thread = threading.Thread(target=start, daemon=True)
    thread.start()
    seen: dict[str, Any] = {}
    deadline = time.monotonic() + 10
    while thread.is_alive() and time.monotonic() < deadline:
        runs = local.get("/api/v1/runs", headers=bearer("anna")).json()
        mine = [r for r in runs if r["line"] == "toy"]
        if mine:
            rid = mine[0]["id"]
            detail = local.get(f"/api/v1/runs/{rid}", headers=bearer("anna"))
            floor = local.get(f"/api/v1/visual/runs/{rid}/floor", headers=bearer("anna"))
            story = local.get(f"/api/v1/visual/runs/{rid}/story", headers=bearer("anna"))
            if thread.is_alive():  # still starting while all four were read
                seen = {"list": mine[0], "detail": detail, "floor": floor, "story": story}
                break
        time.sleep(0.02)
    thread.join(10)
    assert started["res"].status_code == 201, started["res"].text
    assert seen, "the run was never seen while it was starting"
    for summary in (seen["list"], seen["detail"].json()):
        assert summary["status"] == "running" and summary["live"] is True
        assert summary["line_title"] == "Toy line toy"
        assert summary["end_reason"] is None and summary["started_at"]
    assert seen["floor"].status_code == 200 and seen["story"].status_code == 200
    assert seen["story"].json()["run"]["status"] == "running"
    # Once it reaches its gate, the same run waits for a person.
    rid = started["res"].json()["id"]
    after = local.get(f"/api/v1/runs/{rid}", headers=bearer("anna")).json()
    assert after["status"] == "awaiting_gate" and after["cost_usd"] > 0
