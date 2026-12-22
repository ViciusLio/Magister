"""The flagship line `orchestrated_change` (ADR 0025, phase 2; docs/usecases/
factory-that-built-magister.md): the rehearsal round by round, the master's fixed rules, the
pull request built from the approved worker artifacts only, the golden chains, and the worst
case of the use case's bounds table. Runs on every platform: the line runs no model code."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from magister import MemoryAuditStore, verify_records
from magister.engine import RunStatus
from magister.orchestration import MasterView
from magister.vitals import measure

from magister_sdlc.factory import FactoryTicket, plan_round
from magister_sdlc.factory_budget import (
    LIVE_BUDGET_USD,
    REFERENCE_PRICES,
    bounds_table,
    station_bounds,
    worst_case,
)
from magister_sdlc.factory_demo import load_factory_line, main, run_demo, waves
from magister_sdlc.factory_script import TICKET

# (records, head) of each persona's rehearsal: a change to the line, the engine or the script
# changes them, and the change must be deliberate.
GOLDEN: dict[str, tuple[int, str]] = {
    "careful": (135, "d886e11cfd92029fd8595ea38ae6603ca4ae96d1a20bce8f8df467a641fd1ecc"),
    "rubberstamp": (135, "4467f2ee630f5b1c2dcc6a1dc7add3fac57721325376bbc1779cbc4a9d73357d"),
}


def _types(run: Any, t: str) -> list[dict[str, Any]]:
    return [r.data for r in run.audit.records() if r.type == t]


def test_the_rehearsal_runs_round_by_round_as_the_use_case_tells(tmp_path: Path) -> None:
    res = run_demo("careful", tmp_path)
    run = res.run
    assert run.status is RunStatus.COMPLETED and res.pr_opened
    verify_records(run.audit.records())
    assert res.log[:3] == [
        "giulia approves master:plan:1:1 (spec_writer, spec_writer)",
        "giulia approves master:plan:2:1 (coder, test_writer, coder, test_writer)",
        "giulia approves master:plan:3:1 (coder, reviewer, reviewer)",
    ]
    assert waves(run) == [
        "master:r1: 2 workers at once (t1, t2)",
        "master:r2: 4 workers at once (t3, t4, t5, t6)",
        "master:r3: 3 workers at once (t7, t8, t9)",
    ]
    # The supervisor's issue on t4 became the fix task t7, and its test replaced t4's file.
    verdicts = [m for m in _types(run, "message.sent") if m["kind"] == "verdict"]
    assert len(verdicts) == 3
    pr = json.loads((res.outbox / "REP-21.pr.json").read_text(encoding="utf-8"))
    files = {c["path"]: c["content"] for c in pr["changes"]}
    assert sorted(files) == sorted(TICKET["allowed_paths"])
    assert "test_an_empty_report_is_only_the_header" in files["tests/test_export.py"]
    assert "not run by the line" in pr["description"]
    # The end gate covered the whole closure, and the careful Architect opened all of it.
    decided = [d for d in _types(run, "gate.decided") if "unopened" in d]
    assert len(decided) == 1 and decided[0]["unopened"] == []
    requested = [g for g in _types(run, "gate.requested") if g.get("closure")]
    assert len(requested[0]["closure"]) == 24  # 3 plans, 9 tasks, 9 results, 3 verdicts


def test_a_rubber_stamp_is_visible_in_the_audit(tmp_path: Path) -> None:
    res = run_demo("rubberstamp", tmp_path)
    decided = [d for d in _types(res.run, "gate.decided") if "unopened" in d]
    assert len(decided[0]["unopened"]) == 25  # the bundle and the 24 messages


@pytest.mark.parametrize("persona", ["careful", "rubberstamp"])
def test_golden_chains(tmp_path: Path, persona: str) -> None:
    heads = {
        (r.run.audit.length, r.run.audit.head)
        for r in (run_demo(persona, tmp_path / str(i)) for i in range(2))
    }
    assert heads == {GOLDEN[persona]}


def test_the_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--workdir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "master:r2: 4 workers at once" in out and "pull request: proposal written" in out
    assert "NOT RUN" in out


# ------------------------------------------------------------------ the master's rules
def view(**kw: Any) -> MasterView:
    base: dict[str, Any] = {
        "round": 1,
        "attempt": 1,
        "final": False,
        "max_rounds": 4,
        "tasks_left": 10,
        "kinds_left": {"spec_writer": 2, "coder": 4, "test_writer": 2, "reviewer": 2},
        "max_workers": 4,
        "digest": (),
        "last_wave": (),
        "verdicts": {},
        "feedback": (),
        "open_questions": (),
        "readable": ("ticket.title.v1", "ticket.allowed_paths.v1", "ticket.sources.v1"),
    }
    base.update(kw)
    return MasterView(**base)


def d(task: str, kind: str, status: str = "finished") -> dict[str, Any]:
    return {"task": task, "kind": kind, "status": status, "result": f"r.{task}", "sha256": "0"}


def test_the_master_never_plans_beyond_what_is_left() -> None:
    assert [t["kind"] for t in plan_round(view(), ["a", "b"])] == ["spec_writer"] * 2
    # One spec_writer left: one spec, not two (a plan beyond a cap would fail the run).
    left = {"spec_writer": 1, "coder": 4, "test_writer": 2, "reviewer": 2}
    assert len(plan_round(view(kinds_left=left), ["a", "b"])) == 1
    specs = (d("t1", "spec_writer"), d("t2", "spec_writer"))
    plan = plan_round(view(round=2, digest=specs, tasks_left=2), ["a", "b"])
    assert [t["kind"] for t in plan] == ["coder", "test_writer"]  # only two tasks left


def test_an_issue_becomes_a_fix_task_and_a_failed_task_is_retried() -> None:
    done = (
        d("t1", "spec_writer"),
        d("t2", "spec_writer"),
        d("t3", "coder"),
        d("t4", "test_writer"),
        d("t5", "coder", "failed"),
    )
    issue = {"issues": [{"task": "t4", "problem": "a gap"}]}
    plan = plan_round(
        view(round=3, digest=done, last_wave=(d("t5", "coder", "failed"),), verdicts={"2": issue}),
        ["a", "b"],
    )
    kinds = [t["kind"] for t in plan]
    assert kinds == ["coder", "coder", "reviewer"]  # the retry, the fix, one review
    assert "r.t4" in plan[1]["attach"] and "r.t1" in plan[0]["attach"]


def test_the_ticket_names_its_parts() -> None:
    assert FactoryTicket.model_validate(TICKET).parts == ["export format", "CLI flag"]
    with pytest.raises(ValueError):
        FactoryTicket.model_validate({**TICKET, "parts": ["a", "b", "c"]})


# ------------------------------------------------------------------ budget
class Tier:
    """A priced model of the use case's table: USD per 1M tokens in and out, one token per
    byte of the request, every answer as long as `max_tokens` (ADR 0024)."""

    def __init__(self, provider: str, usd_in: float, usd_out: float, max_tokens: int = 0):
        self.provider, self.model = provider, f"{provider}-model"
        self.usd_in, self.usd_out, self.max_tokens = usd_in, usd_out, max_tokens

    def estimate_max_cost_usd(self, *, system: str, prompt: str) -> float:
        size = len((system + prompt).encode())
        return (size * self.usd_in + self.max_tokens * self.usd_out) / 1_000_000

    def remaining_budget_usd(self) -> float | None:
        return None

    def complete(self, **_: Any) -> Any:  # pragma: no cover - never called here
        raise AssertionError

    complete_bounded = complete


class Router(Tier):
    def __init__(self) -> None:
        super().__init__("router", 0, 0)
        self.tiers = REFERENCE_PRICES  # the pack's one copy of the docs/models.md prices

    def routed(self, *, model: str | None, max_tokens: int | None) -> Tier:
        provider, usd_in, usd_out = self.tiers[model or "large"]
        return Tier(provider, usd_in, usd_out, max_tokens or 0)


def test_the_worst_case_is_the_use_cases_table() -> None:
    line, router = load_factory_line(), Router()
    rows, one = bounds_table(line, router)
    table = {r.who: (r.prompt_bytes, round(r.per_call_usd, 4), r.calls) for r in rows}
    assert table["master.spec_writer"] == (60_000, 0.16, 4)
    assert table["master.coder"] == (60_000, 0.2, 8)
    assert table["master.test_writer"] == (60_000, 0.008, 4)
    assert table["master.reviewer"] == (60_000, 0.1125, 4)
    assert table["master.supervisor"][::2] == (100_000, 8)
    per_call = {r.who: r.per_call_usd for r in rows}
    assert per_call["master.supervisor"] == pytest.approx(0.01075)  # $0.0108 in the use case
    assert round(one, 2) == 2.81
    worst = worst_case(line, router)
    assert worst.calls == 56 and round(worst.total_usd, 2) == 5.62
    assert worst.total_usd < LIVE_BUDGET_USD
    bounds = station_bounds(line, router)
    assert sorted(bounds) == [
        f"master.{k}" for k in ("coder", "reviewer", "spec_writer", "supervisor", "test_writer")
    ]


def test_new_rounds_are_not_the_same_gate_asked_again(tmp_path: Path) -> None:
    """ADR 0032, criterion 6: three plan rounds are normal work. Two runs, because a gate with
    fewer than five decided requests shows no number."""
    store = MemoryAuditStore()
    for persona in ("careful", "rubberstamp"):
        records = run_demo(persona, tmp_path / persona).run.audit.records()
        plans = [r for r in records if r.type == "gate.requested" and ":plan:" in r.data["gate"]]
        assert len(plans) == 3
        for r in records:
            store.append(r)
    signs = measure(store, runs="rehearsal", include_small_groups=True)
    assert signs is not None
    plan = next(g for g in signs["lines"][0]["gates"] if g["gate"] == "master:plan")
    assert (plan["decided"], plan["asked_again"]) == (6, 0)
