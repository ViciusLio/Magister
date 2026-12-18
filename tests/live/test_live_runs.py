"""A real adapter inside the engine, against the fake provider: audit, budget, redaction, CLI."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel

from magister import Engine, LineDef, RunStatus, SqliteAuditStore, StationContext
from magister.cli import main
from magister.live import ModelRegistry
from magister.live.config import load_models_config
from magister.structured import complete_structured, parse_json_model

from ..conftest import BOB
from .conftest import KEY, FakeProvider, Reply, openai_ok, write_config

LINE = """
name: live
version: 1
budget_usd: {budget}
stations:
  - {{id: think, kind: agent, handler: think}}
"""


class Answer(BaseModel):
    value: int


def think(ctx: StationContext) -> dict[str, Any]:
    answer, _ = complete_structured(
        ctx.llm,
        system="Answer JSON",
        prompt="value?",
        parse=lambda t: parse_json_model(t, Answer),
        repairs=1,
    )
    return {"answer": answer.model_dump()}


_STORES: list[SqliteAuditStore] = []


@pytest.fixture(autouse=True)
def _close_stores() -> Any:
    yield
    while _STORES:
        _STORES.pop().close()


def run_line(tmp_path: Path, fake: FakeProvider, env: Any, budget: float = 1.0, extra: str = ""):  # type: ignore[no-untyped-def]
    reg = ModelRegistry(load_models_config(write_config(tmp_path / "m.yaml", fake, extra)), env)
    db = tmp_path / "audit.db"
    store = SqliteAuditStore(db)
    _STORES.append(store)
    engine = Engine({"think": think}, llm=reg.adapter("fakeai", sleep=lambda s: None),
                    audit_store=store)  # fmt: skip
    run = engine.start(LineDef.from_yaml(LINE.format(budget=budget)), triggered_by=BOB)
    return run, db


def llm_calls(run: Any) -> list[Any]:
    return [r for r in run.audit.records() if r.type == "llm.call"]


def test_live_run_with_repair_is_audited_and_charged(
    tmp_path: Path, fake: FakeProvider, env: Any, spans: InMemorySpanExporter
) -> None:
    fake.replies = [openai_ok("I think it is seven", 100, 10), openai_ok('{"value": 7}', 150, 8)]
    run, db = run_line(tmp_path, fake, env)
    assert run.status is RunStatus.COMPLETED
    calls = llm_calls(run)
    assert [c.data.get("purpose") for c in calls] == [None, "json_repair"]
    assert calls[0].data["provider"] == "fakeai"
    assert calls[0].data["model_version"] == "fake-model-2026"
    expected = (100 + 10 * 10 + 150 + 8 * 10) / 1e6
    assert run.cost_usd == pytest.approx(expected)
    run.audit.verify()
    # the key is nowhere: not in the audit DB, not in span attributes
    assert KEY.encode() not in db.read_bytes()
    for span in spans.get_finished_spans():
        assert KEY not in json.dumps(dict(span.attributes or {}), default=str)
    assert '"value": 7' not in json.dumps(  # no prompt/response content in telemetry
        [dict(s.attributes or {}) for s in spans.get_finished_spans()], default=str
    )


def test_provider_error_is_an_audited_station_failure_without_the_key(
    tmp_path: Path, fake: FakeProvider, env: Any, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    body = json.dumps({"error": {"message": f"Incorrect API key provided: {KEY}"}})
    fake.replies = [Reply(401, body.encode())]
    run, db = run_line(tmp_path, fake, env)
    assert run.status is RunStatus.FAILED
    failed = next(r for r in run.audit.records() if r.type == "station.failed")
    assert failed.data["error_type"] == "ProviderError" and "HTTP 401" in failed.data["error"]
    assert KEY.encode() not in db.read_bytes()
    assert KEY not in caplog.text
    run.audit.verify()


def test_budget_precheck_stops_before_the_http_call(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    fake.replies = [openai_ok('{"value": 1}')]
    run, _ = run_line(tmp_path, fake, env, budget=0.0005)  # worst case ~0.001
    assert run.status is RunStatus.STOPPED
    assert fake.requests == []
    pulled = next(r for r in run.audit.records() if r.type == "andon.pulled")
    assert pulled.data["reason"] == "budget_exceeded" and pulled.data["next_call_max_usd"] > 0


def test_provider_cap_stops_the_line(tmp_path: Path, fake: FakeProvider, env: Any) -> None:
    run, _ = run_line(tmp_path, fake, env, budget=5.0, extra="    budget_usd: 0.0001")
    assert run.status is RunStatus.STOPPED and fake.requests == []
    pulled = next(r for r in run.audit.records() if r.type == "andon.pulled")
    assert pulled.data["reason"] == "provider_budget_exceeded"


def test_still_invalid_output_fails_the_station(
    tmp_path: Path, fake: FakeProvider, env: Any
) -> None:
    fake.replies = [openai_ok("nope"), openai_ok('{"value": "seven"}')]
    run, _ = run_line(tmp_path, fake, env)
    assert run.status is RunStatus.FAILED
    failed = next(r for r in run.audit.records() if r.type == "station.failed")
    assert failed.data["error_type"] == "StructuredOutputError"
    assert len(llm_calls(run)) == 2


# ---------------------------------------------------------------- CLI
def test_models_list_never_prints_the_key(
    tmp_path: Path,
    fake: FakeProvider,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = write_config(tmp_path / "m.yaml", fake)
    monkeypatch.setenv("FAKE_API_KEY", KEY)
    assert main(["models", "--models", str(cfg), "list"]) == 0
    out = capsys.readouterr().out
    assert "fakeai" in out and "FAKE_API_KEY" in out and "yes" in out
    assert KEY not in out
    monkeypatch.delenv("FAKE_API_KEY")
    assert main(["models", "--models", str(cfg), "list"]) == 0
    assert " no" in capsys.readouterr().out


def test_models_check_ok_and_fail(
    tmp_path: Path,
    fake: FakeProvider,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = write_config(tmp_path / "m.yaml", fake)
    monkeypatch.setenv("FAKE_API_KEY", KEY)
    monkeypatch.setenv("MAGISTER_MODELS", str(cfg))
    fake.replies = [openai_ok("ok", 20, 1)]
    assert main(["models", "check", "--provider", "fakeai"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("ok    fakeai") and "tokens 20/1" in out
    assert fake.requests[0]["body"]["max_tokens"] == 16
    fake.replies = [Reply(401, json.dumps({"error": KEY}).encode())]
    assert main(["models", "check", "--provider", "fakeai"]) == 1
    out = capsys.readouterr().out
    assert out.startswith("FAIL  fakeai") and KEY not in out
    assert main(["models", "check", "--provider", "nope"]) == 1


def test_models_check_missing_key(
    tmp_path: Path, fake: FakeProvider, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = write_config(tmp_path / "m.yaml", fake)
    assert main(["models", "--models", str(cfg), "check", "--provider", "fakeai"]) == 1
    assert "FAKE_API_KEY is not set" in capsys.readouterr().out
    assert fake.requests == []
