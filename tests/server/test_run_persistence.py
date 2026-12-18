"""The Control Room with `persist_runs` (ADR 0013): a restart of the app keeps live runs.

Each "restart" builds a new app, with new stores, on the same database file and workspace
folder. The old app is dropped without its shutdown hooks, as after a crash.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from magister import SqliteAuditStore, verify_records
from magister.hosting import LineSpec, RunBundle, discover_lines
from magister.server.app import create_app
from magister.server.config import ServerConfig
from magister.state import SqliteRunStateStore

from .conftest import AUDIT_KEY, BASE, Server, _toy_spec, bearer, config_data

REFUNDS_NOTE = "Rule R5 drops negative amounts, but those rows are refunds: keep and flag them."


def _resumable(spec: LineSpec) -> LineSpec:
    """The conftest toy line, able to resume runs (its build ignores existing files)."""

    def resume(workspace: Path, llm: Any) -> RunBundle:
        assert llm is None  # a simulated line gets no adapter from the host
        return spec.build(workspace)

    return dataclasses.replace(spec, resume=resume)


def _lines() -> dict[str, LineSpec]:
    toy = _resumable(_toy_spec("toy", answers=["first draft", "second draft", "third draft"]))
    stuck = _toy_spec("stuck", answers=["a", "b", "c"])  # no resume
    return {"toy": toy, "stuck": stuck}


class Site:
    def __init__(self, tmp_path: Path) -> None:
        self.db = tmp_path / "audit.db"
        self.workspace = tmp_path / "work"
        self.workspace.mkdir()
        self.closers: list[Any] = []

    def boot(self, lines: dict[str, LineSpec] | None = None) -> Server:
        cfg = ServerConfig.model_validate(
            config_data(persist_runs=True, workspace_dir=str(self.workspace))
        )
        store = SqliteAuditStore(self.db)
        state = SqliteRunStateStore(self.db)
        self.closers += [store.close, state.close]
        app = create_app(
            cfg,
            audit_key=AUDIT_KEY,
            store=store,
            lines=_lines() if lines is None else lines,
            workspace_dir=self.workspace,
            state_store=state,
        )
        return Server(TestClient(app, base_url=BASE), self.db, self.workspace, store)


@pytest.fixture
def site(tmp_path: Path) -> Iterator[Site]:
    s = Site(tmp_path)
    yield s
    for close in s.closers:
        close()


def _run(server: Server, run_id: str) -> dict[str, Any]:
    res = server.client.get(f"/api/v1/runs/{run_id}", headers=bearer("anna"))
    assert res.status_code == 200, res.text
    body: dict[str, Any] = res.json()
    return body


def _verify(server: Server, run_id: str) -> dict[str, Any]:
    res = server.client.get(f"/api/v1/runs/{run_id}/audit/verify", headers=bearer("anna"))
    assert res.status_code == 200, res.text
    body: dict[str, Any] = res.json()
    return body


def test_persist_runs_needs_an_explicit_workspace() -> None:
    with pytest.raises(ValidationError, match="persist_runs needs workspace_dir"):
        ServerConfig.model_validate(config_data(persist_runs=True))
    assert ServerConfig.model_validate(config_data()).persist_runs is False  # off by default


def test_a_pending_gate_is_decided_after_a_restart(site: Site) -> None:
    first = site.boot()
    rid = first.start("toy")["id"]
    request = first.gate(rid)["request_id"]

    second = site.boot()  # the first app is gone
    me = second.client.get("/api/v1/session", headers=bearer("vera")).json()
    assert me["run_state_persisted"] is True
    run = _run(second, rid)
    assert run["live"] is True and run["status"] == "awaiting_gate"
    assert run["pending_gate"]["request_id"] == request
    assert [q["run_id"] for q in second.client.get("/api/v1/gates", headers=bearer("vera")).json()]
    res = second.decide(rid, "vera", "approve", note="fine")
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "completed"
    assert (site.workspace / rid / "published.txt").read_text() == "first draft"
    verify = _verify(second, rid)
    assert verify["ok"] and verify["sealed"] and verify["anchored"]
    types = [r["type"] for r in _run(second, rid)["timeline"]]
    assert "run.restored" in types and "station.interrupted" not in types


def test_the_global_andon_is_still_pulled_after_a_restart(site: Site) -> None:
    first = site.boot()
    rid = first.start("toy")["id"]
    res = first.client.post(
        "/api/v1/andon", json={"reason": "incident", "confirm": True}, headers=bearer("marco")
    )
    assert res.status_code == 200, res.text

    second = site.boot()
    state = second.client.get("/api/v1/andon", headers=bearer("vera")).json()
    assert state["global_andon"]["reason"] == "incident"
    assert _run(second, rid)["status"] == "stopped"
    blocked = second.decide(rid, "vera", "approve", note="x")
    assert blocked.status_code == 409
    res = second.client.post(
        "/api/v1/andon/release",
        json={"reason": "closed", "confirm": True},
        headers=bearer("marco"),
    )
    assert res.status_code == 200, res.text
    assert second.decide(rid, "vera", "approve", note="ok").json()["status"] == "completed"


def test_a_line_that_cannot_resume_ends_its_runs_at_restart(site: Site) -> None:
    first = site.boot()
    rid = first.start("stuck")["id"]
    second = site.boot()
    run = _run(second, rid)
    assert run["live"] is False and run["status"] == "failed"
    assert "cannot resume runs after a restart" in (run["end_reason"] or "")
    assert _verify(second, rid)["ok"]
    records = SqliteAuditStore(site.db)
    try:
        verify_records(records.records(rid), key=AUDIT_KEY, require_sealed=True)
    finally:
        records.close()


def test_the_retail_line_survives_a_restart_at_each_gate(site: Site) -> None:
    pytest.importorskip("magister_data")
    found, _ = discover_lines()
    lines = {"retail_sales": found["retail_sales"]}
    server = site.boot(lines)
    rid = server.start("retail_sales", who="anna")["id"]
    steps = [
        ("gate_profile", "approve", "profile is right"),
        ("gate_rules", "reject", REFUNDS_NOTE),  # the simulator revises only after this note
        ("gate_rules", "approve", "refunds kept"),
        ("gate_publish", "approve", "publish"),
    ]
    for gate_id, decision, note in steps:
        server = site.boot(lines)  # restart before every decision
        assert server.gate(rid)["gate_id"] == gate_id
        res = server.decide(rid, "vera", decision, note=note)
        assert res.status_code == 200, res.text
    assert res.json()["status"] == "completed", res.json()["end_reason"]
    verify = _verify(server, rid)
    assert verify["ok"] and verify["sealed"]
    timeline = _run(server, rid)["timeline"]
    assert sum(r["type"] == "run.restored" for r in timeline) == 4


def test_a_demo_run_keeps_its_mark_after_a_restart(site: Site) -> None:
    """ADR 0020 (Architect, 2026-12-17): a run started on a --demo server is marked demo. The
    mark is read back from its run.started record at restore, never from the saved document; and
    the demo.started record on the control chain does not trouble the control chain's restore."""
    from magister.server.demo import DemoMode, enable_demo

    first = site.boot()
    enable_demo(first.client.app, DemoMode())  # type: ignore[arg-type]
    rid = first.start("toy")["id"]
    first.gate(rid)
    assert _run(first, rid)["demo"] is True

    second = site.boot()  # restarted without --demo: the run is still a demo run
    run = _run(second, rid)
    assert run["live"] is True and run["demo"] is True
    andon = second.client.get("/api/v1/andon", headers=bearer("anna")).json()
    assert andon["global_andon"] is None  # the control chain with demo.started restored cleanly
    assert second.decide(rid, "vera", "approve", note="fine").json()["status"] == "completed"
    assert _run(second, rid)["demo"] is True

    third = site.boot()  # a demo server again: the new demo.started joins the reopened chain
    enable_demo(third.client.app, DemoMode())  # type: ignore[arg-type]
    other = third.start("toy")["id"]
    third.gate(other)
    fourth = site.boot()
    assert _run(fourth, other)["demo"] is True
    assert fourth.client.get("/api/v1/andon", headers=bearer("anna")).json()["global_andon"] is None


def test_a_run_started_without_demo_refuses_a_simulated_person_after_a_demo_restart(
    site: Site,
) -> None:
    """Supervisor batch 4: persisted outside demo mode, the server restarted with --demo; the
    run's own record (no demo mark) decides, so the engine refuses the scripted person."""
    from magister.server.demo import DemoMode, enable_demo

    from .test_guide import _loopback

    first = site.boot()
    rid = first.start("toy")["id"]
    assert _run(first, rid)["demo"] is False

    second = site.boot()
    enable_demo(second.client.app, DemoMode(port=8000))  # type: ignore[arg-type]
    local = _loopback(second)
    request = local.get(f"/api/v1/runs/{rid}/gate", headers=bearer("vera")).json()["request_id"]
    res = local.post(
        f"/api/v1/demo/runs/{rid}/gates/{request}/simulate",
        json={"behaviour": "careful"},
        headers=bearer("anna"),
    )
    assert res.status_code == 403, res.text
    assert "demo run with a simulated model" in res.text
    assert not any(r.type == "gate.decided" for r in second.store.records(rid))
