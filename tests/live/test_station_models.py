"""Per-station models with real adapters against the local fake provider (ADR 0023).

The budget worst case of each call must use that station's model price and max tokens, each
provider's own cap must count, and a model a line names but the models config does not know
must be refused before anything is recorded."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from magister import Engine, LineDef, MagisterError, MemoryAuditStore, StationContext
from magister.engine import RunStatus, station_adapter
from magister.errors import UnboundedSpendError
from magister.live import ModelRegistry, ModelRouter
from magister.live.adapters import estimate_input_tokens
from magister.live.config import ModelsConfigError, load_models_config

from ..conftest import BOB
from .conftest import FakeProvider, anthropic_ok, openai_ok

SYSTEM, PROMPT = "Answer briefly", "What is the answer?"


def ask(ctx: StationContext) -> dict[str, Any]:
    return {"text": ctx.llm.complete(system=SYSTEM, prompt=PROMPT).text}


def config(
    path: Path,
    fake: FakeProvider,
    *,
    tiers: str = "tiers:\n  small: fakeai/fake-small\n  large: fakeclaude",
    claude_cap: str = "",
    ai_cap: str = "",
) -> Path:
    path.write_text(
        f"""
version: 1
providers:
  fakeai:
    kind: openai
    base_url: {fake.base_url}/v1
    api_key_env: FAKE_API_KEY
    model: fake-model
    max_tokens: 100
    timeout_s: 2
    {ai_cap}
    prices:
      fake-model: {{input: 1.0, output: 10.0}}
      fake-small: {{input: 0.1, output: 0.5}}
  fakeclaude:
    kind: anthropic
    base_url: {fake.base_url}
    api_key_env: FAKE_API_KEY
    model: claude-fake
    max_tokens: 100
    {claude_cap}
    prices:
      claude-fake: {{input: 2.0, output: 10.0}}
{tiers}
""",
        encoding="utf-8",
    )
    path.chmod(0o600)
    return path


def registry(tmp_path: Path, fake: FakeProvider, env: Any, **kw: Any) -> ModelRegistry:
    return ModelRegistry(load_models_config(config(tmp_path / "m.yaml", fake, **kw)), env)


def router(reg: ModelRegistry) -> ModelRouter:
    return reg.router(
        "fakeai", build=lambda name, **kw: reg.adapter(name, sleep=lambda s: None, **kw)
    )


def line(stations: str, budget: str = "budget_usd: 1.0", default: str = "") -> LineDef:
    return LineDef.from_yaml(f"name: routed\n{budget}\n{default}\nstations:\n{stations}")


TWO = """
  - {id: cheap, kind: agent, handler: ask, model: small, max_tokens: 50}
  - {id: plain, kind: agent, handler: ask}
"""


def worst(price_in: float, price_out: float, max_tokens: int) -> float:
    tokens_in = estimate_input_tokens(SYSTEM, PROMPT)
    return round((tokens_in * price_in + max_tokens * price_out) / 1_000_000, 8)


# ------------------------------------------------------------------ routing and records
def test_each_station_calls_its_own_model_and_the_record_says_which(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    fake.replies = [openai_ok("a", 10, 5), openai_ok("b", 10, 5)]
    store = MemoryAuditStore()
    run = Engine({"ask": ask}, llm=router(registry(tmp_path, fake, env)), audit_store=store).start(
        line(TWO), triggered_by=BOB
    )
    assert run.status is RunStatus.COMPLETED
    sent = [(r["body"]["model"], r["body"]["max_tokens"]) for r in fake.requests]
    assert sent == [("fake-small", 50), ("fake-model", 100)]
    calls = [r.data for r in store.records(run.id) if r.type == "llm.call"]
    assert [(c["station"], c["provider"], c["model"]) for c in calls] == [
        ("cheap", "fakeai", "fake-small"),
        ("plain", "fakeai", "fake-model"),
    ]
    # each call is charged at its own model's price
    assert calls[0]["cost_usd"] == pytest.approx((10 * 0.1 + 5 * 0.5) / 1e6)
    assert calls[1]["cost_usd"] == pytest.approx((10 * 1.0 + 5 * 10.0) / 1e6)


def test_a_tier_can_send_a_station_to_another_provider(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    fake.replies = [anthropic_ok("x", 10, 5)]
    store = MemoryAuditStore()
    stations = "  - {id: big, kind: agent, handler: ask, model: large}\n"
    run = Engine({"ask": ask}, llm=router(registry(tmp_path, fake, env)), audit_store=store).start(
        line(stations), triggered_by=BOB
    )
    assert run.status is RunStatus.COMPLETED
    assert fake.requests[0]["path"].endswith("/v1/messages")
    call = next(r.data for r in store.records(run.id) if r.type == "llm.call")
    assert (call["provider"], call["model"]) == ("fakeclaude", "claude-fake")


def test_resolution_order_station_then_line_then_host(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    reg = registry(tmp_path, fake, env)
    rt = router(reg)
    ln = line(
        """
  - {id: own, kind: agent, handler: ask, model: large, max_tokens: 30}
  - {id: inherits, kind: agent, handler: ask}
""",
        default="model: small\nmax_tokens: 60",
    )
    own: Any = station_adapter(rt, ln, "own")
    inherits: Any = station_adapter(rt, ln, "inherits")
    assert (own.provider, own.model, own._max_tokens) == ("fakeclaude", "claude-fake", 30)
    assert (inherits.provider, inherits.model, inherits._max_tokens) == ("fakeai", "fake-small", 60)
    plain = line("  - {id: host, kind: agent, handler: ask}\n")
    assert station_adapter(rt, plain, "host") is rt  # no field: the host's adapter, as before
    # max_tokens alone keeps the host's model
    only = line("  - {id: short, kind: agent, handler: ask, max_tokens: 20}\n")
    short: Any = station_adapter(rt, only, "short")
    assert (short.provider, short.model, short._max_tokens) == ("fakeai", "fake-model", 20)
    # adapters are built once per choice and shared
    assert station_adapter(rt, ln, "own") is own


# ------------------------------------------------------------------- budget worst case
def test_the_worst_case_uses_the_stations_own_price_and_max_tokens(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    small_worst = worst(0.1, 0.5, 50)
    default_worst = worst(1.0, 10.0, 100)
    assert small_worst < default_worst
    budget = round((small_worst + default_worst) / 2, 8)  # room for the small call only
    fake.replies = [openai_ok("a", 1, 1)]
    store = MemoryAuditStore()
    run = Engine({"ask": ask}, llm=router(registry(tmp_path, fake, env)), audit_store=store).start(
        line(TWO, budget=f"budget_usd: {budget}"), triggered_by=BOB
    )
    assert run.status is RunStatus.STOPPED
    assert len(fake.requests) == 1  # the cheap station ran; the default one never called
    andon = next(r.data for r in store.records(run.id) if r.type == "andon.pulled")
    assert andon["reason"] == "budget_exceeded"
    assert andon["next_call_max_usd"] == pytest.approx(default_worst)


def test_a_large_max_tokens_on_a_cheap_model_still_stops_before_the_call(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    stations = "  - {id: long, kind: agent, handler: ask, model: small, max_tokens: 200000}\n"
    expected = worst(0.1, 0.5, 200_000)
    store = MemoryAuditStore()
    run = Engine({"ask": ask}, llm=router(registry(tmp_path, fake, env)), audit_store=store).start(
        line(stations, budget=f"budget_usd: {round(expected / 2, 8)}"), triggered_by=BOB
    )
    assert run.status is RunStatus.STOPPED and not fake.requests
    andon = next(r.data for r in store.records(run.id) if r.type == "andon.pulled")
    assert andon["next_call_max_usd"] == pytest.approx(expected)


def test_routed_adapters_of_one_provider_share_one_ledger(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    """The cap of a provider binds every station routed to it (PR #43 review): one ledger per
    provider, whatever model or max_tokens a station names."""
    reg = registry(tmp_path, fake, env, ai_cap="budget_usd: 1.0")
    r = router(reg)
    default = r.routed(model=None, max_tokens=None)
    small = r.routed(model="small", max_tokens=None)  # fakeai/fake-small
    other_tokens = r.routed(model="fakeai/fake-model", max_tokens=50)
    large = r.routed(model="large", max_tokens=None)  # fakeclaude
    assert len({id(default), id(small), id(other_tokens)}) == 3  # three adapters
    shared = reg.ledger("fakeai")
    assert default._ledger is shared and small._ledger is shared
    assert other_tokens._ledger is shared
    assert large._ledger is reg.ledger("fakeclaude") and large._ledger is not shared
    held = small._ledger.reserve_attempt(0.75)  # seen by every fakeai adapter
    assert default._ledger.remaining() == pytest.approx(0.25)
    small._ledger.release_attempt(held)


def test_each_provider_keeps_its_own_cap(tmp_path: Path, fake: FakeProvider, env: Any) -> None:
    reg = registry(tmp_path, fake, env, claude_cap="budget_usd: 0.0000001")
    store = MemoryAuditStore()
    stations = "  - {id: big, kind: agent, handler: ask, model: large}\n"
    run = Engine({"ask": ask}, llm=router(reg), audit_store=store).start(
        line(stations), triggered_by=BOB
    )
    assert run.status is RunStatus.STOPPED and not fake.requests
    andon = next(r.data for r in store.records(run.id) if r.type == "andon.pulled")
    assert (andon["reason"], andon["provider"]) == ("provider_budget_exceeded", "fakeclaude")
    assert reg.ledger("fakeai").spent_usd == 0


def test_a_station_on_an_uncapped_provider_needs_a_line_budget(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    reg = registry(tmp_path, fake, env, ai_cap="budget_usd: 1.0")  # fakeclaude: no cap
    store = MemoryAuditStore()
    engine = Engine({"ask": ask}, llm=router(reg), audit_store=store)
    # the host's provider has a cap, so a line without a budget would be bound by it; the
    # station's own provider has none, and nothing would bound that station's spend
    uncapped = "  - {id: big, kind: agent, handler: ask, model: large}\n"
    with pytest.raises(UnboundedSpendError, match="fakeclaude"):
        engine.start(line(uncapped, budget=""), triggered_by=BOB, run_id="refused")
    assert store.records("refused") == [] and not fake.requests


# ------------------------------------------------------------------- unknown names
def test_an_unknown_tier_is_refused_before_any_record(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    rt = router(registry(tmp_path, fake, env))
    bad = line("  - {id: odd, kind: agent, handler: ask, model: medium}\n")
    with pytest.raises(ModelsConfigError, match=r"station 'odd'.*tier 'medium'"):
        rt.check_line(bad)
    store = MemoryAuditStore()
    with pytest.raises(ModelsConfigError, match="medium"):
        Engine({"ask": ask}, llm=rt, audit_store=store).start(bad, triggered_by=BOB, run_id="r1")
    assert store.records("r1") == [] and not fake.requests


def test_an_unknown_provider_is_refused(tmp_path: Path, fake: FakeProvider, env: Any) -> None:
    rt = router(registry(tmp_path, fake, env))
    with pytest.raises(ModelsConfigError, match="nowhere"):
        rt.check_line(line("  - {id: x, kind: agent, handler: ask, model: nowhere/m}\n"))


def test_a_models_file_without_tiers_runs_tiers_on_the_host_model(
    tmp_path: Path, fake: FakeProvider, env: Any, caplog: pytest.LogCaptureFixture
) -> None:
    rt = router(registry(tmp_path, fake, env, tiers=""))
    rt.check_line(line(TWO))  # accepted: the file predates tiers
    fake.replies = [openai_ok("a", 1, 1), openai_ok("b", 1, 1)]
    with caplog.at_level(logging.WARNING, logger="magister.live"):
        run = Engine({"ask": ask}, llm=rt, audit_store=MemoryAuditStore()).start(
            line(TWO), triggered_by=BOB
        )
    assert run.status is RunStatus.COMPLETED
    # the tier falls back to the host's model; the station's own max_tokens still applies
    assert [(r["body"]["model"], r["body"]["max_tokens"]) for r in fake.requests] == [
        ("fake-model", 50),
        ("fake-model", 100),
    ]
    assert "no tiers section" in caplog.text


def test_tiers_are_checked_when_the_models_file_loads(tmp_path: Path, fake: FakeProvider) -> None:
    with pytest.raises(ModelsConfigError, match="tier small: its target"):
        load_models_config(config(tmp_path / "a.yaml", fake, tiers="tiers:\n  small: ghost/x"))
    with pytest.raises(ModelsConfigError, match="invalid tier name"):
        load_models_config(config(tmp_path / "b.yaml", fake, tiers="tiers:\n  Small: fakeai"))


def test_a_real_adapter_that_cannot_route_is_refused(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    plain = registry(tmp_path, fake, env).adapter("fakeai")
    store = MemoryAuditStore()
    with pytest.raises(MagisterError, match="cannot route per station"):
        Engine({"ask": ask}, llm=plain, audit_store=store).start(
            line(TWO), triggered_by=BOB, run_id="r2"
        )
    assert store.records("r2") == [] and not fake.requests


def test_run_started_says_what_each_tier_meant(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    fake.replies = [openai_ok("a", 1, 1), openai_ok("b", 1, 1)]
    store = MemoryAuditStore()
    run = Engine({"ask": ask}, llm=router(registry(tmp_path, fake, env)), audit_store=store).start(
        line(TWO), triggered_by=BOB
    )
    routing = store.records(run.id)[0].data["model_routing"]
    assert routing == {
        "cheap": {
            "model_ref": "small",
            "max_tokens": 50,
            "provider": "fakeai",
            "model": "fake-small",
        }
    }
    # the record is part of the sealed chain: the verified audit includes it
    assert run.audit.verify()


def test_the_routing_table_shows_a_fallback(tmp_path: Path, fake: FakeProvider, env: Any) -> None:
    fake.replies = [openai_ok("a", 1, 1), openai_ok("b", 1, 1)]
    store = MemoryAuditStore()
    rt = router(registry(tmp_path, fake, env, tiers=""))
    run = Engine({"ask": ask}, llm=rt, audit_store=store).start(line(TWO), triggered_by=BOB)
    routing = store.records(run.id)[0].data["model_routing"]
    assert routing["cheap"] == {
        "model_ref": "small",
        "max_tokens": 50,
        "provider": "fakeai",
        "model": "fake-model",  # no tiers section: the host's model, and the record says so
    }


# ------------------------------------------------- Architect decision A, max_output_tokens
def test_without_tiers_only_cost_tiers_fall_back(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    rt = router(registry(tmp_path, fake, env, tiers=""))
    rt.check_line(line("  - {id: a, kind: agent, handler: ask, model: small}\n"))  # falls back
    placed = line("  - {id: a, kind: agent, handler: ask, model: local}\n")
    with pytest.raises(ModelsConfigError, match=r"'local' is not mapped.*add tiers:"):
        rt.check_line(placed)
    store = MemoryAuditStore()
    with pytest.raises(ModelsConfigError, match="local"):
        Engine({"ask": ask}, llm=rt, audit_store=store).start(placed, triggered_by=BOB, run_id="r3")
    assert store.records("r3") == [] and not fake.requests


def test_max_output_tokens_caps_a_stations_max_tokens(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    reg = registry(
        tmp_path, fake, env, ai_cap="max_output_tokens: {fake-small: 40, fake-model: 100}"
    )
    store = MemoryAuditStore()
    with pytest.raises(ModelsConfigError, match="max_output_tokens of model 'fake-small' \(40\)"):
        Engine({"ask": ask}, llm=router(reg), audit_store=store).start(
            line(TWO), triggered_by=BOB, run_id="r4"
        )
    assert store.records("r4") == [] and not fake.requests
