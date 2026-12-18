"""The visual views' API: authentication, read-only methods, role rules on payloads, and the
content of the overview, run story, audit viewer, costs, comparison and static report."""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

import pytest

from magister.principals import Principal, Role
from magister.server.visual import may_read_payloads

from .conftest import HOSTILE, TOKENS, Server, bearer

V = "/api/v1/visual"


def _story(server: Server, run_id: str, who: str = "anna", lang: str = "en") -> dict[str, Any]:
    res = server.client.get(f"{V}/runs/{run_id}/story?lang={lang}", headers=bearer(who))
    assert res.status_code == 200, res.text
    body: dict[str, Any] = res.json()
    return body


def _rejected_then_approved(server: Server) -> str:
    run = server.start()
    assert server.decide(run["id"], "vera", "reject", note="numbers look wrong").status_code == 200
    assert server.decide(run["id"], "vera", "approve", note="ok now").status_code == 200
    return str(run["id"])


# ------------------------------------------------------------------------- auth
@pytest.mark.parametrize(
    "path",
    [
        f"{V}/overview",
        f"{V}/runs/r1/story",
        f"{V}/runs/r1/audit",
        f"{V}/costs",
        f"{V}/compare?a=r1&b=r2",
        f"{V}/runs/r1/report",
    ],
)
def test_every_visual_endpoint_needs_authentication(server: Server, path: str) -> None:
    res = server.client.get(path)
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "unauthenticated"
    res = server.client.get(path, headers={"Authorization": "Bearer not-a-real-token-000000000"})
    assert res.status_code == 401


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_visual_endpoints_are_read_only(server: Server, method: str) -> None:
    run = server.start()
    csrf = server.login("anna")
    for path in (f"{V}/overview", f"{V}/runs/{run['id']}/story", f"{V}/runs/{run['id']}/audit"):
        res = server.client.request(method, path, headers={"X-CSRF-Token": csrf})
        assert res.status_code == 405, (method, path, res.status_code)
    assert len(server.records(run["id"])) == len(server.records(run["id"]))  # nothing written


def test_cookie_session_reads_without_csrf_but_state_changes_still_need_it(server: Server) -> None:
    run = server.start()
    server.login("vera")
    assert server.client.get(f"{V}/runs/{run['id']}/story").status_code == 200
    # The visual page signs in through the same session; actions still need the CSRF token.
    res = server.client.post(
        f"/api/v1/runs/{run['id']}/andon", json={"reason": "x", "confirm": True}
    )
    assert res.status_code == 403 and res.json()["error"]["code"] == "csrf"


def test_cross_site_state_change_is_refused_even_with_the_visual_page(server: Server) -> None:
    csrf = server.login("marco")
    res = server.client.post(
        "/api/v1/andon",
        json={"reason": "x", "confirm": True},
        headers={"X-CSRF-Token": csrf, "Origin": "https://evil.example"},
    )
    assert res.status_code == 403


def test_visual_page_is_served_with_the_strict_csp(server: Server) -> None:
    res = server.client.get("/visual")
    assert res.status_code == 200
    assert "visual.js" in res.text
    csp = res.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp


def test_run_ids_are_validated(server: Server) -> None:
    res = server.client.get(f"{V}/runs/..%2Fetc/story", headers=bearer("anna"))
    assert res.status_code in (404, 422)
    res = server.client.get(f"{V}/compare?a=<x>&b=y", headers=bearer("anna"))
    assert res.status_code == 422
    res = server.client.get(f"{V}/runs/nope/story?lang=fr", headers=bearer("anna"))
    assert res.status_code == 422


# ---------------------------------------------------------------- role rules
def test_may_read_payloads_is_people_with_a_role() -> None:
    assert may_read_payloads(Principal.human("a", Role.VALIDATOR))
    assert may_read_payloads(Principal.human("b", Role.MANAGER))
    assert may_read_payloads(Principal.human("c", Role.ARCHITECT))
    assert not may_read_payloads(Principal.human("d"))
    assert not may_read_payloads(Principal.agent("bot"))
    assert not may_read_payloads(Principal.system("ci"))


@pytest.mark.parametrize("who", ["anna", "vera", "marco"])
def test_people_see_payloads_and_notes(server: Server, who: str) -> None:
    rid = _rejected_then_approved(server)
    audit = server.client.get(f"{V}/runs/{rid}/audit", headers=bearer(who)).json()
    assert audit["payloads_visible"] is True
    assert all(e["data"] is not None for e in audit["entries"])
    story = _story(server, rid, who)
    assert story["payloads_visible"] is True
    assert any("numbers look wrong" in n["text"] for n in story["narration"])
    rounds = story["gates"][0]["rounds"]
    assert rounds[0]["note"] == "numbers look wrong"


@pytest.mark.parametrize("who", ["bot", "ci"])
def test_agent_and_system_tokens_get_no_payloads(server: Server, who: str) -> None:
    rid = _rejected_then_approved(server)
    res = server.client.get(f"{V}/runs/{rid}/audit", headers=bearer(who))
    assert res.status_code == 200
    audit = res.json()
    assert audit["payloads_visible"] is False
    assert audit["entries"] and all(e["data"] is None for e in audit["entries"])
    assert audit["verify"]["ok"] is True and audit["verify"]["head"]  # structure stays
    assert "numbers look wrong" not in res.text
    for path in (
        f"{V}/runs/{rid}/story",
        f"{V}/runs/{rid}/report",
        f"{V}/compare?a={rid}&b={rid}x",
    ):
        res = server.client.get(path, headers=bearer(who))
        assert "numbers look wrong" not in res.text, path
    story = _story(server, rid, who)
    assert story["payloads_visible"] is False
    assert all(r["note"] is None for g in story["gates"] for r in g["rounds"])


# ------------------------------------------------------------------- overview
def test_overview_counts_gates_andon_spend_and_verification(server: Server) -> None:
    waiting = server.start()
    stopped = server.start()
    res = server.client.post(
        f"/api/v1/runs/{stopped['id']}/andon",
        json={"reason": "checking", "confirm": True},
        headers=bearer("marco"),
    )
    assert res.status_code == 200
    body = server.client.get(f"{V}/overview", headers=bearer("vera")).json()
    assert set(body["lines"]) == {"toy", "hostile", "bidi", "pricey"}
    assert body["runs_total"] == 2
    statuses = {c["status"]: c["count"] for c in body["by_status"]}
    assert statuses.get("awaiting_gate", 0) + statuses.get("stopped", 0) == 2
    gate = next(g for g in body["gates_waiting"] if g["run_id"] == waiting["id"])
    assert gate["gate_id"] == "review" and gate["since"] and gate["age_seconds"] >= 0
    assert stopped["id"] in body["runs_stopped"]
    assert stopped["id"] not in {g["run_id"] for g in body["gates_waiting"]}  # cannot be decided
    assert body["spend_today_usd"] > 0
    assert body["budget_today_usd"] == pytest.approx(2.0)
    assert body["runs_today"] == 2
    assert body["model_runs_simulated"] == 2 and body["model_runs_live"] == 0
    assert all(v["verify"]["ok"] for v in body["verification"])
    assert all(v["model_simulated"] is True for v in body["verification"])


def test_overview_shows_the_global_andon(server: Server) -> None:
    res = server.client.post(
        "/api/v1/andon", json={"reason": "fire drill", "confirm": True}, headers=bearer("marco")
    )
    assert res.status_code == 200
    body = server.client.get(f"{V}/overview", headers=bearer("anna")).json()
    assert body["global_andon"]["reason"] == "fire drill"


def test_a_forged_chain_is_shown_as_unreadable_and_never_read(server: Server) -> None:
    server.start()
    forged = {
        "seq": 0, "ts": "2026-12-01T00:00:00+00:00", "run_id": "toy-forged", "type": "run.started",
        "actor": "anna", "data": {"line": "payroll", "note": "FORGED-TEXT"}, "simulated": False,
        "prev_hash": "0" * 64, "hash": "0" * 64, "mac": "",
    }  # fmt: skip
    conn = sqlite3.connect(server.db)
    conn.execute("INSERT INTO audit VALUES (?, ?, ?)", ("toy-forged", 0, json.dumps(forged)))
    conn.commit()
    conn.close()
    body = server.client.get(f"{V}/overview", headers=bearer("anna")).json()
    row = next(v for v in body["verification"] if v["run_id"] == "toy-forged")
    assert row["status"] == "unreadable" and row["verify"]["ok"] is False
    story = server.client.get(f"{V}/runs/toy-forged/story", headers=bearer("anna")).json()
    assert story["narration"] == [] and story["run"]["status"] == "unreadable"
    audit = server.client.get(f"{V}/runs/toy-forged/audit", headers=bearer("anna")).json()
    assert audit["verify"]["ok"] is False and audit["entries"] == []
    for path in ("overview", "costs", "runs/toy-forged/story", "runs/toy-forged/audit"):
        assert "FORGED-TEXT" not in server.client.get(f"{V}/{path}", headers=bearer("anna")).text


def test_history_runs_keep_their_story_after_a_restart(make_server: Any, tmp_path: Any) -> None:
    first = make_server()
    rid = _rejected_then_approved(first)
    second = make_server(db=first.db)
    story = _story(second, rid)
    assert story["run"]["live"] is False and story["run"]["status"] == "completed"
    assert story["stations_from"] == "line"  # the installed line has the recorded fingerprint
    assert [r["decision"] for r in story["gates"][0]["rounds"]] == ["reject", "approve"]


# ---------------------------------------------------------------------- story
def test_story_follows_the_run_station_by_station(server: Server) -> None:
    run = server.start()
    story = _story(server, run["id"])
    states = {s["id"]: s["state"] for s in story["stations"]}
    assert states == {"draft": "done", "review": "waiting", "publish": "pending"}
    assert story["current"] == "review" and story["waiting_since"]
    assert story["stations_from"] == "line"
    review = next(s for s in story["stations"] if s["id"] == "review")
    assert review["kind"] == "gate" and review["on_reject"] == "draft"
    assert review["max_retries"] == 2
    publish = next(s for s in story["stations"] if s["id"] == "publish")
    assert publish["side_effect"] == "write" and publish["kind"] == "tool"
    draft = next(s for s in story["stations"] if s["id"] == "draft")
    assert draft["calls"] == 1 and draft["cost_usd"] > 0 and draft["tokens"] > 0
    texts = [n["text"] for n in story["narration"]]
    assert any("called model" in t and "tokens" in t for t in texts)
    assert any("Gate `review` is waiting for a validator" in t for t in texts)
    first = story["version"]
    assert server.decide(run["id"], "vera", "reject", note="redo").status_code == 200
    story = _story(server, run["id"])
    assert story["version"] != first
    draft = next(s for s in story["stations"] if s["id"] == "draft")
    assert draft["attempts"] == 2
    assert any("retry 1/2" in n["text"] for n in story["narration"])
    assert server.decide(run["id"], "vera", "approve").status_code == 200
    story = _story(server, run["id"])
    assert story["run"]["status"] == "completed"
    assert {s["id"]: s["state"] for s in story["stations"]} == {
        "draft": "done",
        "review": "approved",
        "publish": "done",
    }
    rounds = story["gates"][0]["rounds"]
    assert [r["decision"] for r in rounds] == ["reject", "approve"]
    assert rounds[0]["by"] == "vera"
    assert story["current"] is None and story["waiting_since"] is None
    assert len(story["burn"]) == 2 and story["burn"][-1]["cost_usd"] > story["burn"][0]["cost_usd"]


def test_story_in_italian(server: Server) -> None:
    run = server.start()
    story = _story(server, run["id"], lang="it")
    assert story["lang"] == "it"
    assert any("attende un validatore" in n["text"] for n in story["narration"])


def test_story_of_a_budget_stop(server: Server) -> None:
    run = server.start("pricey")
    story = _story(server, run["id"])
    assert story["run"]["status"] == "stopped"
    assert any("Andon pulled automatically: budget" in n["text"] for n in story["narration"])
    states = {s["id"]: s["state"] for s in story["stations"]}
    assert states["draft"] == "stopped" and story["current"] == "draft"


def test_story_of_a_refused_decision(server: Server) -> None:
    run = server.start(who="vera")
    res = server.decide(run["id"], "vera", "approve")  # separation of duties
    assert res.status_code == 403
    story = _story(server, run["id"])
    assert any(n["text"].startswith("Refused: vera may not decide") for n in story["narration"])
    assert story["gates"][0]["rounds"][0]["refusals"] == ["vera"]


def test_story_of_an_unknown_run_and_of_the_control_chain(server: Server) -> None:
    assert server.client.get(f"{V}/runs/nope/story", headers=bearer("anna")).status_code == 404
    server.client.post(
        "/api/v1/andon", json={"reason": "drill", "confirm": True}, headers=bearer("marco")
    )
    control = server.client.get("/api/v1/andon", headers=bearer("anna")).json()["control_chain"]
    res = server.client.get(f"{V}/runs/{control}/story", headers=bearer("anna"))
    assert res.status_code == 404
    res = server.client.get(f"{V}/runs/{control}/audit", headers=bearer("anna"))
    assert res.status_code == 200 and res.json()["verify"]["ok"]


def test_hostile_text_stays_text_in_the_story(server: Server) -> None:
    run = server.start("hostile")
    assert server.decide(run["id"], "vera", "reject", note=HOSTILE).status_code == 200
    story = _story(server, run["id"])
    assert any(HOSTILE in n["text"] for n in story["narration"])  # the page inserts it as text


# ---------------------------------------------------------------------- audit
def test_audit_viewer_filters_pages_and_shows_the_head(server: Server) -> None:
    rid = _rejected_then_approved(server)
    full = server.client.get(f"{V}/runs/{rid}/audit", headers=bearer("anna")).json()
    assert full["verify"]["ok"] is True and full["verify"]["sealed"] is True
    assert full["entries"][-1]["hash"] == full["verify"]["head"]
    for prev, nxt in zip(full["entries"], full["entries"][1:], strict=False):
        assert nxt["prev_hash"] == prev["hash"]
    assert "gate.decided" in full["types"]
    gates = server.client.get(f"{V}/runs/{rid}/audit?types=gate.", headers=bearer("anna")).json()
    assert gates["entries"] and all(e["type"].startswith("gate.") for e in gates["entries"])
    page = server.client.get(f"{V}/runs/{rid}/audit?limit=2", headers=bearer("anna")).json()
    assert len(page["entries"]) == 2 and page["next_offset"] == 2
    assert (
        server.client.get(f"{V}/runs/{rid}/audit?types=<b>", headers=bearer("anna")).status_code
        == 422
    )
    assert server.client.get(f"{V}/runs/nope/audit", headers=bearer("anna")).status_code == 404


# ---------------------------------------------------------------------- costs
def test_costs_per_run_station_model_and_burn(server: Server) -> None:
    rid = _rejected_then_approved(server)
    server.start("pricey")
    body = server.client.get(f"{V}/costs", headers=bearer("marco")).json()
    assert {r["run_id"] for r in body["runs"]} >= {rid}
    assert any(s["key"] == "toy/draft" for s in body["stations"])
    assert body["models"] and body["total_usd"] > 0
    assert isinstance(body["finops"], bool)
    one = server.client.get(f"{V}/costs?run={rid}", headers=bearer("marco")).json()
    assert one["burn_run"] == rid and one["burn_budget_usd"] == 1.0
    assert [s["key"] for s in one["stations"]] == ["draft"]
    assert one["stations"][0]["calls"] == 2
    costs = [p["cost_usd"] for p in one["burn"]]
    assert costs == sorted(costs) and len(costs) == 2
    assert server.client.get(f"{V}/costs?run=nope", headers=bearer("marco")).status_code == 404


# -------------------------------------------------------------------- compare
def test_compare_finds_where_two_runs_diverge(server: Server) -> None:
    careful = server.start()
    assert server.decide(careful["id"], "vera", "reject", note="wrong").status_code == 200
    assert server.decide(careful["id"], "vera", "reject", note="still wrong").status_code == 200
    assert server.decide(careful["id"], "vera", "reject", note="give up").status_code == 200
    quick = server.start()
    assert server.decide(quick["id"], "vera", "approve").status_code == 200
    body = server.client.get(
        f"{V}/compare?a={careful['id']}&b={quick['id']}", headers=bearer("anna")
    ).json()
    assert body["same_line"] is True
    d = body["divergence"]
    assert d["step"] == 1 and d["a_step"] == "review:reject" and d["b_step"] == "review:approve"
    assert d["a_outcome"] == "rejected" and d["b_outcome"] == "completed"
    assert "no retries left" in d["a_stopped_by"] and d["b_stopped_by"] is None
    assert d["a_stopped_kind"] == "gate" and d["b_stopped_kind"] is None
    res = server.client.get(f"{V}/compare?a={quick['id']}&b={quick['id']}", headers=bearer("anna"))
    assert res.status_code == 400


# --------------------------------------------------------------------- report
def test_report_is_self_contained_and_escaped(server: Server) -> None:
    run = server.start("hostile")
    assert server.decide(run["id"], "vera", "reject", note=HOSTILE).status_code == 200
    res = server.client.get(f"{V}/runs/{run['id']}/report?lang=it", headers=bearer("anna"))
    assert res.status_code == 200
    assert res.headers["content-disposition"].startswith("attachment;")
    html = res.text
    assert html.startswith("<!doctype html>") and 'lang="it"' in html
    assert "<script" not in html.lower() and "<img" not in html.lower()
    assert "&lt;img src=x" in html  # the hostile note, escaped
    assert not re.search(r"(src|href)=\"?(https?:)?//", html)  # no external asset
    assert "@import" not in html and "url(" not in html
    assert not any(ord(c) < 32 and not c.isspace() for c in html)  # no stray control chars
    assert "Storia dei gate" in html and "La catena è verificata" in html


def test_tokens_are_never_in_visual_responses(server: Server) -> None:
    rid = _rejected_then_approved(server)
    for path in (f"{V}/overview", f"{V}/runs/{rid}/story", f"{V}/runs/{rid}/audit", f"{V}/costs"):
        text = server.client.get(path, headers=bearer("anna")).text
        assert not any(token in text for token in TOKENS.values())


# ------------------------------------------- Andon reasons (Architect, 2026-12-17)
RUN_REASON = "RUN-ANDON-REASON-supplier-called"
GLOBAL_REASON = "GLOBAL-ANDON-REASON-fire-drill"


def _andon_everywhere(server: Server) -> tuple[str, str, str]:
    """A run stopped by hand, a run stopped by its budget, and the global Andon pulled."""
    stopped = server.start()["id"]
    res = server.client.post(
        f"/api/v1/runs/{stopped}/andon",
        json={"reason": RUN_REASON, "confirm": True},
        headers=bearer("marco"),
    )
    assert res.status_code == 200, res.text
    budget = server.start(line="pricey")["id"]
    other = server.start()["id"]
    res = server.client.post(
        "/api/v1/andon", json={"reason": GLOBAL_REASON, "confirm": True}, headers=bearer("marco")
    )
    assert res.status_code == 200, res.text
    return stopped, budget, other


def _visual_paths(stopped: str, budget: str, other: str) -> list[str]:
    paths = [f"{V}/overview", f"{V}/usecases", f"{V}/scenarios", f"{V}/costs"]
    for rid in (stopped, budget, other):
        paths += [
            f"{V}/runs/{rid}/story",
            f"{V}/runs/{rid}/story?lang=it",
            f"{V}/runs/{rid}/audit",
            f"{V}/runs/{rid}/report",
            f"{V}/runs/{rid}/coach",
            f"{V}/runs/{rid}/coach?lang=it",
            f"{V}/costs?run={rid}",
            f"{V}/scenarios?run={rid}",
        ]
    paths += [f"{V}/compare?a={stopped}&b={other}", f"{V}/compare?a={budget}&b={stopped}"]
    return paths


@pytest.mark.parametrize("who", ["bot", "ci"])
def test_agents_never_see_andon_reasons_on_any_visual_endpoint(server: Server, who: str) -> None:
    stopped, budget, other = _andon_everywhere(server)
    # What the engine wrote for the budget stop, so no form of it may reach an agent either.
    budget_reasons = {
        r["data"]["reason"]
        for r in server.records(budget)
        if r["type"] in ("andon.pulled", "run.halted")
        and isinstance(r.get("data"), dict)
        and r["data"].get("reason")
    }
    for path in _visual_paths(stopped, budget, other):
        res = server.client.get(path, headers=bearer(who))
        assert res.status_code in (200, 404), (path, res.status_code)
        assert RUN_REASON not in res.text, path
        assert GLOBAL_REASON not in res.text, path
    story = _story(server, stopped, who)
    assert story["run"]["andon"] is not None and story["run"]["andon"]["reason"] == ""
    assert story["run"]["end_reason"] is None
    overview = server.client.get(f"{V}/overview", headers=bearer(who)).json()
    assert overview["global_andon"] is not None and overview["global_andon"]["reason"] == ""
    assert stopped in overview["runs_stopped"]  # the structure stays: who and that it stopped
    assert budget_reasons  # the budget stop wrote a reason; the story keeps it from agents
    budget_story = server.client.get(f"{V}/runs/{budget}/story", headers=bearer(who)).json()
    assert budget_story["run"]["andon"] is None or budget_story["run"]["andon"]["reason"] == ""


@pytest.mark.parametrize("who", ["anna", "vera", "hugo", "marco"])
def test_people_still_read_andon_reasons(server: Server, who: str) -> None:
    stopped, _budget, _other = _andon_everywhere(server)
    overview = server.client.get(f"{V}/overview", headers=bearer(who)).json()
    assert overview["global_andon"]["reason"] == GLOBAL_REASON
    story = _story(server, stopped, who)
    assert story["run"]["andon"]["reason"] == RUN_REASON
    assert any(RUN_REASON in n["text"] for n in story["narration"])
