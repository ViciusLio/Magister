"""The full happy path through the HTTP API on the data pack's hosted retail line."""

from __future__ import annotations

import json
from typing import Any

import pytest

from magister.hosting import discover_lines

from .conftest import MakeServer, Server, bearer

pytest.importorskip("magister_data")

REFUNDS_NOTE = (
    "Rule R5 drops every negative amount, but those rows are refunds: keep them and flag them."
)


def _gate(server: Server, run_id: str) -> dict[str, Any]:
    return server.gate(run_id, "vera")


def test_retail_line_is_discovered_through_the_entry_point() -> None:
    lines, problems = discover_lines()
    assert "retail_sales" in lines, problems
    spec = lines["retail_sales"]
    assert spec.simulated and spec.line.name == "retail_sales_consolidation"


def test_happy_path_on_the_retail_line(make_server: MakeServer) -> None:
    lines, _ = discover_lines()
    server = make_server(lines={"retail_sales": lines["retail_sales"]})
    run = server.start("retail_sales", who="anna")
    rid = run["id"]
    assert run["status"] == "awaiting_gate"
    # ADR 0008: simulated model, real people, so not a rehearsal.
    assert (run["simulated"], run["model_simulated"], run["people_simulated"]) == (
        False,
        True,
        False,
    )
    assert run["pending_gate"]["gate_id"] == "gate_profile"

    assert server.decide(rid, "vera", "approve", note="profile is right").status_code == 200

    gate = _gate(server, rid)
    assert gate["gate_id"] == "gate_rules"
    rules = json.loads(gate["artifacts"][0]["content"])
    assert any(r["op"] == "drop_negative_amounts" for r in rules["ruleset"]["rules"])
    res = server.decide(rid, "vera", "reject", note=REFUNDS_NOTE)
    assert res.status_code == 200 and res.json()["status"] == "awaiting_gate"

    gate = _gate(server, rid)
    assert gate["gate_id"] == "gate_rules"
    revised = json.loads(gate["artifacts"][0]["content"])
    ops = [r["op"] for r in revised["ruleset"]["rules"]]
    assert "drop_negative_amounts" not in ops and "flag_refunds" in ops
    assert server.decide(rid, "vera", "approve", note="refunds kept").status_code == 200

    gate = _gate(server, rid)
    assert gate["gate_id"] == "gate_publish"
    verdict = gate["artifacts"][0]
    assert verdict["station_kind"] == "inspector"
    assert verdict["ai_generated"] and verdict["advisory"]  # labelled AI-generated and advisory
    context = {a["station_id"]: a for a in gate["context"]}
    assert context["generate_tests"]["advisory"] and context["generate_tests"]["content"]
    assert "transform" not in context  # shown with what catalogue will read instead
    assert json.loads(verdict["content"])["verdict"] == "pass"
    # ADR 0009: the page shows what catalogue (write) will act on, in full, and binds it.
    assert [(e["station_id"], e["side_effect"], e["pending"]) for e in gate["side_effects"]] == [
        ("catalogue", "write", [])
    ]
    acts_on = {a["station_id"]: a for a in gate["acts_on"]}
    assert set(acts_on) == {"ingest", "propose_rules", "transform", "reconcile"}
    assert all(a["content"] is not None for a in acts_on.values())
    dataset = json.loads(acts_on["transform"]["content"])
    assert dataset["staged_file"]["name"] == "sales_clean.csv" and dataset["row_count"] > 0
    assert json.loads(acts_on["reconcile"]["content"])["ok"] is True
    seen_context = {a["id"]: a["content_sha256"] for a in gate["acts_on"]}
    res = server.decide(
        rid,
        "vera",
        "approve",
        note="publish",
        seen_context_sha256={"transform.dataset.v1": "0" * 64},
    )
    assert res.status_code == 409 and "changed since" in res.json()["error"]["message"]
    res = server.decide(rid, "vera", "approve", note="publish", seen_context_sha256=seen_context)
    assert res.status_code == 200 and res.json()["status"] == "completed"

    published = server.workspace / rid / "published"
    assert (published / "catalogue.json").is_file() and (published / "sales_clean.csv").is_file()
    verify = server.client.get(f"/api/v1/runs/{rid}/audit/verify", headers=bearer("marco"))
    body = verify.json()
    assert body["ok"] and body["sealed"] and body["anchored"] and body["keyed"]
    detail = server.client.get(f"/api/v1/runs/{rid}", headers=bearer("marco")).json()
    decisions = [r for r in detail["timeline"] if r["type"] == "gate.decided"]
    assert [(d["actor"], d["data"]["decision"]) for d in decisions] == [
        ("vera", "approve"),
        ("vera", "reject"),
        ("vera", "approve"),
        ("vera", "approve"),
    ]
    assert {c["station"] for c in detail["costs"]} >= {"profile", "propose_rules", "inspect"}
    assert not any(r["simulated"] for r in detail["timeline"])
    started = detail["timeline"][0]["data"]
    assert started["model_simulated"] is True and started["people_simulated"] is False
    assert decisions[-1]["data"]["seen_context_sha256"] == seen_context
    catalogue = next(
        r
        for r in detail["timeline"]
        if r["type"] == "station.started" and r["data"]["station"] == "catalogue"
    )
    assert set(catalogue["data"]["consumed"]) == set(seen_context)  # what it read was seen
    assert "seen_context_sha256" not in decisions[0]["data"]  # the test helper sent none


def test_an_unrelated_note_fails_the_simulated_revision(make_server: MakeServer) -> None:
    lines, _ = discover_lines()
    server = make_server(lines={"retail_sales": lines["retail_sales"]})
    rid = server.start("retail_sales", who="anna")["id"]
    server.decide(rid, "vera", "approve")
    res = server.decide(rid, "vera", "reject", note="I do not like it")
    assert res.status_code == 200 and res.json()["status"] == "failed"
    assert server.client.get(f"/api/v1/runs/{rid}/audit/verify", headers=bearer("vera")).json()[
        "ok"
    ]
