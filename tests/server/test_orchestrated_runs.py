"""An orchestrated line (ADR 0025) in the Control Room: the gate page of an internal plan gate,
the end gate with every message of the closure (each with who wrote it), and the floor."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from magister import SimulatedLLM
from magister.hosting import LineSpec, RunBundle

from ..test_orchestration import handlers, line, script
from .conftest import MakeServer, bearer

V = "/api/v1/visual"


def _spec() -> LineSpec:
    def build(workspace: Path) -> RunBundle:
        return RunBundle(handlers=handlers(), llm=SimulatedLLM(script()), initial={})

    return LineSpec(
        name="orch",
        title="Orchestrated toy",
        description="A tool master and its workers.",
        line=line(),
        simulated=True,
        build=build,
    )


def test_people_decide_plans_and_the_whole_change_in_the_control_room(
    make_server: MakeServer,
) -> None:
    server = make_server(lines={"orch": _spec()})
    run = server.start("orch")
    plan = server.gate(run["id"], "vera")
    assert plan["gate_id"] == "master:plan:1:1"
    assert plan["reviews"] == ["master"] and plan["side_effects"] == []
    (art,) = plan["artifacts"]
    assert art["station_id"] == "master:orch" and art["station_kind"] == "tool"
    assert server.decide(run["id"], "vera", "approve").status_code == 200
    assert server.gate(run["id"], "vera")["gate_id"] == "master:plan:2:1"
    assert server.decide(run["id"], "vera", "approve").status_code == 200
    end = server.gate(run["id"], "anna")
    assert end["gate_id"] == "gate_architect"
    kinds: dict[str, set[str]] = {}
    for a in end["artifacts"]:
        kinds.setdefault(a["station_kind"], set()).add(a["id"])
    # The bundle, the master's plans and tasks (tool), the workers' results (agent) and the
    # supervisor's verdicts (inspector, advisory).
    assert set(kinds) == {"tool", "agent", "inspector"}
    verdicts = [a for a in end["artifacts"] if a["station_kind"] == "inspector"]
    assert verdicts and all(a["advisory"] and a["ai_generated"] for a in verdicts)
    # The page shows the closure collapsed and sends back what the person opened.
    closure = end["closure"]
    assert len(closure) == len(end["artifacts"]) - 1  # all but the bundle
    bundle = [a["id"] for a in end["artifacts"] if a["id"] not in closure]
    res = server.decide(run["id"], "anna", "approve", opened=[*bundle, closure[0]])
    assert res.status_code == 200, res.text
    decided = [r for r in server.records(run["id"]) if r["type"] == "gate.decided"][-1]
    assert sorted(decided["data"]["unopened"]) == sorted(closure[1:])
    floor: dict[str, Any] = server.client.get(
        f"{V}/runs/{run['id']}/floor", headers=bearer("vera")
    ).json()
    (orch,) = floor["orchestrations"]
    assert [len(w["tasks"]) for w in orch["waves"]] == [2, 1]
    assert next(s for s in floor["stations"] if s["id"] == "master")["attempts"] == 1
