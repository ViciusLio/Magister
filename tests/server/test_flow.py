"""Gates, roles, Andon and audit through the HTTP API. The engine decides; the API reports."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import pytest

from .conftest import HOSTILE, MakeServer, Server, bearer


def art(gate: dict[str, Any], name: str) -> dict[str, Any]:
    found: dict[str, Any] = next(a for a in gate["artifacts"] if a["name"] == name)
    return found


def types(server: Server, run_id: str) -> list[str]:
    return [r["type"] for r in server.records(run_id)]


def last_of(server: Server, run_id: str, type_: str) -> dict[str, Any]:
    return [r for r in server.records(run_id) if r["type"] == type_][-1]


# ------------------------------------------------------------------ who decides
def test_a_validator_approves_and_the_run_completes(server: Server) -> None:
    run = server.start()
    assert run["status"] == "awaiting_gate" and run["pending_gate"]["gate_id"] == "review"
    res = server.decide(run["id"], "vera", "approve", note="fine")
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "completed"
    assert (server.workspace / run["id"] / "published.txt").read_text() == "first draft"
    decided = last_of(server, run["id"], "gate.decided")
    assert decided["actor"] == "vera" and decided["data"]["decision"] == "approve"


@pytest.mark.parametrize(
    ("who", "reason"),
    [
        ("bot", "only humans can decide gates"),
        ("ci", "only humans can decide gates"),
        ("marco", "role does not allow deciding gates"),
    ],
)
def test_agents_systems_and_managers_cannot_decide(server: Server, who: str, reason: str) -> None:
    run = server.start(who="anna")
    res = server.decide(run["id"], who, "approve")
    assert res.status_code == 403
    assert res.json()["error"] == {"code": "forbidden", "message": reason}
    denied = last_of(server, run["id"], "gate.decision_denied")
    assert denied["actor"] == who and denied["data"]["reason"] == reason
    assert server.gate(run["id"])["request_id"] == run["pending_gate"]["request_id"]


def test_an_agent_cannot_start_a_run_and_leaves_no_workspace(server: Server) -> None:
    res = server.client.post("/api/v1/runs", json={"line": "toy"}, headers=bearer("bot"))
    assert res.status_code == 403
    assert list(server.workspace.iterdir()) == []


def test_unregistered_principal_is_refused_by_the_engine(server: Server) -> None:
    from magister import PermissionDenied, Principal, Role

    room = server.client.app.state.magister.room  # type: ignore[attr-defined]
    run = server.start()
    with pytest.raises(PermissionDenied, match="not a registered identity"):
        room.decide(
            run["id"],
            run["pending_gate"]["request_id"],
            Principal.human("mallory", Role.VALIDATOR),
            decision="approve",
            note="",
            seen_sha256={},
            replacements=None,
        )


def test_separation_of_duties_is_a_403_with_the_audit_record(server: Server) -> None:
    run = server.start(who="anna")  # an architect may decide gates, but not on their own run
    res = server.decide(run["id"], "anna", "approve")
    assert res.status_code == 403
    assert "separation of duties" in res.json()["error"]["message"]
    denied = last_of(server, run["id"], "gate.decision_denied")
    assert denied["actor"] == "anna" and "separation of duties" in denied["data"]["reason"]
    assert server.decide(run["id"], "vera", "approve").status_code == 200


def test_stale_seen_sha256_is_refused(server: Server) -> None:
    run = server.start()
    gate = server.gate(run["id"])
    aid = gate["artifacts"][0]["id"]
    for seen in ({aid: "0" * 64}, {"other.v1": gate["artifacts"][0]["content_sha256"]}):
        res = server.decide(run["id"], "vera", "approve", seen_sha256=seen)
        assert res.status_code == 409
        assert res.json()["error"]["message"] == "the content changed since the human looked at it"
    assert server.gate(run["id"])["request_id"] == gate["request_id"]  # still pending
    assert "gate.decided" not in types(server, run["id"])


def test_seen_sha256_is_required(server: Server) -> None:
    run = server.start()
    res = server.client.post(
        f"/api/v1/runs/{run['id']}/gates/{run['pending_gate']['request_id']}/decision",
        json={"decision": "approve", "note": ""},
        headers=bearer("vera"),
    )
    assert res.status_code == 422


def test_reject_needs_a_note_and_feeds_it_back(server: Server) -> None:
    run = server.start()
    res = server.decide(run["id"], "vera", "reject", note="  ")
    assert res.status_code == 409 and "note" in res.json()["error"]["message"]
    res = server.decide(run["id"], "vera", "reject", note="too short, redo")
    assert res.status_code == 200 and res.json()["status"] == "awaiting_gate"
    gate = server.gate(run["id"])
    assert json.loads(art(gate, "text")["content"]) == "second draft"
    assert json.loads(art(gate, "feedback")["content"]) == ["too short, redo"]


def test_an_edit_returns_to_the_gate_for_a_second_validator(server: Server) -> None:
    run = server.start()
    gate = server.gate(run["id"])
    aid = art(gate, "text")["id"]
    edited = '"human wording 12345678901234567890"'
    res = server.decide(run["id"], "vera", "edit", note="reworded", replacements={aid: edited})
    assert res.status_code == 200 and res.json()["status"] == "awaiting_gate"
    again = server.gate(run["id"])
    assert again["request_id"] != gate["request_id"]
    new = art(again, "text")
    assert new["edited_by"] == "vera" and new["produced_by"] == "vera"
    assert new["ai_generated"] is False and new["derived_from"] == [aid]
    assert json.loads(new["content"]) == "human wording 12345678901234567890"
    assert [a["name"] for a in again["artifacts"]] == ["text"]  # the other one was approved
    own = server.decide(run["id"], "vera", "approve")
    assert own.status_code == 403 and "own edit" in own.json()["error"]["message"]
    assert last_of(server, run["id"], "gate.decision_denied")["actor"] == "vera"
    res = server.decide(run["id"], "hugo", "approve")
    assert res.status_code == 200 and res.json()["status"] == "completed"
    published = (server.workspace / run["id"] / "published.txt").read_text()
    assert published == "human wording 12345678901234567890"
    assert "artifact.edited" in types(server, run["id"])


@pytest.mark.parametrize(
    "text",
    ["{not json", '{"a": NaN}', '{"a": Infinity}', "[" * 100_000 + "]" * 100_000],
    ids=["syntax", "nan", "infinity", "deep"],
)
def test_invalid_edits_are_refused(server: Server, text: str) -> None:
    run = server.start()
    aid = server.gate(run["id"])["artifacts"][0]["id"]
    res = server.decide(run["id"], "vera", "edit", replacements={aid: text})
    assert res.status_code in (400, 409), res.text
    assert "artifact.edited" not in types(server, run["id"])


def test_edit_replacements_must_target_artifacts_under_review(server: Server) -> None:
    run = server.start()
    res = server.decide(run["id"], "vera", "edit", replacements={"draft.text.v9": "{}"})
    assert res.status_code == 409


# ------------------------------------------------------------------------ Andon
def andon(server: Server, who: str, path: str, **body: Any) -> Any:
    return server.client.post(
        f"/api/v1{path}", json={"reason": "check", "confirm": True, **body}, headers=bearer(who)
    )


def test_andon_stop_and_release_one_run(server: Server) -> None:
    run = server.start()
    rid = run["id"]
    res = andon(server, "vera", f"/runs/{rid}/andon")
    assert res.status_code == 403
    assert last_of(server, rid, "andon.denied")["actor"] == "vera"
    assert (
        server.client.post(
            f"/api/v1/runs/{rid}/andon", json={"reason": "x"}, headers=bearer("marco")
        ).status_code
        == 422
    )  # the confirmation step is part of the API
    res = andon(server, "marco", f"/runs/{rid}/andon")
    assert res.status_code == 200 and res.json()["status"] == "stopped"
    assert res.json()["andon"] == {"reason": "check", "by": "marco", "automatic": False}
    blocked = server.decide(rid, "vera", "approve")
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "andon_pulled"
    assert andon(server, "hugo", f"/runs/{rid}/andon/release").status_code == 403
    res = andon(server, "marco", f"/runs/{rid}/andon/release")
    assert res.status_code == 200 and res.json()["status"] == "awaiting_gate"
    assert server.decide(rid, "vera", "approve").json()["status"] == "completed"
    assert andon(server, "marco", f"/runs/{rid}/andon").status_code == 409  # already ended


def test_global_andon_stops_live_and_new_runs(server: Server) -> None:
    first = server.start()
    assert andon(server, "vera", "/andon").status_code == 403
    # A refused global Andon is written once, in the engine's control chain (review M1).
    control = server.client.get("/api/v1/andon", headers=bearer("vera")).json()["control_chain"]
    assert control and last_of(server, control, "andon.denied")["data"]["scope"] == "global"
    assert "andon.denied" not in types(server, first["id"])
    res = andon(server, "marco", "/andon")
    assert res.status_code == 200
    state = res.json()
    assert state["global_andon"]["by"] == "marco"
    assert [r["status"] for r in state["runs"]] == ["stopped"]
    second = server.start()
    assert second["status"] == "stopped"
    assert server.decide(first["id"], "vera", "approve").status_code == 409
    res = andon(server, "anna", "/andon/release")
    assert res.status_code == 200 and res.json()["global_andon"] is None
    for run in (first, second):
        detail = server.client.get(f"/api/v1/runs/{run['id']}", headers=bearer("vera")).json()
        assert detail["status"] == "awaiting_gate"


def test_budget_stop_needs_extra_budget_to_release(server: Server) -> None:
    run = server.start("pricey")
    rid = run["id"]
    assert run["status"] == "stopped"
    assert run["andon"] == {"reason": "budget_exceeded", "by": "magister", "automatic": True}
    res = andon(server, "marco", f"/runs/{rid}/andon/release")
    assert res.status_code == 409 and "extra_budget_usd" in res.json()["error"]["message"]
    for bad in (0, -1, "NaN", 1e9):
        assert (
            andon(server, "marco", f"/runs/{rid}/andon/release", extra_budget_usd=bad).status_code
            == 422
        )
    res = andon(server, "marco", f"/runs/{rid}/andon/release", extra_budget_usd=1.0)
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "awaiting_gate" and res.json()["budget_usd"] > 1.0
    released = last_of(server, rid, "andon.released")
    assert released["actor"] == "marco" and released["data"]["extra_budget_usd"] == 1.0


# ------------------------------------------------------------------------ XSS
def test_hostile_content_and_notes_travel_as_json_strings(server: Server) -> None:
    run = server.start("hostile")
    res = server.decide(run["id"], "vera", "reject", note=HOSTILE)
    assert res.status_code == 200
    gate = server.client.get(f"/api/v1/runs/{run['id']}/gate", headers=bearer("vera"))
    assert gate.headers["content-type"].startswith("application/json")
    assert gate.headers["x-content-type-options"] == "nosniff"
    artifact = art(gate.json(), "text")
    assert json.loads(artifact["content"]) == HOSTILE
    assert json.loads(art(gate.json(), "feedback")["content"]) == [HOSTILE]
    assert artifact["ai_generated"] is True
    note = last_of(server, run["id"], "gate.decided")["data"]["note"]
    assert note == HOSTILE  # stored verbatim; the page inserts it as text


def test_gate_detail_labels_ai_output_and_hashes(server: Server) -> None:
    run = server.start()
    gate = server.gate(run["id"])
    artifact = art(gate, "text")
    assert artifact["ai_generated"] and not artifact["advisory"] and artifact["intact"]
    import hashlib

    assert hashlib.sha256(artifact["content"].encode()).hexdigest() == artifact["content_sha256"]
    assert gate["triggered_by"] == "marco" and gate["reviews"] == ["draft"]
    queue = server.client.get("/api/v1/gates", headers=bearer("vera")).json()
    assert [(q["run_id"], q["gate_id"]) for q in queue] == [(run["id"], "review")]


# ------------------------------------------------------------------------ audit
def test_verify_endpoint_detects_a_tampered_database(server: Server) -> None:
    run = server.start()
    server.decide(run["id"], "vera", "approve")
    url = f"/api/v1/runs/{run['id']}/audit/verify"
    ok = server.client.get(url, headers=bearer("vera")).json()
    assert ok["ok"] and ok["anchored"] and ok["sealed"] and ok["keyed"] and ok["error"] is None
    conn = sqlite3.connect(server.db)
    conn.execute("DROP TRIGGER audit_no_update")
    row = conn.execute(
        "SELECT seq, record FROM audit WHERE run_id = ? AND record LIKE '%gate.decided%'",
        (run["id"],),
    ).fetchone()
    conn.execute(
        "UPDATE audit SET record = ? WHERE run_id = ? AND seq = ?",
        (row[1].replace('"vera"', '"mallory"'), run["id"], row[0]),
    )
    conn.commit()
    conn.close()
    bad = server.client.get(url, headers=bearer("vera")).json()
    assert bad["ok"] is False and "altered" in bad["error"]
    everything = server.client.get("/api/v1/audit/verify", headers=bearer("vera")).json()
    assert [v["ok"] for v in everything["items"] if v["run_id"] == run["id"]] == [False]
    assert everything["total"] == 1 and everything["next_offset"] is None


def test_verify_catches_truncation_of_a_live_run(server: Server) -> None:
    run = server.start()
    server.decide(run["id"], "vera", "approve")
    conn = sqlite3.connect(server.db)
    conn.execute("DROP TRIGGER audit_no_delete")
    conn.execute(
        "DELETE FROM audit WHERE run_id = ? AND seq = "
        "(SELECT MAX(seq) FROM audit WHERE run_id = ?)",
        (run["id"], run["id"]),
    )
    conn.commit()
    conn.close()
    res = server.client.get(f"/api/v1/runs/{run['id']}/audit/verify", headers=bearer("vera"))
    assert res.json()["ok"] is False


def test_garbage_records_are_reported_not_crashing(server: Server) -> None:
    run = server.start()
    conn = sqlite3.connect(server.db)
    conn.execute("DROP TRIGGER audit_sequence")
    conn.execute("INSERT INTO audit VALUES (?, 99, 'not json')", (run["id"],))
    conn.commit()
    conn.close()
    res = server.client.get(f"/api/v1/runs/{run['id']}/audit/verify", headers=bearer("vera"))
    assert res.status_code == 200 and res.json()["ok"] is False
    assert server.client.get("/api/v1/runs", headers=bearer("vera")).status_code == 200


def test_a_restart_keeps_history_verifiable_but_loses_live_runs(make_server: MakeServer) -> None:
    first = make_server()
    done = first.start()
    first.decide(done["id"], "vera", "approve")
    waiting = first.start()
    second = make_server(db=first.db)  # a new process on the same database
    runs = {r["id"]: r for r in second.client.get("/api/v1/runs", headers=bearer("vera")).json()}
    assert runs[done["id"]]["live"] is False and runs[done["id"]]["status"] == "completed"
    lost = runs[waiting["id"]]
    assert lost["live"] is False and lost["status"] == "interrupted"
    assert "restarted" in lost["end_reason"]
    for rid in (done["id"], waiting["id"]):
        v = second.client.get(f"/api/v1/runs/{rid}/audit/verify", headers=bearer("vera")).json()
        assert v["ok"] and v["anchored"] is False
    detail = second.client.get(f"/api/v1/runs/{waiting['id']}", headers=bearer("vera")).json()
    assert detail["timeline"][0]["type"] == "run.started"
    assert (
        second.client.get(f"/api/v1/runs/{waiting['id']}/gate", headers=bearer("vera")).status_code
        == 404
    )
    assert andon(second, "marco", f"/runs/{waiting['id']}/andon").status_code == 404


def test_run_detail_has_costs_and_timeline(server: Server) -> None:
    run = server.start()
    detail = server.client.get(f"/api/v1/runs/{run['id']}", headers=bearer("marco")).json()
    assert detail["costs"][0]["station"] == "draft" and detail["costs"][0]["calls"] == 1
    assert detail["costs"][0]["model"] == "sim-1"
    assert detail["timeline"][0]["type"] == "run.started" and detail["simulated"] is False
    assert detail["model_simulated"] is True and detail["people_simulated"] is False
    assert not any(r["simulated"] for r in detail["timeline"])  # real people decide here
    lines = server.client.get("/api/v1/lines", headers=bearer("anna")).json()
    assert {line["name"] for line in lines} == {"toy", "hostile", "bidi", "pricey"}
    toy = next(line for line in lines if line["name"] == "toy")
    assert [s["kind"] for s in toy["stations"]] == ["agent", "gate", "tool"]
