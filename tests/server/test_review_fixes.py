"""Regression tests for the second-model review of the Control Room (M1-M4, L1-L8)."""

from __future__ import annotations

import dataclasses
import json
import logging
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

from .conftest import MakeServer, Server, bearer

ANDON = {"reason": "x", "confirm": True}


def room(server: Server) -> Any:
    return server.client.app.state.magister.room  # type: ignore[attr-defined]


# --------------------------------------------------------------------- M1 flood
def test_refusal_floods_write_a_bounded_number_of_records(server: Server) -> None:
    ids = [server.start()["id"] for _ in range(5)]
    rid = ids[0]
    gate = server.gate(rid)
    before = {i: len(server.store.records(i)) for i in ids}
    for _ in range(100):
        assert (
            server.client.post("/api/v1/andon", json=ANDON, headers=bearer("bot")).status_code
            == 403
        )
        res = server.client.post(
            f"/api/v1/runs/{rid}/gates/{gate['request_id']}/decision",
            json={"decision": "approve", "seen_sha256": {"a": "b"}},
            headers=bearer("bot"),
        )
        assert res.status_code == 403
        assert (
            server.client.post(
                f"/api/v1/runs/{rid}/andon", json=ANDON, headers=bearer("vera")
            ).status_code
            == 403
        )
    # One record per principal, kind and window in the run; none in the other runs.
    assert len(server.store.records(rid)) == before[rid] + 2
    assert all(len(server.store.records(i)) == before[i] for i in ids[1:])
    control = room(server).engine.control_chain_id
    assert sum(r.type == "andon.denied" for r in server.store.records(control)) == 1


def test_timeline_is_paged_oldest_first_and_filterable(server: Server) -> None:
    rid = server.start()["id"]
    server.decide(rid, "vera", "reject", note="again")
    url = f"/api/v1/runs/{rid}"
    full = server.client.get(url, headers=bearer("anna")).json()
    total = full["timeline_total"]
    assert full["timeline"][0]["type"] == "run.started" and full["timeline_next"] is None
    page = server.client.get(url + "?offset=2&limit=3", headers=bearer("anna")).json()
    assert [r["seq"] for r in page["timeline"]] == [2, 3, 4]
    assert page["timeline_next"] == 5 and page["timeline_total"] == total
    gates = server.client.get(url + "?types=gate.", headers=bearer("anna")).json()
    assert {r["type"] for r in gates["timeline"]} == {"gate.requested", "gate.decided"}
    assert server.client.get(url + "?types=<x>", headers=bearer("anna")).status_code == 422
    assert server.client.get(url + "?limit=5000", headers=bearer("anna")).status_code == 422


def test_verify_never_reports_a_false_alarm_while_a_run_is_written(server: Server) -> None:
    rid = server.start()["id"]
    run = room(server).run(rid)
    stop = threading.Event()

    def writer() -> None:
        while not stop.is_set():
            run.audit.append("test.noise", "tester")

    threads = [threading.Thread(target=writer) for _ in range(3)]
    for t in threads:
        t.start()
    try:
        results = [room(server).verify(rid) for _ in range(40)]
    finally:
        stop.set()
        for t in threads:
            t.join()
    assert all(v.ok for v in results), {v.error for v in results}


# --------------------------------------------------------------- L2 run starts
def test_refused_start_prepares_nothing_and_is_logged(
    server: Server, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[Path] = []
    spec = room(server).lines["toy"]
    original = spec.build

    def counting(ws: Path) -> Any:
        calls.append(ws)
        return original(ws)

    room(server).lines["toy"] = dataclasses.replace(spec, build=counting)
    with caplog.at_level(logging.WARNING, logger="magister.server"):
        res = server.client.post("/api/v1/runs", json={"line": "toy"}, headers=bearer("bot"))
    assert res.status_code == 403 and calls == [] and list(server.workspace.iterdir()) == []
    assert "start refused for bot" in caplog.text


def test_active_runs_are_capped(make_server: MakeServer) -> None:
    srv = make_server(max_active_runs=3, max_active_runs_per_principal=2)
    for _ in range(2):
        srv.start(who="ci")
    res = srv.client.post("/api/v1/runs", json={"line": "toy"}, headers=bearer("ci"))
    assert res.status_code == 429 and res.json()["error"]["code"] == "too_many_runs"
    srv.start(who="marco")
    assert (
        srv.client.post("/api/v1/runs", json={"line": "toy"}, headers=bearer("anna")).status_code
        == 429
    )
    # A finished run frees its slot.
    rid = srv.client.get("/api/v1/gates", headers=bearer("vera")).json()[0]["run_id"]
    srv.decide(rid, "vera", "approve")
    srv.start(who="anna")


def test_verify_all_is_paged(server: Server) -> None:
    for _ in range(3):
        server.start()
    page = server.client.get("/api/v1/audit/verify?limit=2", headers=bearer("vera")).json()
    assert len(page["items"]) == 2 and page["total"] == 3 and page["next_offset"] == 2
    rest = server.client.get("/api/v1/audit/verify?offset=2", headers=bearer("vera")).json()
    assert len(rest["items"]) == 1 and rest["next_offset"] is None


# -------------------------------------------------------- L3 persisted history
def _insert(db: Path, run_id: str, seq: int, record: Any) -> None:
    conn = sqlite3.connect(db)
    conn.execute("DROP TRIGGER IF EXISTS audit_sequence")
    conn.execute("INSERT INTO audit VALUES (?, ?, ?)", (run_id, seq, json.dumps(record)))
    conn.commit()
    conn.close()


def test_forged_and_malformed_history_is_shown_as_unreadable(server: Server) -> None:
    server.start()
    forged = {
        "seq": 0, "ts": "2026-12-01T00:00:00+00:00", "run_id": "toy-forged", "type": "run.started",
        "actor": "anna", "data": {"line": "payroll"}, "simulated": False, "prev_hash": "0" * 64,
        "hash": "0" * 64, "mac": "",
    }  # fmt: skip
    _insert(server.db, "toy-forged", 0, forged)
    _insert(server.db, "zz-list", 0, dict(forged, run_id="zz-list", data=[1, 2, 3]))
    _insert(server.db, "zz-junk", 0, {"seq": 0})
    runs = {r["id"]: r for r in server.client.get("/api/v1/runs", headers=bearer("anna")).json()}
    for rid in ("toy-forged", "zz-list", "zz-junk"):
        assert runs[rid]["status"] == "unreadable" and runs[rid]["line"] == "?", rid
        assert runs[rid]["triggered_by"] == "?"
        v = server.client.get(f"/api/v1/runs/{rid}/audit/verify", headers=bearer("anna")).json()
        assert v["ok"] is False
    assert server.client.get("/api/v1/runs/zz-list", headers=bearer("anna")).status_code in (
        200,
        409,
    )
    assert server.client.get("/api/v1/audit/verify", headers=bearer("anna")).status_code == 200


# ------------------------------------------------- L4 the record comes first
def test_a_decision_the_chain_refuses_leaves_the_run_unchanged(server: Server) -> None:
    rid = server.start()["id"]
    n = len(server.store.records(rid))
    _insert(server.db, rid, n, {"seq": n, "foreign": True})  # someone wrote into the chain
    # The store refuses the append (AuditIntegrityError, ADR 0019 contract): a 409, nothing changes
    res = server.decide(rid, "vera", "approve")
    assert res.status_code == 409 and "audit_integrity" in res.text
    run = room(server).run(rid)
    assert {a.status.value for a in run.artifacts.all()} == {"proposed"}
    assert run.pending_gate is not None and run.status.value == "awaiting_gate"


# --------------------------------------------------------------- L5, L8
def test_blank_reasons_are_refused(server: Server) -> None:
    rid = server.start()["id"]
    res = server.client.post(
        f"/api/v1/runs/{rid}/andon",
        json={"reason": "   ", "confirm": True},
        headers=bearer("marco"),
    )
    assert res.status_code == 422
    res = server.client.post(
        f"/api/v1/runs/{rid}/andon",
        json={"reason": "  why  ", "confirm": True},
        headers=bearer("marco"),
    )
    assert res.json()["andon"]["reason"] == "why"


@pytest.mark.parametrize(
    "host",
    ["127.0.0.1:8101@evil.example", "evil.example:80:127.0.0.1", "localhost:abc", "localhost:0",
     "localhost:99999", "[::1]x", "127.0.0.1:"],
)  # fmt: skip
def test_malformed_host_headers_are_refused(server: Server, host: str) -> None:
    assert server.client.get("/healthz", headers={"Host": host}).status_code == 400


def test_the_engine_directory_holds_every_configured_principal(server: Server) -> None:
    directory = room(server).engine._directory
    assert set(directory) == {"anna", "vera", "hugo", "marco", "bot", "ci"}
