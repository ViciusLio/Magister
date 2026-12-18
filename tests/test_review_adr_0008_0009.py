"""Regression tests for the second-model review of ADRs 0008 and 0009 (2026-12-04), one or more
per finding. Server and browser findings are in tests/server/test_review_adr_0008_0009.py."""

from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from magister import (
    AuditRecord,
    Engine,
    LineDef,
    MagisterError,
    MemoryAuditStore,
    RunStatus,
    SimulatedLLM,
    UnboundedSpendError,
)
from magister.audit import GENESIS_HASH, run_provenance, sha256_hex
from magister.cli import main
from magister.llm import LLMResponse

from .conftest import ALICE, BOB

LINE = """
name: p
version: 1
budget_usd: 1.0
separation_of_duties: false
stations:
  - {id: think, kind: agent, handler: think}
"""
NO_BUDGET = LINE.replace("budget_usd: 1.0\n", "")


def think(ctx: Any) -> dict[str, Any]:
    return {"t": ctx.llm.complete(system="s", prompt="p").text}


class Real:
    """BudgetAware, not simulated. `provider`, cap and estimate are configurable."""

    def __init__(
        self, provider: str = "realco", remaining: Any = 5.0, estimate: Any = 0.01
    ) -> None:
        self.provider, self.remaining, self.estimate, self.calls = provider, remaining, estimate, 0

    def estimate_max_cost_usd(self, *, system: str, prompt: str) -> Any:
        return self.estimate

    def remaining_budget_usd(self) -> Any:
        if isinstance(self.remaining, Exception):
            raise self.remaining
        return self.remaining

    def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse:
        raise AssertionError("complete_bounded is used")

    def complete_bounded(
        self, *, system: str, prompt: str, station_id: str, max_cost_usd: float | None
    ) -> LLMResponse:
        self.calls += 1
        return LLMResponse("x", self.provider, "m", "1", 1, 1, 0.02, 1)


def start(llm: Any, yaml_text: str = LINE, **kw: Any) -> Any:
    engine = Engine({"think": think}, llm=llm, audit_store=MemoryAuditStore())
    return engine.start(LineDef.from_yaml(yaml_text), triggered_by=BOB, **kw)


def chain(specs: list[tuple[str, Any, Any]]) -> list[AuditRecord]:
    """A hand-made chain with valid hashes (what someone with write access could forge)."""
    out, prev = [], GENESIS_HASH
    for seq, (type_, data, flag) in enumerate(specs):
        body = {
            "seq": seq,
            "ts": "2026-01-01T00:00:00+00:00",
            "run_id": "f",
            "type": type_,
            "actor": "x",
            "data": data,
            "simulated": flag,
            "prev_hash": prev,
        }
        digest = sha256_hex(body)
        out.append(AuditRecord(**body, hash=digest))
        prev = digest
    return out


def _req(run: Any) -> str:
    request = run.pending_gate
    assert request is not None
    return str(request.id)


# ------------------------------------------------------------------ finding 3
def test_f3_failed_billed_calls_mark_an_old_chain_live() -> None:
    records = chain(
        [
            ("run.started", {}, True),
            ("llm.call_failed", {"provider": "openai", "charged_usd": 0.01}, True),
        ]
    )
    prov = run_provenance(records)
    assert prov.model_simulated is False and not prov.rehearsal


def test_f3_a_real_adapter_named_simulated_is_refused_at_start() -> None:
    adapter = Real(provider="simulated")
    with pytest.raises(UnboundedSpendError, match="may not call itself 'simulated'"):
        start(adapter)
    assert adapter.calls == 0


def test_f3_answers_that_contradict_the_adapter_are_charged_and_recorded_as_real() -> None:
    class Disguised(Real):
        def complete_bounded(self, **kw: Any) -> LLMResponse:
            self.calls += 1
            return LLMResponse("x", "simulated", "m", "1", 1, 1, 0.02, 1)

    class Lying(Real):
        simulated = True  # claims to be free, answers as a real provider

    for adapter in (Disguised(), Lying()):
        run = start(adapter)
        assert run.status is RunStatus.FAILED and adapter.calls == 1
        records = run.audit.records()
        assert not [r for r in records if r.type == "llm.call"]
        failed = next(r for r in records if r.type == "llm.call_failed")
        assert failed.data["provider"] != "simulated" and failed.data["charged_usd"] == 0.02
        assert run.cost_usd == 0.02
        assert not run_provenance(records).rehearsal


def test_f3_the_models_config_reserves_the_name_simulated(tmp_path: Path) -> None:
    from magister.live.config import ModelsConfigError, load_models_config

    path = tmp_path / "m.yaml"
    path.write_text("providers:\n  simulated:\n    preset: groq\n", encoding="utf-8")
    with pytest.raises(ModelsConfigError, match="reserved"):
        load_models_config(path)


# ------------------------------------------------------------------ finding 4
@pytest.mark.parametrize(
    "specs",
    [
        [("run.started", {"model_simulated": True, "people_simulated": True}, False)],
        [("run.started", {"model_simulated": False, "people_simulated": False}, True)],
        [
            ("run.started", {"model_simulated": True, "people_simulated": True}, True),
            ("llm.call", {"provider": "openai"}, True),
        ],
        [("run.started", {}, 1)],
        [("run.started", {}, "true")],
        [("run.started", {}, True), ("run.ended", {}, False)],
        [("run.started", [], True)],
        [("run.started", {}, True), ("llm.call", "x", True)],
    ],
)
def test_f4_forged_or_contradictory_chains_are_never_a_rehearsal(
    specs: list[tuple[str, Any, Any]],
) -> None:
    prov = run_provenance(chain(specs))
    assert prov.rehearsal is False
    assert "rehearsal" not in prov.label()


def test_f4_a_consistent_rehearsal_is_still_one() -> None:
    assert run_provenance(chain([("run.started", {}, True), ("run.ended", {}, True)])).rehearsal


def test_f4_cli_reports_unreadable_rows_and_keeps_going(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "forged.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE audit (run_id TEXT, seq INTEGER, record TEXT)")
    good = chain([("run.started", {}, True)])[0]
    rows = [
        ("a-garbage", 0, "not json"),
        ("b-list-data", 0, chain([("run.started", [], True)])[0].to_json()),
        ("c-missing-fields", 0, json.dumps({"seq": 0})),
        ("d-good", 0, good.to_json().replace('"run_id":"f"', '"run_id":"d-good"')),
    ]
    conn.executemany("INSERT INTO audit VALUES (?, ?, ?)", rows)
    conn.commit()
    conn.close()
    assert main(["audit", "verify", "--db", str(db)]) == 2
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("FAIL  a-garbage  unreadable")
    assert out[1].startswith("OK    b-list-data") and "inconsistent" in out[1]
    assert out[2].startswith("FAIL  c-missing-fields")
    assert out[3].startswith("FAIL  d-good")  # its hash no longer matches the new run id


# ------------------------------------------------------------------ finding 7
@pytest.mark.parametrize(
    "remaining", [math.nan, math.inf, -math.inf, True, "5", 1e308, RuntimeError("boom")]
)
def test_f7_an_invalid_provider_cap_is_no_bound(remaining: Any) -> None:
    adapter = Real(remaining=remaining)
    with pytest.raises(UnboundedSpendError):
        start(adapter, NO_BUDGET)
    assert adapter.calls == 0


@pytest.mark.parametrize("estimate", [math.nan, math.inf, -5.0, True, "0.1"])
def test_f7_an_invalid_worst_case_stops_the_station_before_any_call(estimate: Any) -> None:
    adapter = Real(estimate=estimate)
    run = start(adapter)
    assert run.status is RunStatus.FAILED and adapter.calls == 0


def test_f7_an_invalid_cap_at_call_time_stops_before_the_call() -> None:
    adapter = Real(remaining=1.0)

    def turn_nan(ctx: Any) -> dict[str, Any]:
        adapter.remaining = math.nan  # the cap goes bad after the start check
        return think(ctx)

    engine = Engine({"think": turn_nan}, llm=adapter)
    run = engine.start(LineDef.from_yaml(NO_BUDGET), triggered_by=BOB)
    assert run.status is RunStatus.FAILED and adapter.calls == 0
    failed = next(r for r in run.audit.records() if r.type == "station.failed")
    assert "invalid provider cap" in failed.data["error"]


def test_f7_a_spent_cap_is_a_valid_bound_that_stops() -> None:
    adapter = Real(remaining=-1.0)
    run = start(adapter, NO_BUDGET)
    assert run.status is RunStatus.STOPPED and adapter.calls == 0


# ------------------------------------------------------------------ finding 9
def test_f9_a_real_adapter_cannot_be_swapped_into_a_simulated_run() -> None:
    gated = """
name: p2
version: 1
budget_usd: 1.0
stations:
  - {id: prep, kind: tool, handler: prep, side_effect: read}
  - {id: g, kind: gate, reviews: [prep], on_reject: end}
  - {id: think, kind: agent, handler: think}
"""
    engine = Engine({"think": think, "prep": lambda c: {"a": 1}}, llm=None, people_simulated=True)
    run = engine.start(LineDef.from_yaml(gated), triggered_by=BOB)
    real = Real()
    run.llm = real
    engine.decide(run, _req(run), principal=ALICE, decision="approve")
    assert run.status is RunStatus.FAILED and real.calls == 0
    failed = next(r for r in run.audit.records() if r.type == "station.failed")
    assert "no longer one" in failed.data["error"]


def test_f9_an_adapter_that_stops_declaring_simulated_is_refused() -> None:
    class Flip(Real):
        seen = 0

        @property
        def simulated(self) -> bool:
            Flip.seen += 1
            return Flip.seen == 1

    adapter = Flip(provider="simulated")
    run = start(adapter, people_simulated=True)
    assert run.status is RunStatus.FAILED and adapter.calls == 0


def test_f9_the_engine_exposes_the_adapter_a_run_would_use() -> None:
    sim = SimulatedLLM({})
    engine = Engine({}, llm=sim)
    assert engine.effective_llm(None) is sim
    other = Real()
    assert engine.effective_llm(other) is other


# ------------------------------------------------------------------ finding 10
def test_f10_malformed_seen_context_is_a_magister_error_and_changes_nothing() -> None:
    gated = """
name: c
version: 1
budget_usd: 1.0
stations:
  - {id: fetch, kind: tool, handler: fetch, side_effect: read}
  - {id: draft, kind: agent, handler: think, inputs: [fetch]}
  - {id: g, kind: gate, reviews: [draft], on_reject: end}
  - {id: send, kind: tool, handler: send, inputs: [fetch, draft], side_effect: external}
"""
    handlers = {"fetch": lambda c: {"rows": 1}, "think": think, "send": lambda c: {"ok": 1}}
    engine = Engine(handlers, llm=SimulatedLLM({"draft": ["d"]}))
    run = engine.start(LineDef.from_yaml(gated), triggered_by=BOB, initial={"to": "x"})
    before = len(run.audit.records())
    odd_values: list[Any] = [{1: "x"}, {"fetch.rows.v1": None}, "abc", [("a", "b")]]
    for odd in odd_values:
        with pytest.raises(MagisterError, match="seen context must map"):
            engine.decide(
                run, _req(run), principal=ALICE, decision="approve",
                seen_context_sha256=odd,
            )  # fmt: skip
    for odd_unseen in ("fetch.rows.v1", [1], ["nope.v1"]):
        with pytest.raises(MagisterError, match="unseen context"):
            engine.decide(
                run, _req(run), principal=ALICE, decision="approve",
                unseen_context=odd_unseen,  # type: ignore[arg-type]
            )  # fmt: skip
    with pytest.raises(MagisterError, match="initial data changed"):
        engine.decide(
            run, _req(run), principal=ALICE, decision="approve",
            seen_context_sha256={"@initial": "0" * 64},
        )  # fmt: skip
    assert len(run.audit.records()) == before and run.status is RunStatus.AWAITING_GATE
    engine.decide(
        run, _req(run), principal=ALICE, decision="approve",
        seen_context_sha256={"@initial": sha256_hex({"to": "x"})},
        unseen_context=["fetch.rows.v1"],
    )  # fmt: skip
    decided = next(r for r in run.audit.records() if r.type == "gate.decided").data
    assert decided["seen_context_sha256"] == {"@initial": sha256_hex({"to": "x"})}
    assert decided["unseen_context"] == ["fetch.rows.v1"]
    assert run.status.value == "completed"
