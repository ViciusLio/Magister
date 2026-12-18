"""The factory floor: a run drawn as work places, and everyone at work now across runs.
Read only and built from the audit chain and the line definition (no new engine data)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from magister import LineDef, SimulatedLLM, StationContext
from magister.hosting import LineSpec, RunBundle
from magister.server.floor import FLOOR_STATE, ROLE, worker
from magister.server.guide import USECASE_FILE, load_use_case_file
from magister.server.visual_models import Floor

from .conftest import TOY, MakeServer, Server, bearer, toy_lines
from .test_tips import STATIC, _keys

V = "/api/v1/visual"
ROOT = Path(__file__).resolve().parents[2]


def _floor(server: Server, run_id: str, who: str = "vera", lang: str = "en") -> dict[str, Any]:
    res = server.client.get(f"{V}/runs/{run_id}/floor?lang={lang}", headers=bearer(who))
    assert res.status_code == 200, res.text
    body: dict[str, Any] = res.json()
    return body


def _station(floor: dict[str, Any], sid: str) -> dict[str, Any]:
    return next(s for s in floor["stations"] if s["id"] == sid)


def test_the_floor_needs_authentication_and_is_read_only(server: Server) -> None:
    run = server.start()
    path = f"{V}/runs/{run['id']}/floor"
    assert server.client.get(path).status_code == 401
    assert server.client.get(f"{V}/floor").status_code == 401
    csrf = server.login("anna")
    assert server.client.post(path, headers={"X-CSRF-Token": csrf}).status_code == 405
    assert server.client.get(f"{V}/runs/nope/floor", headers=bearer("anna")).status_code == 404


def test_each_station_is_a_work_place_built_from_the_audit(server: Server) -> None:
    run = server.start(who="marco")
    floor = _floor(server, run["id"])
    assert [s["id"] for s in floor["stations"]] == ["draft", "review", "publish"]
    draft = _station(floor, "draft")
    assert draft["kind"] == "agent" and draft["floor_state"] == "done"
    assert draft["model"] == {"provider": "simulated", "model": "sim-1", "tier": "default"}
    assert draft["calls"] == 1 and draft["tokens_in"] > 0 and draft["tokens_out"] > 0
    assert draft["cost_usd"] > 0
    records = server.records(run["id"])
    proposed = [r["data"] for r in records if r["type"] == "artifact.proposed"]
    assert len(proposed) == 2  # the toy agent hands over a text and its feedback
    assert draft["produced"] == [
        {"id": d["artifact"], "sha256": d["content_sha256"]} for d in proposed
    ]
    assert draft["role"] == ROLE["en"]["agent"]
    review = _station(floor, "review")
    assert review["kind"] == "gate" and review["current"] and review["floor_state"] == "deciding"
    assert review["inputs"] == ["draft"] and review["model"] is None
    publish = _station(floor, "publish")
    assert publish["floor_state"] == "idle" and publish["role"] == ROLE["en"]["tool_write"]
    assert {(h["source"], h["target"]) for h in floor["handoffs"]} == {
        ("draft", "review"),
        ("draft", "publish"),
    }
    into_review = next(h for h in floor["handoffs"] if h["target"] == "review")
    assert into_review["artifacts"] == [d["artifact"] for d in proposed]
    assert _floor(server, run["id"], lang="it")["stations"][0]["role"] == ROLE["it"]["agent"]


def test_after_the_gate_the_floor_says_who_decided_to_people_only(server: Server) -> None:
    run = server.start(who="marco")
    assert server.decide(run["id"], "vera", "approve", note="fine").status_code == 200
    floor = _floor(server, run["id"], "anna")
    review = _station(floor, "review")
    assert (review["decided_by"], review["decision"]) == ("vera", "approve")
    publish = _station(floor, "publish")
    assert publish["floor_state"] == "done" and publish["received"]
    for who in ("bot", "ci"):
        other = _station(_floor(server, run["id"], who), "review")
        assert other["decided_by"] is None and other["decision"] == "approve"


def _tiered_line() -> LineSpec:
    text = TOY.replace("handler: draft}", "handler: draft, model: small}").replace(
        "name: toy", "name: tiered"
    )

    def build(workspace: Path) -> RunBundle:
        def draft(ctx: StationContext) -> dict[str, Any]:
            return {"text": ctx.llm.complete(system="s", prompt="p").text}

        def publish(ctx: StationContext) -> dict[str, Any]:
            return {}

        return RunBundle(
            handlers={"draft": draft, "publish": publish},
            llm=SimulatedLLM({"draft": ["a", "b", "c"]}),
            initial={},
        )

    return LineSpec(
        name="tiered",
        title="Tiered line",
        description="A station on the small tier.",
        line=LineDef.from_yaml(text),
        simulated=True,
        build=build,
    )


def test_a_running_station_is_the_one_at_work(server: Server) -> None:
    # A simulated station finishes at once, so take a real floor and set the agent running,
    # as the story reports it while its model call is in flight.
    assert FLOOR_STATE["running"] == "working"
    run = server.start(who="marco")
    floor = Floor.model_validate(_floor(server, run["id"]))
    stations = [
        s.model_copy(update={"floor_state": "working", "current": True})
        if s.id == "draft"
        else s.model_copy(update={"current": False})
        for s in floor.stations
    ]
    at_work = worker(floor.model_copy(update={"stations": stations}))
    assert at_work is not None and at_work.station == "draft" and at_work.kind == "agent"
    assert at_work.floor_state == "working"
    idle = [s.model_copy(update={"current": False}) for s in floor.stations]
    assert worker(floor.model_copy(update={"stations": idle})) is None


def test_a_station_on_a_model_tier_shows_that_model(make_server: MakeServer) -> None:
    srv = make_server(lines={**toy_lines(), "tiered": _tiered_line()})
    run = srv.start(line="tiered", who="marco")
    draft = _station(_floor(srv, run["id"]), "draft")
    assert draft["model"] == {"provider": "simulated", "model": "sim-1:small", "tier": "small"}
    plain = _station(_floor(srv, srv.start(who="marco")["id"]), "draft")
    assert plain["model"]["tier"] == "default" and plain["model"]["model"] == "sim-1"


def test_at_work_now_counts_runs_not_parallel_stations(server: Server) -> None:
    empty = server.client.get(f"{V}/floor", headers=bearer("vera")).json()
    assert empty == {
        "active_runs": 0,
        "agents_working": 0,
        "tools_working": 0,
        "gates_waiting": 0,
        "workers": [],
    }
    first, second = server.start(who="marco"), server.start(who="anna")
    now = server.client.get(f"{V}/floor?lang=it", headers=bearer("vera")).json()
    assert now["active_runs"] == 2 and now["gates_waiting"] == 2
    assert {w["run_id"] for w in now["workers"]} == {first["id"], second["id"]}
    # One work place per run: a run works in sequence.
    assert all(w["station"] == "review" and w["kind"] == "gate" for w in now["workers"])
    assert server.decide(first["id"], "vera", "approve").status_code == 200
    after = server.client.get(f"{V}/floor", headers=bearer("bot")).json()
    assert after["active_runs"] == 1 and [w["run_id"] for w in after["workers"]] == [second["id"]]


PACKS = ("data", "hr", "pm", "spec")


@pytest.mark.parametrize("pack", PACKS)
def test_every_station_of_a_hosted_line_has_a_role_sentence(pack: str) -> None:
    (path,) = list((ROOT / "packs" / pack / "src").glob(f"*/{USECASE_FILE}"))
    case = load_use_case_file(path)
    work: set[str] = set()
    for line_file in path.parent.glob("*.line.yaml"):
        stations = yaml.safe_load(line_file.read_text("utf-8"))["stations"]
        work |= {s["id"] for s in stations if s.get("kind") != "gate"}
    for lang in ("en", "it"):
        assert set(case.roles[lang]) == work, (lang, set(case.roles[lang]) ^ work)


def test_floor_strings_exist_in_both_languages_and_the_page_shows_it() -> None:
    en, it = _keys(STATIC / "i18n.js", "en"), _keys(STATIC / "i18n.js", "it")
    floor = {k for k in en if k.startswith("fl_")}
    assert floor and floor == {k for k in it if k.startswith("fl_")}
    for key in floor:
        assert set(re.findall(r"\{[a-z_]+\}", en[key])) == set(
            re.findall(r"\{[a-z_]+\}", it[key])
        ), key
    code = (STATIC / "app.js").read_text(encoding="utf-8")
    used = {k for k in re.findall(r'"(fl_[a-z0-9_]+)"', code) if not k.endswith("_")}
    dynamic = {f"fl_st_{s}" for s in ("idle", "working", "done", "deciding", "refused", "stopped")}
    dynamic |= {f"fl_kind_{k}" for k in ("agent", "inspector", "tool", "gate")}
    dynamic |= {f"fl_dec_{d}" for d in ("approve", "reject", "edit")}
    assert used <= floor and dynamic <= floor, sorted((used | dynamic) - floor)
    assert 'id: "floor"' in code and 'id: "at-work"' in code and 'id: "to-floor"' in code
    # Honest about sequence: the page never claims stations of one run work in parallel.
    assert "one after another" in en["fl_intro"] and "una dopo l'altra" in it["fl_intro"]
    assert "several runs" in en["fl_now_note"]
