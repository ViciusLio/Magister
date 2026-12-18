"""The factory floor: a run drawn as work places, and everyone at work now across runs.
Read only and built from the audit chain and the line definition (no new engine data)."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from magister import LineDef, SimulatedLLM, StationContext
from magister.audit import AuditRecord
from magister.hosting import LineSpec, RunBundle
from magister.server.floor import FLOOR_STATE, ROLE, build_floor, lanes, line_groups, workers
from magister.server.guide import USECASE_FILE, load_use_case_file
from magister.server.models import RunSummary
from magister.server.visual_models import Floor, RunStory, StationState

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
    station: dict[str, Any] = next(s for s in floor["stations"] if s["id"] == sid)
    return station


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
    # A sequential line: one station per row, nobody in a parallel group.
    assert floor["lanes"] == [["draft"], ["review"], ["publish"]]
    assert all(s["group"] is None for s in floor["stations"]) and floor["agents_working"] == 0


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
    at_work = workers(floor.model_copy(update={"stations": stations}))
    assert [(w.station, w.kind, w.floor_state) for w in at_work] == [("draft", "agent", "working")]
    idle = [s.model_copy(update={"current": False}) for s in floor.stations]
    assert workers(floor.model_copy(update={"stations": idle})) == []


# ----------------------------------------------------------- parallel stations (ADR 0016)
# The engine's parallel groups land on another branch; until then this fixture stands in for a
# due-diligence line where three reviewer agents work at the same time.
REVIEWERS = ("legal", "finance", "tech")


def _rec(seq: int, type_: str, actor: str, **data: Any) -> AuditRecord:
    return AuditRecord(
        seq=seq,
        ts="2026-12-18T10:00:00+00:00",
        run_id="dd-1",
        type=type_,
        actor=actor,
        data=data,
        simulated=True,
        prev_hash="0" * 64,
        hash="0" * 64,
    )


def _station_state(sid: str, kind: str, state: str, current: bool = False) -> StationState:
    return StationState(
        id=sid,
        kind=kind,
        side_effect="read",
        inputs=["ingest"] if sid in REVIEWERS else (list(REVIEWERS) if kind == "gate" else []),
        reviews=list(REVIEWERS) if kind == "gate" else [],
        on_reject=None,
        max_retries=None,
        state=state,
        attempts=1 if state != "pending" else 0,
        calls=0,
        tokens=0,
        cost_usd=0.0,
        current=current,
    )


def _parallel_story() -> RunStory:
    run = RunSummary(
        id="dd-1",
        line="due_diligence",
        line_title="Due diligence",
        live=True,
        status="running",
        simulated=False,
        model_simulated=True,
        people_simulated=False,
        provenance_declared=True,
        model_provider=None,
        model_name=None,
        triggered_by="marco",
        started_at="2026-12-18T10:00:00+00:00",
        cost_usd=0.0,
        budget_usd=0.1,
        andon=None,
        pending_gate=None,
        end_reason=None,
    )
    # A story built for sequential lines marks one station current; the records say more.
    stations = [
        _station_state("ingest", "tool", "done"),
        _station_state("legal", "agent", "running", current=True),
        _station_state("finance", "agent", "done"),
        _station_state("tech", "agent", "pending"),
        _station_state("gate_dd", "gate", "pending"),
    ]
    return RunStory(
        run=run,
        version="v1",
        stations=stations,
        stations_from="line",
        gates=[],
        narration=[],
        current="legal",
        waiting_since=None,
        burn=[],
        payloads_visible=True,
        lang="en",
    )


def _parallel_records(*, records_name_the_group: bool = True) -> list[AuditRecord]:
    """ADR 0016, section 4: `parallel.started`, then branches that interleave (`llm.call` names
    its station), members' `station.started` / `station.finished` carry `parallel: <group>`."""
    member = {"parallel": "reviewers"} if records_name_the_group else {}
    seq = iter(range(100))

    def rec(type_: str, actor: str, **data: Any) -> AuditRecord:
        return _rec(next(seq), type_, actor, **data)

    return [
        rec("run.started", "marco", model_routing={}),
        rec("station.started", "tool:ingest", station="ingest", consumed=[]),
        rec("station.finished", "tool:ingest", station="ingest"),
        rec(
            "parallel.started",
            "magister",
            group="reviewers",
            stations=list(REVIEWERS),
            max_parallel=3,
        ),
        rec("station.started", "agent:legal", station="legal", **member),
        rec("station.started", "agent:finance", station="finance", **member),
        rec("llm.call", "agent:legal", station="legal", tokens_in=10, tokens_out=20),
        rec("station.started", "agent:tech", station="tech", **member),
        rec("llm.call", "agent:finance", station="finance", tokens_in=7, tokens_out=9),
        rec("llm.call", "agent:tech", station="tech", tokens_in=3, tokens_out=4),
        rec("station.finished", "agent:finance", station="finance", **member),
        rec("llm.call", "agent:legal", station="legal", tokens_in=1, tokens_out=2),
    ]


def _floor_of(records: list[AuditRecord], *, status: str = "running", **kw: Any) -> Floor:
    story = _parallel_story()
    story = story.model_copy(update={"run": story.run.model_copy(update={"status": status})})
    return build_floor(story, records, use_case=None, lang="en", detail=True, **kw)


def test_a_parallel_group_sits_side_by_side_and_lights_every_working_station() -> None:
    line = SimpleNamespace(
        stations=[SimpleNamespace(id="ingest", parallel=None)]
        + [SimpleNamespace(id=sid, parallel="reviewers") for sid in REVIEWERS]
        + [SimpleNamespace(id="gate_dd", parallel=None)]
    )
    groups = line_groups(line)
    assert groups == dict.fromkeys(REVIEWERS, "reviewers")
    floor = _floor_of(_parallel_records(records_name_the_group=False), groups=groups)
    assert floor.lanes == [["ingest"], list(REVIEWERS), ["gate_dd"]]
    state = {s.id: (s.floor_state, s.current) for s in floor.stations}
    # Started without a finish: at work, lit, whatever the sequential story said.
    assert state["legal"] == ("working", True) and state["tech"] == ("working", True)
    assert state["finance"] == ("done", False) and state["ingest"] == ("done", False)
    assert floor.agents_working == 2
    assert {w.station for w in workers(floor)} == {"legal", "tech"}
    assert all(w.group == "reviewers" for w in workers(floor))
    assert [g.model_dump() for g in floor.groups] == [
        {
            "group": "reviewers",
            "stations": list(REVIEWERS),
            "max_parallel": 3,
            "outcome": None,
            "failed": None,
        }
    ]


def test_interleaved_calls_are_counted_by_their_station_field() -> None:
    by_id = {s.id: s for s in _floor_of(_parallel_records()).stations}
    assert (by_id["legal"].tokens_in, by_id["legal"].tokens_out) == (11, 22)
    assert (by_id["finance"].tokens_in, by_id["finance"].tokens_out) == (7, 9)
    assert (by_id["tech"].tokens_in, by_id["tech"].tokens_out) == (3, 4)


def test_the_group_comes_from_the_records_without_the_line() -> None:
    floor = _floor_of(_parallel_records())
    assert floor.lanes == [["ingest"], list(REVIEWERS), ["gate_dd"]]
    assert lanes(floor.stations) == floor.lanes


def test_a_failed_sibling_cancels_the_others_and_the_join_says_so() -> None:
    records = _parallel_records()
    n = len(records)
    records += [
        _rec(n, "station.failed", "agent:legal", station="legal", error_type="BadAnswer"),
        _rec(
            n + 1,
            "station.cancelled",
            "agent:tech",
            station="tech",
            reason="sibling_failed:legal",
        ),
        _rec(
            n + 2,
            "parallel.joined",
            "magister",
            group="reviewers",
            outcome="failed",
            finished=["finance"],
            cancelled=["tech"],
            not_started=[],
            failed="legal",
        ),
    ]
    floor = _floor_of(records)
    tech = next(s for s in floor.stations if s.id == "tech")
    assert (tech.floor_state, tech.current, tech.cancelled) == (
        "cancelled",
        False,
        "sibling_failed:legal",
    )
    assert floor.agents_working == 0 and workers(floor) == []
    assert floor.groups[0].outcome == "failed" and floor.groups[0].failed == "legal"


def test_members_not_started_are_queued_until_the_run_is_over() -> None:
    records = _parallel_records()[:5]  # the group started; only legal began (max_parallel 1)
    floor = _floor_of(records)
    state = {s.id: s.floor_state for s in floor.stations}
    assert state["legal"] == "working"
    assert state["finance"] == "queued" and state["tech"] == "queued"
    # Andon: the queued members never started; the join lists them; they stay queued.
    n = len(records)
    stopped = [
        *records,
        _rec(n, "station.cancelled", "agent:legal", station="legal", reason="andon"),
        _rec(
            n + 1,
            "parallel.joined",
            "magister",
            group="reviewers",
            outcome="stopped",
            finished=[],
            cancelled=["legal"],
            not_started=["finance", "tech"],
        ),
    ]
    floor = _floor_of(stopped, status="stopped")
    state = {s.id: s.floor_state for s in floor.stations}
    assert state == {
        "ingest": "done",
        "legal": "cancelled",
        "finance": "queued",
        "tech": "queued",
        "gate_dd": "idle",
    }
    over = _floor_of(stopped, status="failed")
    assert {s.id: s.floor_state for s in over.stations}["finance"] != "queued"


def test_an_ended_run_lights_nothing_even_with_an_open_start() -> None:
    floor = _floor_of(_parallel_records(), status="stopped")
    assert state_of(floor, "tech") == "idle" and floor.agents_working == 1  # the story's own


def state_of(floor: Floor, sid: str) -> str:
    return next(s.floor_state for s in floor.stations if s.id == sid)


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


PACKS = ("data", "hr", "pm", "sdlc", "spec")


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
    # Honest about sequence: stations of one run work one after another unless the line puts
    # them in a parallel group (ADR 0016), and the page says so.
    for text in (en["fl_intro"], en["fl_now_note"]):
        assert "one after another" in text and "parallel group" in text
    for text in (it["fl_intro"], it["fl_now_note"]):
        assert "una dopo l'altra" in text and "gruppo parallelo" in text
    assert "Several runs" in en["fl_now_note"] and 'id: "floor"' in code
    assert "floor.lanes" in code and "floor-parallel" in code and "fl_agents_now" in code


# ------------------------------------------------------------ orchestrations (ADR 0025)
def _orchestrated_run() -> Any:
    from ..test_orchestration import engine, start, through

    eng = engine()
    return through(eng, start(eng))


def test_a_master_shows_its_waves_of_workers_and_their_supervisor() -> None:
    from magister.server.floor import build_orchestrations

    run = _orchestrated_run()
    bounds = {"master": {"max_rounds": 3, "max_tasks": 6, "max_workers": 3}}
    (o,) = build_orchestrations(run.audit.records(), bounds)
    assert (o.station, o.orchestration, o.round, o.tasks, o.max_tasks) == ("master", 1, 2, 3, 6)
    assert [(w.round, [t.kind for t in w.tasks], w.outcome, w.verdict) for w in o.waves] == [
        (1, ["coder", "coder"], "completed", "written"),
        (2, ["reviewer"], "completed", "written"),
    ]
    assert all(t.state == "done" and t.calls == 1 for w in o.waves for t in w.tasks)
    assert (
        o.waves[0].tasks[0].model == "sim-1:large" and o.waves[1].tasks[0].model == "sim-1:review"
    )
    assert o.waves[0].supervisor is not None and o.waves[0].supervisor.task == "r1"
    assert o.messages == 2 + 3 + 3 + 2 + 1  # plans, tasks, results, verdicts, the bundle


def test_workers_at_work_are_lit_and_do_not_count_as_their_masters_attempts() -> None:
    records = _orchestrated_run().audit.records()
    # Cut the chain while round 1's two coders are at work.
    second = next(
        i
        for i, r in enumerate(records)
        if r.type == "station.started" and (r.data.get("worker") or {}).get("task") == "t2"
    )
    cut = records[: second + 1]
    floor = _floor_of(cut, orchestrations={"master": {"max_rounds": 3}})
    (o,) = floor.orchestrations
    assert [t.state for t in o.waves[0].tasks] == ["working", "working"]
    assert floor.agents_working >= 2
    lit = {w.station for w in workers(floor)}
    assert {"master/coder/t1", "master/coder/t2"} <= lit
    # The same chain, over: nothing is at work any more.
    over = _floor_of(cut, status="failed", orchestrations={"master": {"max_rounds": 3}})
    assert [t.state for t in over.orchestrations[0].waves[0].tasks] == ["stopped", "stopped"]


def test_the_story_counts_one_attempt_of_the_master_whatever_its_workers_did() -> None:
    from magister.server.story import build_story

    run = _orchestrated_run()
    story = build_story(_parallel_story().run, run.audit.records(), line=run.line)
    master = next(s for s in story.stations if s.id == "master")
    assert master.attempts == 1 and master.calls == 5  # 3 workers and 2 supervisor calls
