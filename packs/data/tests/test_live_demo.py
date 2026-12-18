"""`magister demo data --live` against a local fake OpenAI-compatible server (ADR 0007).

The fake server answers like a model would, using the pack's simulator script and choosing the
station from the system prompt. No real network and no real key.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from magister import When, verify_records

from magister_data import demo, handlers, load_script

pytest.importorskip("httpx")

KEY = "sk-test-LIVEDEMO-0123456789abcdef"
SYSTEMS = {
    handlers.PROFILE_SYSTEM: "profile",
    handlers.RULES_SYSTEM: "propose_rules",
    handlers.TESTS_SYSTEM: "generate_tests",
    handlers.INSPECT_SYSTEM: "inspect",
}


class FakeModel:
    def __init__(self, invalid_first: set[str]) -> None:
        script = load_script()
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
                        "usage": {"prompt_tokens": 500, "completion_tokens": 300},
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
def fake() -> Iterator[FakeModel]:
    model = FakeModel({"profile"})
    yield model
    model.server.shutdown()
    model.server.server_close()


def config(tmp_path: Path, fake: FakeModel, extra: str = "") -> Path:
    path = tmp_path / "magister.models.yaml"
    path.write_text(
        f"providers:\n  fakeai:\n    kind: openai\n    base_url: {fake.url}\n"
        f"    api_key_env: FAKE_KEY\n    model: fake-live\n    max_tokens: 2000\n"
        f"    prices:\n      fake-live: {{input: 1.0, output: 4.0}}\n{extra}",
        encoding="utf-8",
    )
    return path


def test_live_demo_runs_the_line_with_a_real_adapter(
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
    assert calls[0]["data"]["model_version"] == "fake-live-1"
    assert [c["data"].get("purpose") for c in calls[:2]] == [None, "json_repair"]
    # ADR 0008: real spend is never flagged as a simulation; the people are personas.
    assert not any(r["simulated"] for r in rows)
    assert rows[0]["data"]["model_simulated"] is False
    assert rows[0]["data"]["people_simulated"] is True
    report = (out / "report.html").read_text(encoding="utf-8")
    assert "live model (real calls, billed by the provider)" in report
    assert "no real model" not in report
    # agents send the JSON Schema of the answer to real models; the key only in the header
    assert "JSON Schema" in fake.requests[0]["body"]["messages"][0]["content"]
    assert fake.requests[0]["auth"] == f"Bearer {KEY}"
    # a real model is told the allowed target columns (docs/real-provider-test.md, finding 3)
    rules = [
        r["body"]
        for r in fake.requests
        if r["body"]["messages"][0]["content"].startswith(handlers.RULES_SYSTEM)
    ]
    assert rules and all(
        r["messages"][0]["content"].startswith(handlers.RULES_LIVE_SYSTEM) for r in rules
    )
    # each station sends its own max_tokens (ADR 0023): 4096 for propose_rules
    assert {r["max_tokens"] for r in rules} == {4096}


def test_live_demo_budget_stops_before_calls(
    tmp_path: Path, fake: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_KEY", KEY)
    out = tmp_path / "run"
    argv = ["--live", "--provider", "fakeai", "--models", str(config(tmp_path, fake))]
    # below the worst case: refused before any call, unless explicitly allowed
    assert demo.main([*argv, "--out", str(out), "--budget-usd", "0.001"]) == 2
    assert fake.requests == []
    code = demo.main([*argv, "--out", str(out), "--budget-usd", "0.001", "--allow-low-budget"])
    assert code == 3  # stopped by the Andon, waiting for a manager: nothing published, not success
    assert fake.requests == []
    conn = sqlite3.connect(out / "audit.db")
    rows = [json.loads(r[0]) for r in conn.execute("SELECT record FROM audit ORDER BY seq")]
    conn.close()
    pulled = [r for r in rows if r["type"] == "andon.pulled"]
    assert pulled and pulled[0]["data"]["reason"] == "budget_exceeded"
    assert not [r for r in rows if r["type"] == "andon.released"]  # no money granted by a bot


def test_live_demo_argument_errors(
    tmp_path: Path, fake: FakeModel, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        demo.main(["--live"])
    with pytest.raises(SystemExit):
        demo.main(["--live", "--provider", "x", "--chaos"])
    with pytest.raises(SystemExit):
        demo.main(["--provider", "x"])
    cfg = config(tmp_path, fake)
    assert demo.main(["--live", "--provider", "fakeai", "--models", str(cfg)]) == 2
    assert "FAKE_KEY is not set" in capsys.readouterr().err


def test_audit_of_a_live_run_verifies(
    tmp_path: Path, fake: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_KEY", KEY)
    out = tmp_path / "run"
    cfg = config(tmp_path, fake)
    assert (
        demo.main(["--live", "--provider", "fakeai", "--models", str(cfg), "--out", str(out)]) == 0
    )
    from magister import SqliteAuditStore

    store = SqliteAuditStore(out / "audit.db")
    try:
        for run_id in store.run_ids():
            verify_records(store.records(run_id))
    finally:
        store.close()


@pytest.mark.parametrize("budget", ["nan", "inf", "-1", "0", "1e400"])
def test_live_demo_refuses_non_finite_budgets(budget: str) -> None:
    with pytest.raises(SystemExit):
        demo.main(["--live", "--provider", "x", "--budget-usd", budget])


def test_live_default_budget_is_the_lines_worst_case(
    tmp_path: Path,
    fake: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from magister_data.budget import max_model_calls
    from magister_data.scenario import load_line

    # 4 agents; propose_rules and generate_tests can re-run twice (gate_rules retries); x 2 repair
    assert max_model_calls(load_line(), 1) == 12 and max_model_calls(load_line(), 0) == 6
    monkeypatch.setenv("FAKE_KEY", KEY)
    # no prices: each call is charged 0.05 USD per started 1024 tokens of its max_tokens:
    # profile 2048 (x2), propose_rules 4096 (x6), generate_tests 2048 (x2), inspect 1024 (x2)
    unpriced = tmp_path / "m.yaml"
    unpriced.write_text(
        f"providers:\n  fakeai:\n    kind: openai\n    base_url: {fake.url}\n"
        "    api_key_env: FAKE_KEY\n    model: fake-live\n",
        encoding="utf-8",
    )
    argv = ["--live", "--provider", "fakeai", "--models", str(unpriced)]
    assert demo.main([*argv, "--out", str(tmp_path / "run")]) == 0
    out = capsys.readouterr().out
    assert "worst case for this line: $1.7000 (12 model calls, at most $0.2000 each)" in out
    assert "run budget $1.7001" in out
    with pytest.raises(SystemExit):
        demo.main(["--budget-usd", "1"])  # --budget-usd needs --live


def test_the_worst_case_counts_each_stations_own_model(
    tmp_path: Path, fake: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0023: generate_tests and inspect ask for `small`; if small is the dearer model, the
    line's worst case per call is small's (at their max_tokens: 512), not the host model's."""
    from magister.live import ModelRegistry

    from magister_data.budget import MAX_PROMPT_CHARS, worst_case
    from magister_data.scenario import load_line

    monkeypatch.setenv("FAKE_KEY", KEY)
    path = config(
        tmp_path,
        fake,
        "      fake-dear: {input: 10.0, output: 40.0}\ntiers:\n  small: fakeai/fake-dear\n",
    )
    registry = ModelRegistry.from_file(path)
    router = registry.router("fakeai")
    line = load_line()
    dear = router.routed(model="small", max_tokens=512)
    host = registry.adapter("fakeai")
    prompt = "x" * MAX_PROMPT_CHARS
    dear_call = dear.estimate_max_cost_usd(system="s", prompt=prompt)
    assert dear_call > host.estimate_max_cost_usd(system="s", prompt=prompt)
    assert worst_case(line, router, 1).max_call_usd >= dear_call
    cheap = ModelRegistry.from_file(config(tmp_path, fake)).router("fakeai")  # no tiers
    assert worst_case(line, router, 1).total_usd > worst_case(line, cheap, 1).total_usd
