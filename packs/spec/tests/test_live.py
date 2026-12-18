"""`magister demo spec --live` and `change_request_spec_live` against a local fake server."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from conftest import KEY, FakeModel, models_config
from magister_spec import demo
from magister_spec.hosted import LIVE_NAME, NAME

pytest.importorskip("httpx")  # the live extra


def _rows(db: Path) -> list[dict[str, Any]]:
    conn = sqlite3.connect(db)
    try:
        return [json.loads(r[0]) for r in conn.execute("SELECT record FROM audit ORDER BY seq")]
    finally:
        conn.close()


def test_live_demo_runs_the_line_with_a_real_adapter(
    tmp_path: Path, fake: FakeModel, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setenv("FAKE_KEY", KEY)
    out = tmp_path / "run"
    argv = ["--live", "--provider", "fakeai", "--models", str(models_config(tmp_path, fake))]
    code = demo.main([*argv, "--workdir", str(out)])
    printed = capsys.readouterr().out
    assert code == 0, printed
    assert "real, billed calls" in printed and KEY not in printed
    assert (out / "outbox" / "SHOP-311.spec.json").is_file()
    db = out / "audit.db"
    assert KEY.encode() not in db.read_bytes()
    rows = _rows(db)
    calls = [r for r in rows if r["type"] == "llm.call"]
    assert {c["data"]["provider"] for c in calls} == {"fakeai"}
    assert [c["data"].get("purpose") for c in calls[:2]] == [None, "json_repair"]
    # ADR 0008: real spend is never flagged as a simulation; the people are personas.
    assert not any(r["simulated"] for r in rows)
    assert rows[0]["data"]["model_simulated"] is False
    assert rows[0]["data"]["budget_usd"] > 0  # the computed worst case
    # a live model asks its own questions: the careful persona accepts every assumption
    edit = next(r for r in rows if r["type"] == "gate.decided" and r["data"]["decision"] == "edit")
    assert edit["data"]["note"].startswith("Accepted the assumptions of Q1")
    # agents send the JSON Schema of the answer to real models; the key only in the header
    assert '"properties"' in fake.requests[0]["body"]["messages"][0]["content"]
    assert fake.requests[0]["auth"] == f"Bearer {KEY}"


def test_live_budget_stops_before_any_call(
    tmp_path: Path, fake: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_KEY", KEY)
    argv = ["--live", "--provider", "fakeai", "--models", str(models_config(tmp_path, fake))]
    low = [*argv, "--workdir", str(tmp_path / "r"), "--budget-usd", "0.001"]
    assert demo.main(low) == 2  # below the worst case: refused before any call
    code = demo.main([*low, "--allow-low-budget"])
    assert code == demo.EXIT_STOPPED  # stopped is not success
    assert fake.requests == []
    pulled = [r for r in _rows(tmp_path / "r" / "audit.db") if r["type"] == "andon.pulled"]
    assert pulled and pulled[0]["data"]["reason"] == "budget_exceeded"


def test_live_needs_the_key(
    tmp_path: Path, fake: FakeModel, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["--live", "--provider", "fakeai", "--models", str(models_config(tmp_path, fake))]
    assert demo.main(argv) == 2
    assert "FAKE_KEY is not set" in capsys.readouterr().err


def test_live_reads_your_own_request_file(
    tmp_path: Path, fake: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_KEY", KEY)
    mine = tmp_path / "PAY-31.md"
    mine.write_text("# Pay by link\n\nCustomers pay an invoice from a link.\n", encoding="utf-8")
    argv = ["--live", "--provider", "fakeai", "--models", str(models_config(tmp_path, fake))]
    assert demo.main([*argv, "--request", str(mine), "--workdir", str(tmp_path / "w")]) == 0
    doc = json.loads((tmp_path / "w" / "outbox" / "PAY-31.spec.json").read_text("utf-8"))
    assert doc["key"] == "PAY-31" and doc["request_title"] == "Pay by link"


# ------------------------------------------------------------------ Control Room
TOKENS = {
    "marco": "fake-token-marco-manager-00000000000",
    "giulia": "fake-token-giulia-validator-0000000",
    "paolo": "fake-token-paolo-validator-00000000",
}
ROLES = {"marco": "manager", "giulia": "validator", "paolo": "validator"}


def bearer(who: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKENS[who]}"}


@pytest.fixture
def client(tmp_path: Path) -> Iterator[Any]:
    test_client: Any = pytest.importorskip("fastapi.testclient").TestClient
    app_module: Any = pytest.importorskip("magister.server.app")
    from magister import SqliteAuditStore
    from magister.hosting import discover_lines
    from magister.server.config import ServerConfig, hash_token

    model = FakeModel(set())
    models = models_config(tmp_path, model, "    budget_usd: 5\n")
    config = ServerConfig.model_validate(
        {
            "principals": [
                {"id": n, "role": r, "token_sha256": hash_token(TOKENS[n])}
                for n, r in ROLES.items()
            ],
            "live_lines": {LIVE_NAME: {"provider": "fakeai"}},  # budget: the worst case
            "models_config": str(models),
        }
    )
    db = tmp_path / "magister.db"
    lines, _ = discover_lines()
    hosted, live, providers, registry = app_module.live_setup(
        config, lines, db=db, environ={"FAKE_KEY": KEY}
    )
    workspace = tmp_path / "work"
    workspace.mkdir()
    store = SqliteAuditStore(db)
    app = app_module.create_app(
        config,
        audit_key=b"k" * 32,
        store=store,
        lines=hosted,
        workspace_dir=workspace,
        live=live,
        providers=providers,
    )
    yield test_client(app, base_url="https://localhost"), workspace
    store.close()
    registry.close()
    model.server.shutdown()
    model.server.server_close()


def _decide(http: Any, rid: str, who: str, decision: str, note: str = "",
            edit: Any = None) -> dict[str, Any]:  # fmt: skip
    gate = http.get(f"/api/v1/runs/{rid}/gate", headers=bearer(who)).json()
    body: dict[str, Any] = {
        "decision": decision,
        "note": note,
        "seen_sha256": {a["id"]: a["content_sha256"] for a in gate["artifacts"]},
    }
    if edit is not None:
        (art,) = gate["artifacts"]
        body["replacements"] = {art["id"]: json.dumps(edit(json.loads(art["content"])))}
    res = http.post(
        f"/api/v1/runs/{rid}/gates/{gate['request_id']}/decision", json=body, headers=bearer(who)
    )
    assert res.status_code == 200, res.text
    result: dict[str, Any] = res.json()
    return result


def _answer(payload: dict[str, Any]) -> dict[str, Any]:
    answers = {"Q1": "The last 36 months.", "Q3": "Yes, verified guest emails."}
    items = [
        {**i, "answer": answers.get(i["id"]), "accept_assumption": i["id"] not in answers}
        for i in payload["items"]
    ]
    return {**payload, "items": items}


@pytest.mark.parametrize("line", [NAME, LIVE_NAME])
def test_people_run_the_line_in_the_control_room(client: Any, line: str) -> None:
    http, workspace = client
    lines = {x["name"] for x in http.get("/api/v1/lines", headers=bearer("marco")).json()}
    assert {NAME, LIVE_NAME} <= lines
    body: dict[str, Any] = {"line": line, **({"confirm_live": True} if line == LIVE_NAME else {})}
    res = http.post("/api/v1/runs", json=body, headers=bearer("marco"))
    assert res.status_code == 201, res.text
    rid = res.json()["id"]
    _decide(http, rid, "giulia", "edit", "answered Q1 and Q3", _answer)
    _decide(http, rid, "paolo", "approve", "answers read")
    _decide(http, rid, "giulia", "approve", "requirements ok")
    _decide(http, rid, "giulia", "reject", "R4 has no acceptance criterion.")
    _decide(http, rid, "giulia", "approve", "criteria ok")
    final = _decide(http, rid, "giulia", "approve", "publish")
    assert final["status"] == "completed", final
    assert list(workspace.rglob("SHOP-311.spec.md"))
    verify = http.get(f"/api/v1/runs/{rid}/audit/verify", headers=bearer("marco")).json()
    assert verify["ok"] and verify["sealed"]


# A provider without prices, as in docs/demo.md: every call is charged its cap (0.05 USD).
UNPRICED = (
    "providers:\n  fakeai:\n    kind: openai\n    base_url: {url}\n"
    "    api_key_env: FAKE_KEY\n    model: fake-live\n    budget_usd: 1.00\n"
)


def test_worst_case_is_computed_from_the_line(
    tmp_path: Path, fake: FakeModel, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    from magister_spec.budget import max_model_calls

    line = demo.line_definition()
    # three agents, each re-run at most twice by its own gate, each run with one repair
    assert max_model_calls(line, 0) == 9 and max_model_calls(line, 1) == 18
    monkeypatch.setenv("FAKE_KEY", KEY)
    models = tmp_path / "m.yaml"
    models.write_text(UNPRICED.format(url=fake.url), encoding="utf-8")
    code = demo.main(["--live", "--provider", "fakeai", "--models", str(models),
                      "--workdir", str(tmp_path / "w")])  # fmt: skip
    out = capsys.readouterr().out
    assert code == 0, out  # the default budget covers the whole run
    assert "worst case for this line: $0.9000 (18 model calls, at most $0.0500 each)" in out
    assert _rows(tmp_path / "w" / "audit.db")[0]["data"]["budget_usd"] == 0.9001


def test_a_budget_below_the_worst_case_stops_with_exit_3(
    tmp_path: Path, fake: FakeModel, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    """The case from the demo runbook: 0.10 USD with 0.05 USD per call stops after 2 calls."""
    monkeypatch.setenv("FAKE_KEY", KEY)
    models = tmp_path / "m.yaml"
    models.write_text(UNPRICED.format(url=fake.url), encoding="utf-8")
    code = demo.main(["--live", "--provider", "fakeai", "--models", str(models),
                      "--budget-usd", "0.10", "--allow-low-budget",
                      "--workdir", str(tmp_path / "w")])  # fmt: skip
    out = capsys.readouterr().out
    assert code == demo.EXIT_STOPPED == 3
    assert "below the worst case" in out and "budget_exceeded" in out
    assert len(fake.requests) == 2  # clarify and its repair; spec would exceed the budget
    assert not (tmp_path / "w" / "outbox").exists()
