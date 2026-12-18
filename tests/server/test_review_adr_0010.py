"""Regression tests for the second-model review of ADR 0010 (2026-12-04), server part.

R1: a locked database during a billed call: the call stays in the chain, the run is sealed.
R2: `magister models list --ledger` while a call is in flight recovers and charges nothing.
R4: a live variant whose build_live is not callable stops the server; a pack that fails to
    build a run is a server error, never "the request is not JSON".
R8: strict request fields, duplicate JSON keys, coalesced logs, provider of failed history.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from magister.cli import main
from magister.hosting import LineSpec, RunBundle
from magister.live.ledger import SqliteLedgerStore
from magister.server.config import ConfigError, ServerConfig

from ..live.conftest import KEY, Reply, openai_ok
from . import test_live_lines as shared
from .conftest import bearer, config_data
from .test_live_lines import Live, MakeLive, control_denials, live_toy

fake = shared.fake  # the fixtures are shared with these tests
make_live = shared.make_live


# ---------------------------------------------------------------------------------- R1
def test_r1_a_locked_database_cannot_make_a_billed_call_vanish(make_live: MakeLive) -> None:
    room = make_live(cap="    budget_usd: 1.0")
    assert room.server.store is not None
    registry_store = _ledger_store(room)
    registry_store._conn.execute("PRAGMA busy_timeout = 200")  # give up quickly
    body = openai_ok("billed answer").body

    def handler(h: Any) -> None:  # another process takes the write lock while we are called
        blocker = sqlite3.connect(str(room.server.db), isolation_level=None,
                                  check_same_thread=False)  # fmt: skip
        blocker.execute("BEGIN IMMEDIATE")
        threading.Timer(1.0, _unlock, args=(blocker,)).start()
        h.send_response(200)
        h.send_header("content-length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)

    room.fake.handler = handler
    res = room.start(confirm_live=True)
    assert res.status_code == 201, res.text
    run = res.json()
    assert run["status"] == "failed"
    worst = 0.001089
    assert run["cost_usd"] == pytest.approx(worst, rel=0.01)
    types = [r.type for r in room.server.store.records(run["id"])]
    assert types[-3:] == ["llm.call_failed", "station.failed", "run.ended"]
    verify = room.call("GET", f"/runs/{run['id']}/audit/verify", "marco").json()
    assert verify["ok"] and verify["sealed"]
    # the reservation stays open and keeps counting against the cap until it is recovered
    assert registry_store.reserved("fakeai") == pytest.approx(worst, rel=0.01)


def _ledger_store(room: Live) -> SqliteLedgerStore:
    binding = room.client.app.state.magister.room.live["paid"]  # type: ignore[attr-defined]
    adapter = binding.adapter()
    store: SqliteLedgerStore = adapter.default._ledger._store  # a ModelRouter (ADR 0023)
    return store


# ---------------------------------------------------------------------------------- R2
def test_r2_models_list_never_recovers_a_live_servers_reservation(
    make_live: MakeLive, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    room = make_live(cap="    budget_usd: 1.0")
    store = _ledger_store(room)
    held = store.ledger("fakeai", 1.0).reserve_attempt(0.25)  # a call in flight
    monkeypatch.setenv("FAKE_API_KEY", KEY)
    models = room.server.db.parent / "magister.models.yaml"
    assert main(["models", "--models", str(models), "--ledger", str(room.server.db), "list"]) == 0
    out = capsys.readouterr().out
    assert "spent $0.000000" in out and KEY not in out
    assert store.spent("fakeai") == 0 and store.reserved("fakeai") == pytest.approx(0.25)
    store.ledger("fakeai", 1.0).settle_attempt(held, 0.01)
    assert store.spent("fakeai") == pytest.approx(0.01)  # charged once, at its real cost


# ---------------------------------------------------------------------------------- R4
def test_r4_a_non_callable_build_live_stops_the_server(make_live: MakeLive) -> None:
    broken = dataclasses.replace(live_toy(), build_live="not callable")  # type: ignore[arg-type]
    assert not broken.live_variant
    with pytest.raises(ConfigError, match="has no live variant"):
        make_live(lines={"paid": broken})


def test_r4_a_pack_that_fails_to_build_a_run_is_a_server_error(make_live: MakeLive) -> None:
    def build_live(workspace: Path, llm: Any) -> RunBundle:
        raise TypeError("a bug in the pack")

    spec = dataclasses.replace(live_toy(), build_live=build_live)
    room = make_live(lines={"paid": spec})
    res = room.start(confirm_live=True)
    assert res.status_code == 500
    assert res.json()["error"] == {
        "code": "line_error",
        "message": "line 'paid' failed to prepare a run (TypeError)",
    }
    assert room.server.store.run_ids() == [] and room.fake.requests == []


def test_r4_a_simulated_line_that_fails_to_build_is_a_server_error_too(make_server: Any) -> None:
    def build(workspace: Path) -> RunBundle:
        raise KeyError("x")

    base = live_toy()
    spec = LineSpec(name="toy", title="t", description="d", line=base.line, simulated=True,
                    build=build)  # fmt: skip
    server = make_server(lines={"toy": spec})
    res = server.client.post("/api/v1/runs", json={"line": "toy"}, headers=bearer("marco"))
    assert res.status_code == 500 and res.json()["error"]["code"] == "line_error"


# ---------------------------------------------------------------------------------- R8
@pytest.mark.parametrize("value", [1, 1.0, "true", "1", [True], 0])
def test_r8_confirm_live_must_be_exactly_true(make_live: MakeLive, value: Any) -> None:
    room = make_live()
    res = room.start(confirm_live=value)
    assert res.status_code == 422 and room.fake.requests == []


def test_r8_confirm_live_false_is_not_a_confirmation(make_live: MakeLive) -> None:
    room = make_live()
    res = room.start(confirm_live=False)
    assert res.status_code == 400 and res.json()["error"]["code"] == "confirm_required"


def test_r8_duplicate_json_keys_are_refused(make_live: MakeLive) -> None:
    room = make_live()
    room.fake.replies = [openai_ok()]
    for body in (
        b'{"line":"paid","confirm_live":false,"confirm_live":true}',
        b'{"line":"toy","line":"paid","confirm_live":true}',
    ):
        res = room.client.post(
            "/api/v1/runs",
            content=body,
            headers={**bearer("marco"), "content-type": "application/json"},
        )
        assert res.status_code == 400 and "duplicate keys" in res.json()["error"]["message"]
    assert room.fake.requests == [] and room.server.store.run_ids() == []


@pytest.mark.parametrize("budget", ["1", True, "0.5"])
def test_r8_budget_override_must_be_a_number(budget: Any) -> None:
    with pytest.raises(ValueError):
        ServerConfig.model_validate(
            config_data(live_lines={"paid": {"provider": "fakeai", "budget_usd": budget}})
        )
    ok = ServerConfig.model_validate(
        config_data(live_lines={"paid": {"provider": "fakeai", "budget_usd": 1}})
    )
    assert ok.live_lines is not None and ok.live_lines["paid"].budget_usd == 1


def test_r8_refused_starts_are_logged_once_per_minute(
    make_live: MakeLive, caplog: pytest.LogCaptureFixture
) -> None:
    room = make_live()
    with caplog.at_level(logging.WARNING, logger="magister.server"):
        for _ in range(100):
            assert room.start("vera", confirm_live=True).status_code == 403
    lines = [r for r in caplog.records if "start refused" in r.getMessage()]
    assert len(lines) == 1


def test_r8_failed_history_names_the_provider_of_its_billed_failure(
    make_live: MakeLive,
) -> None:
    room = make_live()
    room.fake.replies = [Reply(500, b"{}")]
    rid = room.start(confirm_live=True).json()["id"]
    again = make_live()  # a restart: only the chain is left
    summary = {r["id"]: r for r in again.call("GET", "/runs", "marco").json()}[rid]
    assert summary["live"] is False and summary["model_provider"] == "fakeai"
    assert summary["cost_usd"] > 0


def test_r3_shutdown_writes_pending_refusal_counts(tmp_path: Path, make_live: MakeLive) -> None:
    room = make_live()
    with TestClient(room.client.app, base_url="https://localhost") as client:  # runs lifespan
        for _ in range(10):
            res = client.post("/api/v1/runs", json={"line": "paid", "confirm_live": True},
                              headers=bearer("vera"))  # fmt: skip
            assert res.status_code == 403
    records = control_denials(room.server.store)
    assert [(r.data["repeats_not_recorded"], "coalesced" in r.data) for r in records] == [
        (0, False),
        (9, True),
    ]


def test_r1_r5_r6_no_key_anywhere_with_a_provider_that_echoes_it(
    make_live: MakeLive, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    room = make_live()
    echo = json.loads(openai_ok().body)
    echo["choices"][0]["message"]["content"] = f"the key is {KEY}"
    echo["model"] = f"fake {KEY}"
    room.fake.replies = [Reply(200, json.dumps(echo).encode(), {"x-echo": KEY})]
    rid = room.start(confirm_live=True).json()["id"]
    gate = room.call("GET", f"/runs/{rid}/gate", "vera")
    assert "the key is ***" in gate.text
    everything = "\n".join(room.responses)
    assert KEY not in everything and KEY not in caplog.text
    assert room.fake.base_url not in caplog.text
    assert KEY.encode() not in room.server.db.read_bytes()


def _unlock(conn: sqlite3.Connection) -> None:
    conn.execute("ROLLBACK")
    conn.close()
