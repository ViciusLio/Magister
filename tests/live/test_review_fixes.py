"""Regression tests for the second-model review of feat/live-llm (2026-12-04, ADR 0007).

One test (or more) per finding: H1-H3, M1-M3, L1-L3 and the informational items. All against
the local fake provider; no real network, no real key.
"""

from __future__ import annotations

import base64
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from magister import (
    Engine,
    LineDef,
    RunStatus,
    SqliteAuditStore,
    StationContext,
    verify_records,
)
from magister.cli import main
from magister.live import ModelRegistry
from magister.live.adapters import (
    BudgetExceededError,
    ProviderError,
    SpendLedger,
    estimate_input_tokens,
    redact,
)
from magister.live.config import ModelsConfigError, load_models_config

from ..conftest import BOB
from .conftest import KEY, FakeProvider, Reply, anthropic_ok, openai_ok, write_config

LINE = "name: live\nversion: 1\nbudget_usd: {budget}\nstations:\n  - {{id: think, kind: agent, handler: think}}\n"  # noqa: E501
SHAPELESS = "Zq9XvT4mB7eK2pL8wR5yN3cH6dJ1fG0a"  # a key with no known prefix (Mistral/Cohere style)


def registry(tmp_path: Path, fake: FakeProvider, env: dict[str, str], extra: str = "") -> Any:
    return ModelRegistry(load_models_config(write_config(tmp_path / "m.yaml", fake, extra)), env)


def think(ctx: StationContext) -> dict[str, Any]:
    reply = ctx.llm.complete(system="Answer", prompt="value?")
    return {"a": {"text": reply.text}}


def run_once(adapter: Any, budget: float = 1.0, db: Path | None = None) -> Any:
    store = SqliteAuditStore(db) if db is not None else None
    engine = Engine({"think": think}, llm=adapter, audit_store=store)
    run = engine.start(LineDef.from_yaml(LINE.format(budget=budget)), triggered_by=BOB)
    records = run.audit.records()
    if store is not None:
        store.close()
    return run, records


def of(records: list[Any], type_: str) -> list[Any]:
    return [r for r in records if r.type == type_]


def call(a: Any) -> Any:
    return a.complete(system="s", prompt="p", station_id="x")


# ---------------------------------------------------------------- H1
def test_h1_ledger_reservations_are_atomic() -> None:
    ledger = SpendLedger(1.0)
    ledger.reserve(0.6)
    with pytest.raises(BudgetExceededError):
        ledger.reserve(0.5)  # 0.6 reserved + 0.5 > 1.0, although nothing is spent yet
    ledger.settle(0.6, 0.3)
    assert ledger.remaining() == pytest.approx(0.7)
    ledger.reserve(0.7)
    ledger.release(0.7)
    assert ledger.spent_usd == pytest.approx(0.3)


def test_h1_concurrent_runs_never_overspend_the_provider_cap(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    def slow(handler: Any) -> None:
        time.sleep(0.3)
        body = openai_ok("ok", 100, 100).body
        handler.send_response(200)
        handler.send_header("content-length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    fake.handler = slow
    reg = registry(tmp_path, fake, env, "    budget_usd: 0.0025")  # worst ~0.00107 per call
    adapters = [reg.adapter("fakeai") for _ in range(8)]
    runs: list[Any] = []
    threads = [threading.Thread(target=lambda a=a: runs.append(run_once(a)[0])) for a in adapters]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    spent = adapters[0]._ledger.spent_usd
    assert spent <= 0.0025
    assert len(fake.requests) == 2  # two worst cases fit in the cap, never more in flight
    assert sum(r.status is RunStatus.COMPLETED for r in runs) == 2
    assert sum(r.status is RunStatus.STOPPED for r in runs) == 6  # provider_budget_exceeded


# ---------------------------------------------------------------- H2
def test_h2_input_bound_is_one_token_per_byte() -> None:
    for text in ("1,2,3," * 500, '{"a":[1]},' * 300, "\U0001f600" * 100, "\n" * 999):
        assert estimate_input_tokens("", text) >= len(text.encode("utf-8"))


def test_h2_usage_above_the_worst_case_is_charged_in_full_and_flagged(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    fake.replies = [openai_ok("x", 50_000, 4_000)]
    a = registry(tmp_path, fake, env).adapter("fakeai")
    run, records = run_once(a, budget=5.0)
    rec = of(records, "llm.call")[0]
    assert rec.data["estimate_exceeded"] is True
    assert rec.data["cost_usd"] == pytest.approx((50_000 * 1 + 4_000 * 10) / 1e6)
    assert run.cost_usd == pytest.approx(0.09)


@pytest.mark.parametrize("tokens", [10**8 + 1, 2**63, 10**400])
def test_h2_implausible_token_counts_are_refused_and_charged(
    tmp_path: Path, fake: FakeProvider, env: Any, tokens: int
) -> None:
    body = b'{"choices":[{"message":{"content":"x"}}],"usage":{"prompt_tokens":%d,"completion_tokens":1}}'  # noqa: E501
    fake.replies = [Reply(200, body % tokens)]
    a = registry(tmp_path, fake, env).adapter("fakeai")
    worst = a.estimate_max_cost_usd(system="s", prompt="p")
    with pytest.raises(ProviderError, match="implausibly large") as info:
        call(a)
    assert info.value.charged_usd == pytest.approx(worst)


def test_h2_zero_usage_is_charged_as_the_worst_case(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    fake.replies = [openai_ok("some text", 0, 0)]
    a = registry(tmp_path, fake, env).adapter("fakeai")
    r = call(a)
    assert r.cost_usd == pytest.approx(a.estimate_max_cost_usd(system="s", prompt="p"))
    assert r.usage_reported is False


def test_h2_anthropic_cache_writes_are_charged_at_twice_the_input_price(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    body = json.dumps(
        {
            "model": "m",
            "content": [{"type": "text", "text": "x"}],
            "usage": {"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": 1000},
        }
    ).encode()
    fake.replies = [Reply(200, body)]
    r = call(registry(tmp_path, fake, env).adapter("fakeclaude"))
    # price input $2/M, output $10/M; 1010 input tokens plus 1000 cache-write tokens again
    assert r.cost_usd == pytest.approx((2010 * 2 + 5 * 10) / 1e6)


def test_h2_unknown_price_cap_scales_with_max_tokens(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    reg = registry(tmp_path, fake, env, "    max_tokens: 4096")
    a = reg.adapter("fakeai", model="unpriced")
    assert a.estimate_max_cost_usd(system="s", prompt="p") == pytest.approx(0.05 * 4)


# ---------------------------------------------------------------- H3
def test_h3_unparseable_200_is_charged(tmp_path: Path, fake: FakeProvider, env: Any) -> None:
    fake.replies = [Reply(200, b'{"choices": []}')]
    reg = registry(tmp_path, fake, env, "    budget_usd: 1.0")
    a = reg.adapter("fakeai")
    worst = a.estimate_max_cost_usd(system="s", prompt="p")
    with pytest.raises(ProviderError) as info:
        call(a)
    assert info.value.charged_usd == pytest.approx(worst)
    assert a._ledger.spent_usd == pytest.approx(worst)


def test_h3_each_5xx_attempt_is_charged_429_is_not(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    fake.replies = [Reply(429, b"{}"), Reply(500, b"{}"), Reply(503, b"{}")]
    reg = registry(tmp_path, fake, env, "    budget_usd: 1.0")
    a = reg.adapter("fakeai", sleep=lambda s: None)
    worst = a.estimate_max_cost_usd(system="s", prompt="p")
    with pytest.raises(ProviderError) as info:
        call(a)
    assert len(fake.requests) == 3
    assert info.value.charged_usd == pytest.approx(2 * worst)
    assert a._ledger.spent_usd == pytest.approx(2 * worst)


def test_h3_engine_adds_charged_failures_to_the_run_and_records_them(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    fake.replies = [Reply(500, b"{}") for _ in range(3)]
    a = registry(tmp_path, fake, env).adapter("fakeai", sleep=lambda s: None)
    worst = a.estimate_max_cost_usd(system="Answer", prompt="value?")
    run, records = run_once(a, budget=1.0)
    assert run.status is RunStatus.FAILED
    assert run.cost_usd == pytest.approx(3 * worst)
    failed_call = of(records, "llm.call_failed")[0]
    assert failed_call.data["charged_usd"] == pytest.approx(3 * worst)
    assert of(records, "station.failed")[0].data["charged_usd"] == pytest.approx(3 * worst)


def test_h3_retries_stop_when_the_run_budget_cannot_cover_another_attempt(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    fake.replies = [Reply(500, b"{}") for _ in range(3)]
    a = registry(tmp_path, fake, env).adapter("fakeai", sleep=lambda s: None)
    worst = a.estimate_max_cost_usd(system="Answer", prompt="value?")
    run, _ = run_once(a, budget=round(worst * 1.5, 8))
    assert len(fake.requests) == 1  # a second attempt could exceed the line's budget
    assert run.cost_usd <= run.budget_usd


def test_h3_timeout_is_charged_to_the_run(tmp_path: Path, fake: FakeProvider, env: Any) -> None:
    fake.replies = [Reply(200, b"{}", delay=1.0)]
    reg = registry(tmp_path, fake, env)
    a = reg.adapter("fakeai")
    a._cfg = a._cfg.model_copy(update={"timeout_s": 0.2})
    run, records = run_once(a)
    assert run.cost_usd > 0
    assert of(records, "station.failed")[0].data["charged_usd"] == run.cost_usd


# ---------------------------------------------------------------- M1
@pytest.mark.parametrize(
    "echo",
    [
        "x" * 170 + SHAPELESS,  # cut by the 200-character limit
        SHAPELESS[:16] + "\n" + SHAPELESS[16:],
        SHAPELESS[:10] + "​" + SHAPELESS[10:],
        SHAPELESS.upper(),
        base64.b64encode(SHAPELESS.encode()).decode(),
        "Basic " + base64.b64encode(b"user:" + SHAPELESS.encode()).decode(),
    ],
)
def test_m1_partial_or_disguised_key_echoes_are_redacted(
    tmp_path: Path, fake: FakeProvider, echo: str
) -> None:
    fake.replies = [Reply(401, json.dumps({"error": {"type": "auth", "message": echo}}).encode())]
    a = registry(tmp_path, fake, {"FAKE_API_KEY": SHAPELESS}).adapter("fakeai")
    with pytest.raises(ProviderError) as info:
        call(a)
    text = str(info.value)
    for n in range(8, len(SHAPELESS) + 1):
        assert SHAPELESS[:n] not in text and SHAPELESS[-n:] not in text
    assert base64.b64encode(SHAPELESS.encode()).decode()[4:16] not in text


def test_m1_model_version_is_redacted_and_printable(tmp_path: Path, fake: FakeProvider) -> None:
    fake.replies = [openai_ok("x", 1, 1)]
    fake.replies[0].body = fake.replies[0].body.replace(
        b'"fake-model-2026"', json.dumps(SHAPELESS + "‮\x1b[31m").encode()
    )
    r = call(registry(tmp_path, fake, {"FAKE_API_KEY": SHAPELESS}).adapter("fakeai"))
    assert SHAPELESS not in r.model_version and r.model_version.isprintable()


def test_m1_redact_prefix_at_the_end() -> None:
    assert redact("error: " + SHAPELESS[:12], [SHAPELESS]) == "error: ***"


# ---------------------------------------------------------------- M2
@pytest.mark.parametrize(
    "model, content",
    [('"m\\ud800"', '"ok"'), ('"m"', '"a\\ud800b"'), ('"m\\u0000\\u202e"', '"ok"')],
)
def test_m2_every_completed_call_leaves_an_llm_call_record(
    tmp_path: Path, fake: FakeProvider, env: Any, model: str, content: str
) -> None:
    body = (
        '{"model":' + model + ',"choices":[{"message":{"content":' + content + "}}],"
        '"usage":{"prompt_tokens":10,"completion_tokens":10}}'
    ).encode()
    fake.replies = [Reply(200, body)]
    a = registry(tmp_path, fake, env).adapter("fakeai")
    run, records = run_once(a, db=tmp_path / "audit.db")
    assert run.status is RunStatus.COMPLETED
    assert len(of(records, "llm.call")) == len(fake.requests) == 1
    verify_records(records)


# ---------------------------------------------------------------- M3
def test_m3_slow_drip_is_bounded_by_timeout_s(tmp_path: Path, fake: FakeProvider, env: Any) -> None:
    def drip(handler: Any) -> None:
        body = openai_ok().body
        handler.send_response(200)
        handler.send_header("content-length", str(len(body)))
        handler.end_headers()
        for i in range(len(body)):
            try:
                handler.wfile.write(body[i : i + 1])
                handler.wfile.flush()
            except OSError:
                return
            time.sleep(0.2)

    fake.handler = drip
    a = registry(tmp_path, fake, env, "    max_retries: 0").adapter("fakeai")
    a._cfg = a._cfg.model_copy(update={"timeout_s": 0.8})
    started = time.monotonic()
    with pytest.raises(ProviderError, match="timed out"):
        call(a)
    assert time.monotonic() - started < 3


def test_m3_retry_sleeps_never_go_beyond_deadline_s(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    fake.replies = [Reply(429, b"{}", {"Retry-After": "20"})] * 3
    reg = registry(tmp_path, fake, env, "    deadline_s: 10")
    slept: list[float] = []
    a = reg.adapter("fakeai", sleep=slept.append)
    with pytest.raises(ProviderError, match="deadline_s"):
        call(a)
    assert slept == []


# ---------------------------------------------------------------- L1
def test_l1_deeply_nested_error_bodies_do_not_crash(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    deep = b'{"error":' + b"[" * 100_000 + b"]" * 100_000 + b"}"
    fake.replies = [Reply(200, deep), Reply(400, deep)]
    a = registry(tmp_path, fake, env).adapter("fakeai")
    with pytest.raises(ProviderError, match="not valid JSON"):
        call(a)
    with pytest.raises(ProviderError, match="HTTP 400"):
        call(a)


def test_l1_non_ascii_keys_are_refused_without_echo(tmp_path: Path, fake: FakeProvider) -> None:
    for bad in ("“" + SHAPELESS + "”", SHAPELESS + "​", "short"):
        reg = registry(tmp_path, fake, {"FAKE_API_KEY": bad})
        assert reg.summaries()[1].key_present.startswith("invalid")
        with pytest.raises(ModelsConfigError, match="printable ASCII") as info:
            reg.adapter("fakeai")
        assert SHAPELESS not in str(info.value)


def test_l1_models_check_continues_after_a_failure(
    tmp_path: Path,
    fake: FakeProvider,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = write_config(tmp_path / "m.yaml", fake)
    monkeypatch.setenv("FAKE_API_KEY", KEY)
    fake.replies = [Reply(200, b"[" * 100_000), anthropic_ok("ok")]  # fakeai, then fakeclaude
    assert main(["models", "--models", str(cfg), "check"]) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("FAIL  fakeai") and out[1].startswith("ok    fakeclaude")


def test_l1_models_path_is_a_directory(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["models", "--models", str(tmp_path), "list"]) == 2
    err = capsys.readouterr().err
    # POSIX opens a directory and the fstat check refuses it; Windows refuses the open itself
    # (PermissionError). Either way the path is refused, with exit code 2 and a clear message.
    assert ("not a regular file" if os.name == "posix" else "cannot open models config") in err


# ---------------------------------------------------------------- informational
def test_engine_fails_closed_for_a_real_adapter_that_cannot_bound_cost() -> None:
    class Unbounded:
        provider = "custom"

        def complete(self, *, system: str, prompt: str, station_id: str) -> Any:
            raise AssertionError("must not be called")

    # Since ADR 0007's amendment the refusal happens at start, before any record exists.
    from magister.errors import UnboundedSpendError

    with pytest.raises(UnboundedSpendError, match="cannot bound the cost"):
        run_once(Unbounded())


def test_spans_never_carry_exception_texts(
    tmp_path: Path, fake: FakeProvider, env: Any, spans: Any
) -> None:
    fake.replies = [Reply(401, json.dumps({"error": "PROMPT-CANARY"}).encode())]
    run_once(registry(tmp_path, fake, env).adapter("fakeai"))
    dumped = "".join(s.to_json() for s in spans.get_finished_spans())
    assert "PROMPT-CANARY" not in dumped


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_l3_inline_key_in_a_folder_others_can_write_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "shared"
    folder.mkdir()
    folder.chmod(0o777)
    p = folder / "m.yaml"
    p.write_text(f"providers:\n  groq:\n    api_key: {SHAPELESS}\n", encoding="utf-8")
    p.chmod(0o600)
    with pytest.raises(ModelsConfigError, match="folder others can write") as info:
        load_models_config(p)
    assert SHAPELESS not in str(info.value)
