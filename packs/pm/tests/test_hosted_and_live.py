"""Hosting through `magister.lines`, and `magister demo pm --live` against a fake HTTP model."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from magister import Engine, MemoryAuditStore, Principal, Role, RunStatus, SimClock, When
from magister.hosting import discover_lines

from magister_pm import demo, handlers, hosted
from magister_pm.generator import generate
from magister_pm.sim import build_script

KEY = "sk-test-PMLIVE-0123456789abcdef"
SYSTEMS = {
    handlers.STATUS_SYSTEM: "status_draft",
    handlers.RAID_SYSTEM: "raid",
    handlers.STAKEHOLDER_SYSTEM: "stakeholder_report",
}


def test_both_lines_are_discovered_and_only_one_is_live() -> None:
    lines, problems = discover_lines()
    assert not [p for p in problems if "pm_" in p]
    assert lines["pm_weekly_status"].simulated
    live = lines["pm_weekly_status_live"]
    assert live.live_variant and not live.simulated
    with pytest.raises(Exception, match="real model"):
        live.build(Path("."))


def test_a_hosted_run_waits_at_the_first_gate_with_real_people(tmp_path: Path) -> None:
    spec = hosted.pm_weekly_status()
    bundle = spec.build(tmp_path)
    engine = Engine(
        dict(bundle.handlers),
        llm=bundle.llm,
        audit_store=MemoryAuditStore(),
        clock=SimClock(),
        people_simulated=True,
    )
    run = engine.start(
        spec.line,
        triggered_by=Principal.human("boss", Role.ARCHITECT),
        initial=dict(bundle.initial),
    )
    assert run.status is RunStatus.AWAITING_GATE and run.pending_gate is not None
    assert run.pending_gate.gate_id == "gate_report"


class FakeModel:
    """Answers like a model that follows the script; `invalid_first` makes one answer prose."""

    def __init__(self, tmp: Path, invalid_first: set[str]) -> None:
        generate(tmp / "probe")
        script = build_script(tmp / "probe")
        self.answers: dict[str, list[str]] = {
            station: [
                e.answer if isinstance(e, When) else e[0].answer if isinstance(e, tuple) else str(e)
                for e in entries
            ]
            for station, entries in script.items()
        }
        self.invalid_first = set(invalid_first)
        self.requests: list[dict[str, Any]] = []
        model = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                model.requests.append({"auth": self.headers.get("authorization"), "body": body})
                system = body["messages"][0]["content"]
                station = next(v for k, v in SYSTEMS.items() if system.startswith(k))
                if station in model.invalid_first:
                    model.invalid_first.discard(station)
                    text = "Sorry, here is my answer in prose."
                else:
                    text = model.answers[station].pop(0)
                reply = json.dumps(
                    {
                        "model": "fake-live-1",
                        "choices": [{"message": {"role": "assistant", "content": text}}],
                        "usage": {"prompt_tokens": 900, "completion_tokens": 400},
                    }
                ).encode()
                self.send_response(200)
                self.send_header("content-length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"


@pytest.fixture
def fake(tmp_path: Path) -> Iterator[FakeModel]:
    pytest.importorskip("httpx")
    model = FakeModel(tmp_path, {"raid"})
    yield model
    model.server.shutdown()
    model.server.server_close()


def config(tmp_path: Path, fake: FakeModel) -> Path:
    path = tmp_path / "magister.models.yaml"
    path.write_text(
        f"providers:\n  fakeai:\n    kind: openai\n    base_url: {fake.url}\n"
        "    api_key_env: FAKE_KEY\n    model: fake-live\n    max_tokens: 3000\n"
        "    prices:\n      fake-live: {input: 1.0, output: 4.0}\n",
        encoding="utf-8",
    )
    return path


def test_live_demo_runs_with_a_real_adapter_and_re_asks_after_a_failed_check(
    tmp_path: Path,
    fake: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("FAKE_KEY", KEY)
    out = tmp_path / "run"
    argv = ["--live", "--provider", "fakeai", "--models", str(config(tmp_path, fake))]
    code = demo.main([*argv, "--out", str(out), "--persona", "careful"])
    printed = capsys.readouterr().out
    assert code == 0, printed
    assert "live model: not compared" in printed and KEY not in printed
    db = out / "audit.db"
    assert KEY.encode() not in db.read_bytes()
    conn = sqlite3.connect(db)
    rows = [json.loads(r[0]) for r in conn.execute("SELECT record FROM audit ORDER BY seq")]
    conn.close()
    calls = [r for r in rows if r["type"] == "llm.call"]
    assert {c["data"]["provider"] for c in calls} == {"fakeai"}
    assert not any(r["simulated"] for r in rows)  # ADR 0008: real spend is never a simulation
    purposes = [c["data"].get("purpose") for c in calls]
    assert "json_repair" in purposes  # the prose answer of the RAID station was repaired once
    # the bad first status draft was shown its problems and re-asked once, before any person
    first_draft_calls = [
        r
        for r in fake.requests
        if r["body"]["messages"][0]["content"].startswith(handlers.STATUS_SYSTEM)
    ]
    assert (
        "deterministic check found these problems"
        in first_draft_calls[1]["body"]["messages"][-1]["content"]
    )
    assert "JSON Schema" in fake.requests[0]["body"]["messages"][0]["content"]
    assert fake.requests[0]["auth"] == f"Bearer {KEY}"
    assert (out / "outbox" / "weekly_status_2026-11-27.md").is_file()


def test_live_budget_stops_before_any_call(
    tmp_path: Path, fake: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_KEY", KEY)
    out = tmp_path / "run"
    argv = ["--live", "--provider", "fakeai", "--models", str(config(tmp_path, fake))]
    # below the worst case: refused before any call, unless explicitly allowed
    assert demo.main([*argv, "--out", str(out), "--budget-usd", "0.001"]) == 2
    assert fake.requests == []
    low = [*argv, "--out", str(out), "--budget-usd", "0.001", "--allow-low-budget"]
    assert demo.main(low) == 3  # stopped by the Andon: not success
    assert fake.requests == []


def test_live_argument_errors(
    tmp_path: Path, fake: FakeModel, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        demo.main(["--live"])
    with pytest.raises(SystemExit):
        demo.main(["--provider", "x"])
    with pytest.raises(SystemExit):
        demo.main(["--live", "--provider", "x", "--budget-usd", "nan"])
    cfg = config(tmp_path, fake)
    assert demo.main(["--live", "--provider", "fakeai", "--models", str(cfg)]) == 2
    assert "FAKE_KEY is not set" in capsys.readouterr().err


def test_offline_demo_main_exit_codes(tmp_path: Path) -> None:
    assert demo.main(["--out", str(tmp_path / "a")]) == 0
    assert demo.main(["--persona", "rubberstamp", "--out", str(tmp_path / "b")]) == 0
    assert demo.main(["--persona", "absent", "--out", str(tmp_path / "c")]) == 0
    assert demo.main(["--out", str(tmp_path / "a"), "--format", "csv"]) == 0  # folder reuse


def test_your_own_export_needs_a_live_model_and_is_validated(
    tmp_path: Path,
    fake: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mine = tmp_path / "mine"
    generate(mine)
    with pytest.raises(SystemExit):
        demo.main(["--inbox", str(mine)])
    monkeypatch.setenv("FAKE_KEY", KEY)
    argv = ["--live", "--provider", "fakeai", "--models", str(config(tmp_path, fake))]
    (mine / "issues.json").write_text("{not json", encoding="utf-8")
    assert demo.main([*argv, "--inbox", str(mine), "--out", str(tmp_path / "bad")]) == 1
    assert "issues.json" in capsys.readouterr().err
    generate(mine)
    assert demo.main([*argv, "--inbox", str(mine), "--out", str(tmp_path / "ok")]) == 0
    assert "32 tickets read from" in capsys.readouterr().out


def test_live_default_budget_is_the_lines_worst_case(
    tmp_path: Path,
    fake: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from magister_pm.budget import max_model_calls
    from magister_pm.scenario import load_line

    # 3 agents x up to 3 runs (gate retries) x 2 asks (grounding re-ask) x 2 (one JSON repair)
    assert max_model_calls(load_line(), 1) == 36 and max_model_calls(load_line(), 0) == 18
    monkeypatch.setenv("FAKE_KEY", KEY)
    unpriced = tmp_path / "m.yaml"  # no prices: every call is charged its cap, 0.05 USD
    unpriced.write_text(
        f"providers:\n  fakeai:\n    kind: openai\n    base_url: {fake.url}\n"
        "    api_key_env: FAKE_KEY\n    model: fake-live\n",
        encoding="utf-8",
    )
    argv = ["--live", "--provider", "fakeai", "--models", str(unpriced)]
    assert demo.main([*argv, "--out", str(tmp_path / "run")]) == 0
    out = capsys.readouterr().out
    assert "worst case for this line: $1.8000 (36 model calls, at most $0.0500 each)" in out
    assert "run budget $1.8001" in out
    with pytest.raises(SystemExit):
        demo.main(["--budget-usd", "1"])  # --budget-usd needs --live
