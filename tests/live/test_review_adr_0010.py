"""Regression tests for the second-model review of ADR 0010 (2026-12-04), adapter part.

R1: a ledger that cannot be written turns into a charged ProviderError, never a lost call.
R5: no URL, header or key in httpx/httpcore logs, even at DEBUG.
R6: the configured key is removed from model answers before they become artifacts.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from magister.live import ModelRegistry
from magister.live.adapters import ProviderError, redact_secrets
from magister.live.config import load_models_config
from magister.live.ledger import Reservation, SpendLedger

from .conftest import KEY, FakeProvider, Reply, openai_ok, write_config


def _adapter(tmp_path: Path, fake: FakeProvider, env: Any, ledger: Any = None) -> Any:
    reg = ModelRegistry(load_models_config(write_config(tmp_path / "m.yaml", fake)), env)
    a = reg.adapter("fakeai", sleep=lambda s: None)
    if ledger is not None:
        a._ledger = ledger
    return a


class BrokenLedger(SpendLedger):
    def __init__(self, fail: str) -> None:
        super().__init__(None)
        self.fail = fail

    def reserve_attempt(self, usd: float) -> Reservation:
        if self.fail == "reserve":
            raise sqlite3.OperationalError("database is locked")
        return super().reserve_attempt(usd)

    def settle_attempt(self, reservation: Reservation, actual_usd: float) -> None:
        if self.fail == "settle":
            raise sqlite3.OperationalError("database is locked")
        super().settle_attempt(reservation, actual_usd)

    def release_attempt(self, reservation: Reservation) -> None:
        if self.fail == "settle":
            raise sqlite3.OperationalError("database is locked")
        super().release_attempt(reservation)


def test_r1_a_settle_failure_after_a_billed_answer_is_charged(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    a = _adapter(tmp_path, fake, env, BrokenLedger("settle"))
    worst = a.estimate_max_cost_usd(system="s", prompt="p")
    fake.replies = [openai_ok()]
    with pytest.raises(ProviderError, match="spend ledger unavailable") as caught:
        a.complete(system="s", prompt="p", station_id="x")
    assert caught.value.charged_usd == pytest.approx(worst)
    assert len(fake.requests) == 1


def test_r1_a_settle_failure_after_a_5xx_is_charged_and_a_release_failure_is_not(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    a = _adapter(tmp_path, fake, env, BrokenLedger("settle"))
    worst = a.estimate_max_cost_usd(system="s", prompt="p")
    fake.replies = [Reply(500, b"{}")]
    with pytest.raises(ProviderError) as caught:
        a.complete(system="s", prompt="p", station_id="x")
    assert caught.value.charged_usd == pytest.approx(worst)
    fake.replies = [Reply(401, b"{}")]  # not billed: nothing charged
    with pytest.raises(ProviderError) as caught:
        a.complete(system="s", prompt="p", station_id="x")
    assert caught.value.charged_usd == 0


def test_r1_a_reserve_failure_sends_nothing_and_charges_nothing(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    a = _adapter(tmp_path, fake, env, BrokenLedger("reserve"))
    with pytest.raises(ProviderError, match="not sent") as caught:
        a.complete(system="s", prompt="p", station_id="x")
    assert caught.value.charged_usd == 0 and fake.requests == []


def test_r5_no_url_header_or_key_in_transport_logs_at_debug(
    tmp_path: Path, fake: FakeProvider, env: Any, caplog: pytest.LogCaptureFixture
) -> None:
    logging.getLogger("httpx").setLevel(logging.NOTSET)
    logging.getLogger("httpcore").setLevel(logging.DEBUG)
    caplog.set_level(logging.DEBUG)
    a = _adapter(tmp_path, fake, env)
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING
    fake.replies = [
        Reply(200, openai_ok().body, {"x-echo": KEY}),
        Reply(500, f"<html>{KEY}</html>".encode(), {"x-echo": KEY}),
    ]
    a.complete(system="s", prompt="p", station_id="x")
    with pytest.raises(ProviderError):
        a.complete(system="s", prompt="p", station_id="x")
    assert "model call fakeai attempt 1: HTTP 200" in caplog.text  # our own, URL-free line
    assert KEY not in caplog.text
    assert fake.base_url not in caplog.text and "127.0.0.1:" not in caplog.text
    assert not [r for r in caplog.records if r.name.startswith(("httpx", "httpcore"))]


def test_r6_the_configured_key_is_removed_from_answers(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    a = _adapter(tmp_path, fake, env)
    split = KEY[:10] + "​" + KEY[10:]
    text = f"key {KEY} upper {KEY.upper()} split {split} other sk-not-our-key-123456"
    body = json.loads(openai_ok().body)
    body["choices"][0]["message"]["content"] = text
    fake.replies = [Reply(body=json.dumps(body).encode())]
    response = a.complete(system="s", prompt="p", station_id="x")
    assert KEY.lower() not in response.text.lower() and "SECRETKEY" not in response.text
    assert response.text.count("***") == 3
    assert "sk-not-our-key-123456" in response.text  # only configured secrets are removed


def test_r6_redact_secrets_leaves_other_text_alone() -> None:
    assert redact_secrets("a sk-abcdef123456 b", ["zzzzzzzzzz"]) == "a sk-abcdef123456 b"
    assert redact_secrets("short", ["abc"]) == "short"  # secrets under 8 chars are ignored
