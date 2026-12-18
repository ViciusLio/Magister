"""Adapters against the local fake provider (ADR 0007). No real network, no real keys."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from magister.live import ModelRegistry
from magister.live.adapters import BudgetExceededError, ProviderError, redact
from magister.live.config import ModelsConfigError, load_models_config

from .conftest import KEY, FakeProvider, Reply, anthropic_ok, openai_ok, write_config


def registry(tmp_path: Path, fake: FakeProvider, env: dict[str, str], extra: str = "") -> Any:
    return ModelRegistry(load_models_config(write_config(tmp_path / "m.yaml", fake, extra)), env)


def adapter(reg: ModelRegistry, name: str = "fakeai", **kw: Any) -> Any:
    sleeps: list[float] = []
    a = reg.adapter(name, sleep=sleeps.append, **kw)
    a.sleeps = sleeps
    return a


def call(a: Any) -> Any:
    return a.complete(system="sys", prompt="hello", station_id="s1")


# ---------------------------------------------------------------- success
def test_openai_compatible_success(tmp_path: Path, fake: FakeProvider, env: Any) -> None:
    fake.replies = [openai_ok("hi there", 1000, 200)]
    a = adapter(registry(tmp_path, fake, env))
    r = call(a)
    assert r.text == "hi there"
    assert (r.provider, r.model, r.model_version) == ("fakeai", "fake-model", "fake-model-2026")
    assert (r.tokens_in, r.tokens_out) == (1000, 200)
    assert r.cost_usd == pytest.approx((1000 * 1.0 + 200 * 10.0) / 1e6)
    assert r.cost_basis == "priced"
    req = fake.requests[0]
    assert req["path"] == "/v1/chat/completions"
    assert req["headers"]["authorization"] == f"Bearer {KEY}"
    assert req["body"]["model"] == "fake-model" and req["body"]["max_tokens"] == 100
    assert [m["role"] for m in req["body"]["messages"]] == ["system", "user"]


def test_anthropic_success(tmp_path: Path, fake: FakeProvider, env: Any) -> None:
    fake.replies = [anthropic_ok("bonjour", 50, 10)]
    a = adapter(registry(tmp_path, fake, env), "fakeclaude")
    r = call(a)
    assert r.text == "bonjour" and r.model_version == "claude-fake-2026"
    req = fake.requests[0]
    assert req["path"] == "/v1/messages"
    assert req["headers"]["x-api-key"] == KEY
    assert req["headers"]["anthropic-version"] == "2023-06-01"
    assert "authorization" not in req["headers"]
    assert req["body"]["system"] == "sys" and req["body"]["max_tokens"] == 100


def test_max_completion_tokens_field(tmp_path: Path, fake: FakeProvider, env: Any) -> None:
    fake.replies = [openai_ok()]
    reg = registry(tmp_path, fake, env, "    max_tokens_field: max_completion_tokens")
    call(adapter(reg))
    body = fake.requests[0]["body"]
    assert body["max_completion_tokens"] == 100 and "max_tokens" not in body


# ---------------------------------------------------------------- retries
def test_429_with_retry_after_is_honoured(tmp_path: Path, fake: FakeProvider, env: Any) -> None:
    fake.replies = [Reply(429, b'{"error": {"message": "slow down"}}', {"Retry-After": "2"})]
    fake.replies.append(openai_ok())
    a = adapter(registry(tmp_path, fake, env))
    assert call(a).text == "hello"
    assert a.sleeps == [2.0] and len(fake.requests) == 2


def test_retry_after_longer_than_the_cap_fails(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    fake.replies = [Reply(429, b"{}", {"Retry-After": "3600"})]
    a = adapter(registry(tmp_path, fake, env))
    with pytest.raises(ProviderError, match="Retry-After exceeds"):
        call(a)
    assert a.sleeps == []


def test_5xx_is_retried_with_backoff_then_fails(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    fake.replies = [Reply(503, b'{"error": "busy"}') for _ in range(3)]
    a = adapter(registry(tmp_path, fake, env))
    with pytest.raises(ProviderError, match=r"HTTP 503 \(busy\) after 3 attempts"):
        call(a)
    assert a.sleeps == [0.5, 1.0] and len(fake.requests) == 3


def test_5xx_then_success(tmp_path: Path, fake: FakeProvider, env: Any) -> None:
    fake.replies = [Reply(500, b"oops"), openai_ok("fine")]
    assert call(adapter(registry(tmp_path, fake, env))).text == "fine"


def test_4xx_is_not_retried(tmp_path: Path, fake: FakeProvider, env: Any) -> None:
    fake.replies = [Reply(400, b'{"error": {"type": "invalid_request", "message": "bad"}}')]
    with pytest.raises(ProviderError, match="HTTP 400 \\(invalid_request: bad\\)"):
        call(adapter(registry(tmp_path, fake, env)))
    assert len(fake.requests) == 1


def test_redirect_is_not_followed(tmp_path: Path, fake: FakeProvider, env: Any) -> None:
    fake.replies = [Reply(307, b"", {"Location": "http://127.0.0.1:1/steal"})]
    with pytest.raises(ProviderError, match="HTTP 307"):
        call(adapter(registry(tmp_path, fake, env)))
    assert len(fake.requests) == 1


# ---------------------------------------------------------------- failures
def test_timeout_fails_and_charges_the_worst_case(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    fake.replies = [Reply(200, b"{}", delay=1.0)]
    reg = registry(tmp_path, fake, env, "    budget_usd: 1.0")
    a = reg.adapter("fakeai", sleep=lambda s: None)
    a._cfg = a._cfg.model_copy(update={"timeout_s": 0.2})
    worst = a.estimate_max_cost_usd(system="sys", prompt="hello")
    with pytest.raises(ProviderError, match="timed out"):
        call(a)
    assert len(fake.requests) == 1  # not retried
    assert a.remaining_budget_usd() == pytest.approx(1.0 - worst)


def test_connection_refused_is_a_provider_error(tmp_path: Path, env: Any) -> None:
    cfg = tmp_path / "m.yaml"
    cfg.write_text(
        "providers:\n  dead:\n    kind: openai\n    base_url: http://127.0.0.1:9/v1\n"
        "    model: m\n    requires_key: false\n    max_retries: 1\n",
        encoding="utf-8",
    )
    a = ModelRegistry(load_models_config(cfg), env).adapter("dead", sleep=lambda s: None)
    with pytest.raises(ProviderError, match="cannot connect"):
        call(a)


@pytest.mark.parametrize(
    "body, match",
    [
        (b"not json", "not valid JSON"),
        (b"[1, 2]", "not a JSON object"),
        (b'{"choices": []}', "no choices"),
        (b'{"choices": [{"message": {"content": null}}]}', "no text content"),
        (
            b'{"choices": [{"message": {"content": "x"}}], "usage": {"prompt_tokens": -1}}',
            "non-negative",
        ),
    ],
)
def test_malformed_responses(
    tmp_path: Path, fake: FakeProvider, env: Any, body: bytes, match: str
) -> None:
    fake.replies = [Reply(200, body)]
    with pytest.raises(ProviderError, match=match):
        call(adapter(registry(tmp_path, fake, env)))


def test_oversized_body_is_refused(tmp_path: Path, fake: FakeProvider, env: Any) -> None:
    fake.replies = [Reply(200, b"{" + b" " * 5_000 + b"}")]
    reg = registry(tmp_path, fake, env, "    max_response_bytes: 1000")
    with pytest.raises(ProviderError, match="larger than max_response_bytes"):
        call(adapter(reg))


def test_missing_usage_is_charged_as_the_worst_case(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    fake.replies = [Reply(200, b'{"choices": [{"message": {"content": "x"}}]}')]
    r = call(adapter(registry(tmp_path, fake, env)))
    assert r.tokens_out == 100


def test_missing_key_is_a_config_error(tmp_path: Path, fake: FakeProvider) -> None:
    reg = registry(tmp_path, fake, {})
    with pytest.raises(ModelsConfigError, match="FAKE_API_KEY is not set"):
        reg.adapter("fakeai")


# ---------------------------------------------------------------- cost
def test_unknown_price_charges_the_per_call_cap(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    fake.replies = [openai_ok()]
    reg = registry(tmp_path, fake, env, "    max_call_cost_usd: 0.07")
    a = adapter(reg, model="unpriced-model")
    assert a.estimate_max_cost_usd(system="s", prompt="p") == 0.07
    r = call(a)
    assert (r.cost_usd, r.cost_basis) == (0.07, "cap")


def test_unknown_price_with_assume_price(tmp_path: Path, fake: FakeProvider, env: Any) -> None:
    fake.replies = [openai_ok("x", 1_000_000, 1)]
    reg = registry(tmp_path, fake, env, "    assume_price: {input: 3.0, output: 15.0}")
    r = call(adapter(reg, model="unpriced-model"))
    assert (r.cost_usd, r.cost_basis) == (3.000015, "assumed")


def test_worst_case_estimate(tmp_path: Path, fake: FakeProvider, env: Any) -> None:
    a = adapter(registry(tmp_path, fake, env))
    # (30 bytes + 64 overhead) input tokens at $1/M + 100 max output tokens at $10/M
    assert a.estimate_max_cost_usd(system="s" * 10, prompt="p" * 20) == pytest.approx(
        (94 * 1.0 + 100 * 10.0) / 1e6
    )


def test_per_provider_cap_refuses_before_sending(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    fake.replies = [openai_ok("a", 100, 100), openai_ok("b")]
    reg = registry(tmp_path, fake, env, "    budget_usd: 0.0015")
    first = adapter(reg)
    call(first)  # spends 0.0011; worst case of the next call ~0.0010
    second = adapter(reg)  # same provider: shares the ledger
    assert second.remaining_budget_usd() == pytest.approx(0.0015 - 0.0011)
    with pytest.raises(BudgetExceededError, match="budget cap"):
        call(second)
    assert len(fake.requests) == 1


# ---------------------------------------------------------------- secrets
def test_key_never_in_repr_or_errors(tmp_path: Path, fake: FakeProvider, env: Any) -> None:
    echo = json.dumps({"error": {"message": f"Incorrect API key provided: {KEY}"}})
    fake.replies = [Reply(401, echo.encode())]
    reg = registry(tmp_path, fake, env)
    a = adapter(reg)
    with pytest.raises(ProviderError) as info:
        call(a)
    assert KEY not in str(info.value) and "***" in str(info.value)
    assert info.value.__cause__ is None and info.value.__context__ is None
    assert KEY not in repr(a) and KEY not in repr(reg.provider("fakeai"))
    assert KEY not in repr(reg.summaries())


def test_redact_common_key_shapes() -> None:
    text = "sk-abcdef123456 gsk_abcdef123 AIzaSyA1234567890abcd nvapi-xyz12345 Bearer abc.def-ghi"
    assert redact(text) == "*** *** *** *** ***"
    assert redact("my custom secret value", ["custom secret"]) == "my *** value"


def test_https_only_except_loopback(tmp_path: Path) -> None:
    cfg = tmp_path / "m.yaml"
    cfg.write_text(
        "providers:\n  x:\n    kind: openai\n    base_url: http://example.com/v1\n",
        encoding="utf-8",
    )
    with pytest.raises(ModelsConfigError, match="only allowed to a loopback"):
        load_models_config(cfg)


def test_no_key_in_logs(
    tmp_path: Path, fake: FakeProvider, env: Any, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    fake.replies = [openai_ok(), Reply(500, f'{{"error": "{KEY}"}}'.encode())]
    a = adapter(registry(tmp_path, fake, env, "    max_retries: 0"))
    call(a)
    with pytest.raises(ProviderError):
        call(a)
    assert caplog.records  # httpx logged the requests
    assert KEY not in caplog.text
