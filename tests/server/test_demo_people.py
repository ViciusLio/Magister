"""A simulated second person in demo mode (ADR 0020, Architect, 2026-12-17): the engine decides
as the demo person with every check, the record says so, and it is refused outside demo mode."""

from __future__ import annotations

import types
from typing import Any

import pytest

from magister.audit import verify_records
from magister.server.demo import DemoMode, enable_demo

from .conftest import AUDIT_KEY, MakeServer, Server, bearer, toy_lines
from .test_guide import _loopback, _stamp_line

D = "/api/v1/demo"


def _demo(server: Server) -> Any:
    enable_demo(server.client.app, DemoMode(port=8000))  # type: ignore[arg-type]
    return _loopback(server)


def _simulate(client: Any, rid: str, who: str, **body: Any) -> Any:
    request = client.get(f"/api/v1/runs/{rid}/gate", headers=bearer("vera")).json()["request_id"]
    return client.post(f"{D}/runs/{rid}/gates/{request}/simulate", json=body, headers=bearer(who))


def _decisions(server: Server, rid: str) -> list[Any]:
    return [r for r in server.store.records(rid) if r.type == "gate.decided"]


def test_refused_without_demo_mode(server: Server) -> None:
    rid = server.start(who="anna")["id"]
    local = _loopback(server)
    res = _simulate(local, rid, "anna", behaviour="careful")
    assert res.status_code == 404
    assert local.get(f"{D}/runs/{rid}/gate/people", headers=bearer("anna")).status_code == 404
    assert _decisions(server, rid) == []


def test_refused_off_loopback_for_agents_and_with_another_identity_provider(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = _demo(server)  # before the start: only a demo run takes a simulated person
    rid = server.start(who="anna")["id"]
    assert _simulate(server.client, rid, "anna", behaviour="careful").status_code == 403
    assert _simulate(local, rid, "bot", behaviour="careful").status_code == 403
    state = server.client.app.state.magister  # type: ignore[attr-defined]
    other = types.SimpleNamespace(identity=types.SimpleNamespace(provider="trusted_header"))
    monkeypatch.setattr(state, "config", other)
    res = _simulate(local, rid, "anna", behaviour="careful")
    assert res.status_code == 403 and "token identity provider" in res.text
    assert _decisions(server, rid) == []


def test_the_decision_is_the_demo_persons_and_is_recorded_as_simulated(server: Server) -> None:
    local = _demo(server)
    rid = server.start(who="anna")["id"]  # anna started it: she cannot decide
    people = local.get(f"{D}/runs/{rid}/gate/people", headers=bearer("anna")).json()["people"]
    assert "anna" not in people and people  # a hint only: the engine decides
    res = _simulate(local, rid, "anna", behaviour="careful")
    assert res.status_code == 200, res.text
    out = res.json()
    assert out["person"] == people[0] and out["decision"] == "approve"
    assert out["run"]["simulated_decisions"] == 1 and out["run"]["demo"] is True
    (decided,) = _decisions(server, rid)
    assert decided.actor == people[0]
    assert decided.data["simulated_person"] is True
    assert decided.data["behaviour"] == "careful" and decided.data["requested_by"] == "anna"
    verify_records(server.store.records(rid), key=AUDIT_KEY)
    # Every view says so.
    story = local.get(f"/api/v1/visual/runs/{rid}/story", headers=bearer("anna")).json()
    assert any("(simulated person)" in n["text"] for n in story["narration"])
    rounds = [r for g in story["gates"] for r in g["rounds"] if r["decision"]]
    assert rounds and all(r["simulated"] for r in rounds)
    run = local.get(f"/api/v1/runs/{rid}", headers=bearer("anna")).json()
    assert run["simulated_decisions"] == 1
    scen = local.get("/api/v1/visual/scenarios", params={"run": rid}, headers=bearer("anna"))
    alone = next(s for s in scen.json()["items"] if s["id"] == "alone")
    assert [s["done"] for s in alone["steps"]][:3] == [True, True, True]


def test_separation_of_duties_still_refuses_the_starter_through_this_path(server: Server) -> None:
    local = _demo(server)  # before the start: only a demo run takes a simulated person
    rid = server.start(who="anna")["id"]
    res = _simulate(local, rid, "marco", behaviour="rubber_stamp", person="anna")
    assert res.status_code == 403, res.text  # refused by the engine, as if anna had clicked
    assert _decisions(server, rid) == []
    denied = [r for r in server.store.records(rid) if r.type == "gate.decision_denied"]
    assert denied and denied[-1].actor == "anna"
    assert "separation of duties" in denied[-1].data["reason"]
    # A person without the right to decide is refused by the engine too.
    res = _simulate(local, rid, "anna", behaviour="rubber_stamp", person="marco")
    assert res.status_code == 403 and _decisions(server, rid) == []


def test_reject_needs_no_note_from_the_page_but_records_one(server: Server) -> None:
    local = _demo(server)  # before the start: only a demo run takes a simulated person
    rid = server.start(who="anna")["id"]
    res = _simulate(local, rid, "anna", behaviour="reject", note="The summary is wrong.")
    assert res.status_code == 200, res.text
    (decided,) = _decisions(server, rid)
    assert decided.data["decision"] == "reject" and decided.data["note"] == "The summary is wrong."


def test_careful_rejects_a_failing_check_and_rubber_stamp_does_not(
    make_server: MakeServer,
) -> None:
    server = make_server(lines={**toy_lines(), "stamp": _stamp_line()})
    local = _demo(server)
    careful = server.start("stamp", who="anna")["id"]
    assert _simulate(local, careful, "anna", behaviour="careful").json()["decision"] == "approve"
    out = _simulate(local, careful, "anna", behaviour="careful").json()  # gate_spec: report fails
    assert out["decision"] == "reject"
    assert "4 unanswered questions" in out["note"]
    assert out["run"]["status"] == "rejected"
    coach = local.get(f"/api/v1/visual/runs/{careful}/coach", headers=bearer("anna")).json()
    said = " ".join(i["text"] for i in coach["items"])
    assert "(simulated person) rejected at `gate_spec`: The checks fail: 4 unanswered" in said

    stamped = server.start("stamp", who="anna")["id"]
    for _ in range(2):
        assert _simulate(local, stamped, "anna", behaviour="rubber_stamp").status_code == 200
    run = local.get(f"/api/v1/runs/{stamped}", headers=bearer("anna")).json()
    assert run["status"] == "failed"  # the deterministic check still stopped it
    assert run["simulated_decisions"] == 2


def test_alone_is_suggested_with_one_person_signed_in(server: Server) -> None:
    local = _demo(server)
    local.post("/api/v1/session", json={"token": "x"})  # a failed sign-in counts for nothing
    res = local.get("/api/v1/visual/scenarios", headers=bearer("anna"))
    assert res.json()["suggested"] == "alone"
    assert res.json()["items"][0]["id"] == "alone"
    plain = server.client.get("/api/v1/visual/scenarios", headers=bearer("anna")).json()
    assert plain["suggested"] == "alone"  # demo mode is on for the whole app here


# ---------------------------------------------------------------- real browser
def test_a_presenter_alone_lets_vera_decide_from_the_gate_page(tmp_path: Any) -> None:
    import threading
    import time

    import httpx

    uvicorn = pytest.importorskip("uvicorn")
    from magister.audit import SqliteAuditStore
    from magister.server.app import create_app
    from magister.server.config import ServerConfig

    from .conftest import TOKENS, config_data
    from .test_frontend import _browser, _free_port

    store = SqliteAuditStore(tmp_path / "audit.db")
    (tmp_path / "work").mkdir()
    app = create_app(
        ServerConfig.model_validate(config_data()),
        audit_key=AUDIT_KEY,
        store=store,
        lines=toy_lines(),
        workspace_dir=tmp_path / "work",
    )
    enable_demo(app, DemoMode(port=None))
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    base = f"http://127.0.0.1:{port}"
    rid = httpx.post(f"{base}/api/v1/runs", json={"line": "toy"}, headers=bearer("anna")).json()[
        "id"
    ]
    pw, browser = _browser()
    try:
        page = browser.new_page(viewport={"width": 1100, "height": 1000}, locale="en-US")
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(base + "/")
        page.evaluate(
            "localStorage.setItem('magister.lang','en');"
            "localStorage.setItem('magister.intro.seen','1')"
        )
        page.reload()
        page.fill("#token", TOKENS["anna"])
        page.click("button[type=submit]")
        page.wait_for_selector("#tabs:not([hidden])")
        page.goto(f"{base}/#/gates/{rid}")
        box = page.locator("#simulate")
        box.wait_for()
        assert page.locator(".decision-actions button.primary").first.is_disabled()  # still SoD
        page.select_option("#sim-behaviour", "rubber_stamp")
        assert "Let" in page.inner_text("#sim-go") and "(simulated)" in page.inner_text("#sim-go")
        page.click("#sim-go")
        page.wait_for_url(f"**/#/runs/{rid}")
        page.locator(".chip", has_text="simulated decision").first.wait_for()
        assert errors == []
    finally:
        browser.close()
        pw.stop()
        server.should_exit = True
        thread.join(timeout=5)
        store.close()
    decided = [
        r for r in SqliteAuditStore(tmp_path / "audit.db").records(rid) if r.type == "gate.decided"
    ]
    assert decided and decided[0].data["simulated_person"] is True
    assert decided[0].actor != "anna" and decided[0].data["requested_by"] == "anna"
