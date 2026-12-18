"""ADR 0008 in the Control Room: hosted runs are decided by real people, history chains are read
with `run_provenance`, and a line with a real model is refused (hosted lines are simulated-only)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from magister import AuditRecord, LineDef, SqliteAuditStore, StationContext
from magister.hosting import LineSpec, RunBundle
from magister.llm import LLMResponse

from .conftest import TOY, MakeServer, bearer

FIXTURE = Path(__file__).parent.parent / "data" / "pre_adr0008_chains.jsonl"


class RealModel:
    """Looks like a provider adapter: BudgetAware and not declared simulated."""

    provider = "openai"

    def estimate_max_cost_usd(self, *, system: str, prompt: str) -> float:
        return 0.01

    def remaining_budget_usd(self) -> float | None:
        return 1.0

    def complete_bounded(
        self, *, system: str, prompt: str, station_id: str, max_cost_usd: float | None
    ) -> LLMResponse:
        raise AssertionError("must not be called")

    def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse:
        raise AssertionError("must not be called")


def _live_spec() -> LineSpec:
    def build(workspace: Path) -> RunBundle:
        def draft(ctx: StationContext) -> dict[str, Any]:
            return {"text": ctx.llm.complete(system="s", prompt="p").text}

        return RunBundle(
            handlers={"draft": draft, "publish": lambda ctx: {"ok": True}},
            llm=RealModel(),
            initial={},
        )

    return LineSpec(
        name="paid",
        title="Paid line",
        description="A line with a real model.",
        line=LineDef.from_yaml(TOY),
        simulated=False,
        build=build,
    )


def test_lines_and_runs_say_model_simulated_people_real(make_server: MakeServer) -> None:
    server = make_server()
    lines = server.client.get("/api/v1/lines", headers=bearer("anna")).json()
    toy = next(line for line in lines if line["name"] == "toy")
    assert (toy["simulated"], toy["model_simulated"], toy["people_simulated"]) == (
        False,
        True,
        False,
    )
    run = server.start()
    assert run["model_simulated"] is True and run["people_simulated"] is False
    assert run["simulated"] is False and run["provenance_declared"] is True
    gates = server.client.get("/api/v1/gates", headers=bearer("vera")).json()
    assert gates[0]["model_simulated"] is True and gates[0]["people_simulated"] is False


def test_a_line_with_a_real_model_is_refused_and_nothing_is_recorded(
    make_server: MakeServer,
) -> None:
    server = make_server(lines={"paid": _live_spec()})
    res = server.client.post("/api/v1/runs", json={"line": "paid"}, headers=bearer("marco"))
    assert res.status_code == 409
    assert "simulated models only" in res.json()["error"]["message"]
    assert server.store.run_ids() == []
    assert list(server.workspace.iterdir()) == []  # the workspace was removed


def test_history_reads_old_and_new_chains(make_server: MakeServer, tmp_path: Path) -> None:
    db = tmp_path / "history.db"
    store = SqliteAuditStore(db)
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        store.append(AuditRecord.from_json(line))
    store.close()
    first = make_server(db=db)
    new = first.start()  # a run of this process, then "restart" the server on the same db
    second = make_server(db=db)
    runs = {r["id"]: r for r in second.client.get("/api/v1/runs", headers=bearer("anna")).json()}
    old_room, old_live, recent = runs["old-control-room"], runs["old-live"], runs[new["id"]]
    assert old_room["status"] == "completed" and old_room["provenance_declared"] is False
    # The old chain says simulated: true, but real people decided: an undeclared chain is never
    # shown as a rehearsal, and its people are assumed real (review finding 2).
    assert old_room["simulated"] is False and old_room["people_simulated"] is False
    assert old_room["model_simulated"] is True
    assert old_live["simulated"] is False and old_live["model_simulated"] is False
    assert old_live["people_simulated"] is False and old_live["provenance_declared"] is False
    assert recent["live"] is False and recent["provenance_declared"] is True
    assert recent["model_simulated"] is True and recent["people_simulated"] is False
    verify = second.client.get("/api/v1/audit/verify", headers=bearer("anna")).json()
    assert all(item["ok"] for item in verify["items"])
