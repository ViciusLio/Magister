"""Run inputs in the Control Room (ADR 0026): the raw-bytes upload route, starting a run with
uploads, the document shown at the gate, required seen/unseen coverage, the edit bound."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from magister import LineDef, SimulatedLLM, StationContext
from magister.hosting import LineSpec, RunBundle

from .conftest import BASE, MakeServer, Server, bearer, toy_lines

TRIAGE = """
name: triage_toy
version: 1
budget_usd: 1.0
run_inputs: {max_files: 2, max_input_bytes: 200000, max_extracted_bytes: 150000,
             intake_station: intake}
stations:
  - {id: intake, kind: tool, handler: intake, side_effect: read}
  - {id: triage, kind: agent, handler: triage, inputs: [intake]}
  - {id: review, kind: gate, reviews: [triage], on_reject: triage, max_retries: 1}
  - {id: done, kind: tool, handler: done, inputs: [triage], side_effect: write}
"""


def triage_spec() -> LineSpec:
    def build(workspace: Path) -> RunBundle:
        def intake(ctx: StationContext) -> dict[str, Any]:
            docs = ctx.initial["run_inputs"]
            return {"document": {"files": [{"name": d["name"], "text": d["text"]} for d in docs]}}

        def triage(ctx: StationContext) -> dict[str, Any]:
            reply = ctx.llm.complete(system="You triage.", prompt="triage")
            return {"plan": {"proposed_activities": [reply.text], "open_questions": []}}

        def done(ctx: StationContext) -> dict[str, Any]:
            return {"ok": True}

        return RunBundle(
            handlers={"intake": intake, "triage": triage, "done": done},
            llm=SimulatedLLM({"triage": ["read the brief"] * 3}),
            initial={},
        )

    return LineSpec(
        name="triage_toy",
        title="Triage toy",
        description="A toy line that takes uploaded files.",
        line=LineDef.from_yaml(TRIAGE),
        simulated=True,
        build=build,
    )


def lines() -> dict[str, LineSpec]:
    return {**toy_lines(), "triage_toy": triage_spec()}


def upload(
    srv: Server,
    data: bytes,
    *,
    name: str = "brief.md",
    line: str = "triage_toy",
    who: str = "marco",
    content_type: str = "text/markdown",
) -> Any:
    return srv.client.post(
        "/api/v1/uploads",
        params={"line": line, "name": name},
        content=data,
        headers={**bearer(who), "Content-Type": content_type},
    )


def start(srv: Server, ids: list[str], who: str = "marco", **extra: Any) -> Any:
    return srv.client.post(
        "/api/v1/runs",
        json={"line": "triage_toy", "uploads": ids, **extra},
        headers=bearer(who),
    )


def started_run(srv: Server, text: str = "# Brief\nBuild a shed.") -> dict[str, Any]:
    res = upload(srv, text.encode())
    assert res.status_code == 201, res.text
    run = start(srv, [res.json()["upload_id"]])
    assert run.status_code == 201, run.text
    body: dict[str, Any] = run.json()
    return body


def test_a_line_shows_what_it_accepts(make_server: MakeServer) -> None:
    srv = make_server(lines=lines())
    listed = {x["name"]: x for x in srv.client.get("/api/v1/lines", headers=bearer("marco")).json()}
    accepts = listed["triage_toy"]["run_inputs"]
    assert accepts["max_files"] == 2 and accepts["max_extracted_bytes"] == 150_000
    assert {"txt", "md", "csv"} <= set(accepts["formats"])
    assert listed["toy"]["run_inputs"] is None


def test_upload_then_start_records_the_inputs(make_server: MakeServer) -> None:
    srv = make_server(lines=lines())
    res = upload(srv, b"# Brief\r\nBuild a shed.")
    assert res.status_code == 201, res.text
    up = res.json()
    assert up["format"] == "md" and up["text_bytes"] == len(b"# Brief\nBuild a shed.")
    assert up["upload_id"].startswith("up-")
    run = start(srv, [up["upload_id"]])
    assert run.status_code == 201, run.text
    run_id = run.json()["id"]
    started = srv.records(run_id)[0]
    (manifest,) = started["data"]["inputs"]
    assert manifest["raw_sha256"] == up["raw_sha256"] and manifest["supplied_by"] == "marco"
    assert "text" not in manifest
    raw_file = srv.workspace / run_id / "inputs" / up["raw_sha256"]
    assert (
        raw_file.read_bytes() == b"# Brief\r\nBuild a shed."
    )  # the exact bytes, outside the chain


def test_an_upload_is_single_use_and_personal(make_server: MakeServer) -> None:
    srv = make_server(lines=lines())
    uid = upload(srv, b"hello").json()["upload_id"]
    # Someone else cannot use it, nor burn it.
    assert start(srv, [uid], who="anna").status_code == 404
    assert start(srv, [uid]).status_code == 201
    assert start(srv, [uid]).status_code == 404  # used


def test_refusals_at_upload(make_server: MakeServer) -> None:
    srv = make_server(lines=lines())
    bad = upload(srv, b"a\x00b")
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "input_refused"
    assert upload(srv, b"x", line="toy").json()["error"]["code"] == "input_refused"
    assert upload(srv, b"x", name="a.exe").status_code == 400
    assert upload(srv, b"x", who="bot").status_code == 403  # an agent starts no runs
    assert upload(srv, b"x" * 200_001).status_code == 413  # the route's own cap


def test_the_upload_route_has_its_own_cap_and_others_keep_theirs(make_server: MakeServer) -> None:
    srv = make_server(lines=lines())
    big = (
        b"x" * 150_000
    )  # within the line's limit; the JSON below is above the 256 KiB of the other routes
    assert upload(srv, big, name="a.txt", content_type="text/plain").status_code == 201
    res = srv.client.post(
        "/api/v1/runs",
        content=json.dumps({"line": "toy", "pad": "x" * 300_000}),
        headers={**bearer("marco"), "Content-Type": "application/json"},
    )
    assert res.status_code == 413


def test_start_needs_the_files_the_line_asks_for(make_server: MakeServer) -> None:
    srv = make_server(lines=lines())
    res = start(srv, [])
    assert res.status_code == 400 and "at least 1" in res.text
    ids = [upload(srv, f"doc {i}".encode()).json()["upload_id"] for i in range(3)]
    assert "at most 2" in start(srv, ids).text


def test_the_document_is_shown_at_the_gate_and_coverage_is_required(
    make_server: MakeServer,
) -> None:
    srv = make_server(lines=lines())
    run_id = started_run(srv)["id"]
    gate = srv.gate(run_id)
    (doc,) = [a for a in gate["context"] if a["run_input"]]
    assert doc["station_id"] == "intake" and "Build a shed." in doc["content"]
    assert doc["bindable"]
    missing = srv.decide(run_id, "vera", "approve")
    assert missing.status_code == 409 and "must be listed" in missing.text
    both = srv.decide(
        run_id,
        "vera",
        "approve",
        seen_context_sha256={doc["id"]: doc["content_sha256"]},
        unseen_context=[doc["id"]],
    )
    assert both.status_code == 409
    ok = srv.decide(
        run_id, "vera", "approve", seen_context_sha256={doc["id"]: doc["content_sha256"]}
    )
    assert ok.status_code == 200, ok.text
    decided = next(r for r in srv.records(run_id) if r["type"] == "gate.decided")
    assert decided["data"]["seen_context_sha256"] == {doc["id"]: doc["content_sha256"]}


def test_a_large_document_is_recorded_as_not_read_in_full(make_server: MakeServer) -> None:
    srv = make_server(lines=lines())
    run_id = started_run(srv, "word " * 14_000)["id"]  # 70 KB: above what a gate shows
    gate = srv.gate(run_id)
    (doc,) = [a for a in gate["context"] if a["run_input"]]
    assert doc["content"] is None
    ok = srv.decide(run_id, "vera", "approve", unseen_context=[doc["id"]])
    assert ok.status_code == 200, ok.text
    decided = next(r for r in srv.records(run_id) if r["type"] == "gate.decided")
    assert decided["data"]["unseen_context"] == [doc["id"]]


def test_the_uploader_decides_no_gate_of_the_run(make_server: MakeServer) -> None:
    srv = make_server(lines=lines())
    res = upload(srv, b"brief", who="anna")
    run = start(srv, [res.json()["upload_id"]], who="anna")
    assert run.status_code == 201, run.text
    run_id = run.json()["id"]
    doc = next(a for a in srv.gate(run_id, "anna")["context"] if a["run_input"])
    denied = srv.decide(
        run_id, "anna", "approve", seen_context_sha256={doc["id"]: doc["content_sha256"]}
    )
    assert denied.status_code == 403


def test_a_gate_edit_is_bounded(make_server: MakeServer) -> None:
    srv = make_server(lines=lines(), max_edit_bytes=1024)
    run_id = srv.start("toy")["id"]
    gate = srv.gate(run_id)
    aid = gate["artifacts"][0]["id"]
    too_big = srv.decide(
        run_id, "vera", "edit", replacements={aid: json.dumps({"text": "x" * 2000})}
    )
    assert too_big.status_code == 413
    fine = srv.decide(run_id, "vera", "edit", replacements={aid: json.dumps({"text": "short"})})
    assert fine.status_code == 200, fine.text


def test_cross_origin_uploads_are_refused(server: Server) -> None:
    res = server.client.post(
        "/api/v1/uploads",
        params={"line": "toy", "name": "a.txt"},
        content=b"x",
        headers={**bearer("marco"), "Origin": "https://evil.example"},
    )
    assert res.status_code == 403
    assert BASE.startswith("https://")


def test_files_waiting_for_a_slot_hold_their_share_of_the_quota(make_server: MakeServer) -> None:
    # Security review, item 1: the quota is reserved when checked, not only once extracted.
    from magister.server import room as room_module

    srv = make_server(lines=lines())
    room = srv.client.app.state.magister.room  # type: ignore[attr-defined]
    room._reserved["up-waiting"] = ("anna", room_module.MAX_PENDING_UPLOAD_BYTES)
    res = upload(srv, b"# brief\n")
    assert res.status_code == 429, res.text
    room._reserved.clear()
    for _ in range(4):  # 2 x max_files for one person, reserved or held
        room._reserved[f"up-{_}"] = ("marco", 1)
    assert upload(srv, b"# brief\n").status_code == 429
    assert upload(srv, b"# brief\n", who="anna").status_code == 201
    assert len(room._reserved) == 4  # her reservation was released once stored
