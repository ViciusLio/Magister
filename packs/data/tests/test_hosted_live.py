"""ADR 0010: `retail_sales_live`, the retail line with a real model, through the Control Room
against a local fake OpenAI-compatible server (no real network, no real key)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from magister import MagisterError, SqliteAuditStore
from magister.hosting import discover_lines
from magister.server.config import ServerConfig, hash_token

from magister_data.hosted import LIVE_NAME, NAME, retail_sales_live

# The server and live extras may be missing (the core-only CI job): skipped there.
TestClient: Any = pytest.importorskip("fastapi.testclient").TestClient
pytest.importorskip("httpx")
_app: Any = pytest.importorskip("magister.server.app")
create_app, live_setup = _app.create_app, _app.live_setup
KEY: str = pytest.importorskip("test_live_demo").KEY
FakeModel: Any = pytest.importorskip("test_live_demo").FakeModel

TOKENS = {
    "anna": "fake-token-anna-architect-0000000000",
    "vera": "fake-token-vera-validator-0000000000",
    "marco": "fake-token-marco-manager-00000000000",
}
ROLES = {"anna": "architect", "vera": "validator", "marco": "manager"}
REFUNDS = "Rule R5 drops every negative amount, but those rows are refunds: keep them."


def bearer(who: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKENS[who]}"}


def test_the_live_variant_is_registered_but_needs_a_host_model(tmp_path: Path) -> None:
    lines, problems = discover_lines()
    assert problems == []
    spec = lines[LIVE_NAME]
    assert spec.live_variant and not lines[NAME].live_variant
    assert spec.line.fingerprint() == lines[NAME].line.fingerprint()  # the same line
    with pytest.raises(MagisterError, match="needs a real model"):
        retail_sales_live().build(tmp_path)


def test_without_opt_in_the_control_room_does_not_host_it(tmp_path: Path) -> None:
    config = ServerConfig.model_validate(
        {"principals": [{"id": "anna", "role": "architect", "token_sha256": "0" * 64}]}
    )
    lines, _ = discover_lines()
    hosted, live, _, registry = live_setup(config, lines, db=tmp_path / "x.db")
    assert NAME in hosted and LIVE_NAME not in hosted and live == {} and registry is None


@pytest.fixture
def fake() -> Iterator[Any]:
    model = FakeModel(set())
    yield model
    model.server.shutdown()
    model.server.server_close()


@pytest.fixture
def client(tmp_path: Path, fake: Any) -> Iterator[tuple[Any, Path]]:
    models = tmp_path / "magister.models.yaml"
    models.write_text(
        f"providers:\n  fakeai:\n    kind: openai\n    base_url: {fake.url}\n"
        f"    api_key_env: FAKE_KEY\n    model: fake-live\n    max_tokens: 2000\n"
        f"    budget_usd: 5\n    prices:\n      fake-live: {{input: 1.0, output: 4.0}}\n",
        encoding="utf-8",
    )
    config = ServerConfig.model_validate(
        {
            "principals": [
                {"id": n, "role": r, "token_sha256": hash_token(TOKENS[n])}
                for n, r in ROLES.items()
            ],
            "live_lines": {LIVE_NAME: {"provider": "fakeai", "budget_usd": 0.5}},
            "models_config": str(models),
        }
    )
    db = tmp_path / "magister.db"
    lines, _ = discover_lines()
    hosted, live, providers, registry = live_setup(config, lines, db=db, environ={"FAKE_KEY": KEY})
    workspace = tmp_path / "work"
    workspace.mkdir()
    store = SqliteAuditStore(db)
    app = create_app(
        config,
        audit_key=b"k" * 32,
        store=store,
        lines=hosted,
        workspace_dir=workspace,
        live=live,
        providers=providers,
    )
    yield TestClient(app, base_url="https://localhost"), db
    store.close()
    registry.close()


def _decide(client: Any, rid: str, decision: str, note: str = "") -> dict[str, Any]:
    gate = client.get(f"/api/v1/runs/{rid}/gate", headers=bearer("vera")).json()
    body: dict[str, Any] = {
        "decision": decision,
        "note": note,
        "seen_sha256": {a["id"]: a["content_sha256"] for a in gate["artifacts"]},
    }
    res = client.post(
        f"/api/v1/runs/{rid}/gates/{gate['request_id']}/decision", json=body, headers=bearer("vera")
    )
    assert res.status_code == 200, res.text
    result: dict[str, Any] = res.json()
    return result


def test_a_manager_runs_retail_sales_live_end_to_end(client: tuple[Any, Path], fake: Any) -> None:
    http, db = client
    assert http.post("/api/v1/runs", json={"line": LIVE_NAME, "confirm_live": True},
                     headers=bearer("vera")).status_code == 403  # fmt: skip
    res = http.post(
        "/api/v1/runs", json={"line": LIVE_NAME, "confirm_live": True}, headers=bearer("marco")
    )
    assert res.status_code == 201, res.text
    run = res.json()
    rid = run["id"]
    assert (run["model_simulated"], run["people_simulated"], run["simulated"]) == (
        False,
        False,
        False,
    )
    assert (run["model_provider"], run["model_name"], run["budget_usd"]) == (
        "fakeai",
        "fake-live",
        0.5,
    )
    assert run["pending_gate"]["gate_id"] == "gate_profile"
    _decide(http, rid, "approve", "profile ok")
    _decide(http, rid, "reject", REFUNDS)
    _decide(http, rid, "approve", "refunds kept")
    final = _decide(http, rid, "approve", "publish")
    assert final["status"] == "completed", final
    assert final["cost_usd"] > 0
    detail = http.get(f"/api/v1/runs/{rid}", headers=bearer("marco")).json()
    calls = [r for r in detail["timeline"] if r["type"] == "llm.call"]
    assert calls and {c["data"]["provider"] for c in calls} == {"fakeai"}
    # agents ask the real model with the JSON Schema of their answer (repairs on, as --live)
    assert "JSON Schema" in fake.requests[0]["body"]["messages"][0]["content"]
    verify = http.get(f"/api/v1/runs/{rid}/audit/verify", headers=bearer("marco")).json()
    assert verify["ok"] and verify["sealed"]
    assert KEY.encode() not in db.read_bytes()
    assert KEY not in json.dumps(detail)


def test_demo_live_records_spend_in_a_ledger_file(
    tmp_path: Path, fake: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from magister.live.ledger import SqliteLedgerStore

    from magister_data import demo

    models = tmp_path / "m.yaml"
    models.write_text(
        f"providers:\n  fakeai:\n    kind: openai\n    base_url: {fake.url}\n"
        f"    api_key_env: FAKE_KEY\n    model: fake-live\n    max_tokens: 2000\n"
        f"    prices:\n      fake-live: {{input: 1.0, output: 4.0}}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("FAKE_KEY", KEY)
    ledger = tmp_path / "spend.db"
    argv = ["--live", "--provider", "fakeai", "--models", str(models), "--ledger", str(ledger)]
    assert demo.main([*argv, "--out", str(tmp_path / "run")]) == 0
    store = SqliteLedgerStore(ledger)
    assert store.spent("fakeai") > 0 and store.recovered == []
    store.close()
    assert KEY.encode() not in ledger.read_bytes()
    with pytest.raises(SystemExit):
        demo.main(["--ledger", str(ledger)])  # --ledger needs --live
