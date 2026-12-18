"""A live run with a fake real model: the three reviewers' calls are in flight at the same
time, the step's worst case is reserved first, and the hosted lines build (ADR 0016)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from magister import Engine, RunStatus, SimClock, verify_records
from magister.hosting import LineSpec
from magister.llm import LLMAdapter, LLMResponse

from magister_dd import hosted
from magister_dd.demo import load_dd_line, run_demo
from magister_dd.script import answers_by_station

FIRST_WAVE = {"legal_review", "financial_review", "technical_review"}


class FakeRouter:
    """A real-looking, BudgetAware model router with per-tier bounds and a shared state."""

    provider = "fake"
    model = "fake-1"

    def __init__(self, tier: str | None = None, shared: dict[str, Any] | None = None) -> None:
        self.tier = tier
        fresh: dict[str, Any] = {
            "answers": {k: list(v) for k, v in answers_by_station().items()},
            "lock": threading.Lock(),
            "in_flight": 0,
            "peak": 0,
            "barrier": threading.Barrier(3),
            "waited": set(),
        }
        self.shared: dict[str, Any] = shared if shared is not None else fresh

    def routed(self, *, model: str | None, max_tokens: int | None) -> LLMAdapter:
        return FakeRouter(model, self.shared)

    def estimate_max_cost_usd(self, *, system: str, prompt: str) -> float:
        return 0.10 if self.tier == "large" else 0.005

    def remaining_budget_usd(self) -> float | None:
        return None

    def complete_bounded(
        self, *, system: str, prompt: str, station_id: str, max_cost_usd: float | None
    ) -> LLMResponse:
        s = self.shared
        with s["lock"]:
            s["in_flight"] += 1
            s["peak"] = max(s["peak"], s["in_flight"])
            first = station_id in FIRST_WAVE and station_id not in s["waited"]
            s["waited"].add(station_id)
            text = s["answers"][station_id].pop(0)
        try:
            if first:  # the first call of each reviewer waits for the other two
                s["barrier"].wait(timeout=10)
            return LLMResponse(
                text=text,
                provider="fake",
                model=f"fake-{self.tier}",
                model_version="2026-12",
                tokens_in=100,
                tokens_out=50,
                cost_usd=0.004 if self.tier == "large" else 0.001,
                latency_ms=5,
            )
        finally:
            with s["lock"]:
                s["in_flight"] -= 1

    def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse:
        return self.complete_bounded(
            system=system, prompt=prompt, station_id=station_id, max_cost_usd=None
        )


def test_a_live_run_has_three_reviewers_in_flight_at_once(tmp_path: Path) -> None:
    router = FakeRouter()
    res = run_demo("careful", tmp_path, llm=router, budget_usd=0.85)
    try:
        run = res.run
        assert run.status is RunStatus.COMPLETED
        assert router.shared["peak"] == 3
        records = run.audit.records()
        verify_records(records, require_sealed=True)
        assert records[0].data["station_bounds"]["legal_review"] == {
            "per_call_usd": 0.10,
            "calls": 2,
        }
        started = next(r for r in records if r.type == "parallel.started")
        # one share per member: 2 calls x its per-call bound (ADR 0016, section 3)
        assert started.data["shares_usd"] == {
            "legal_review": 0.2,
            "financial_review": 0.2,
            "technical_review": 0.01,
        }
        assert run.reserved_usd == 0
        routing = records[0].data["model_routing"]
        assert routing["legal_review"]["model_ref"] == "large"
        assert routing["technical_review"]["model_ref"] == "small"
    finally:
        res.close()


def test_the_hosted_lines_build_and_run(tmp_path: Path) -> None:
    spec = hosted.vendor_due_diligence()
    live = hosted.vendor_due_diligence_live()
    assert isinstance(spec, LineSpec) and spec.simulated and not live.simulated
    assert live.live_variant and live.live_asks_per_run * (1 + live.live_json_repairs) == 2
    assert spec.line.fingerprint() == load_dd_line().fingerprint()
    bundle = spec.build(tmp_path / "sim")
    engine = Engine(dict(bundle.handlers), clock=SimClock(), simulated=True)
    from magister_dd.personas import PROCUREMENT

    run = engine.start(spec.line, triggered_by=PROCUREMENT, initial=bundle.initial, llm=bundle.llm)
    assert run.status is RunStatus.AWAITING_GATE
    assert run.pending_gate is not None and run.pending_gate.gate_id == "gate_reviews"
    live_bundle = live.build_live(tmp_path / "live", FakeRouter())  # type: ignore[misc]
    assert set(live_bundle.handlers) == set(bundle.handlers)
