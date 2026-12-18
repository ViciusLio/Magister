"""`magister demo hr --live` against a local fake OpenAI-compatible server (ADR 0007).

The fake answers like a model would, with the pack's script, choosing the station from the
system prompt. No real network and no real key.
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

from magister_hr import demo, generator, handlers
from magister_hr.script import answers_by_station

pytest.importorskip("httpx")

KEY = "sk-test-HRLIVE-0123456789abcdef"
SYSTEMS = {
    handlers.JD_SYSTEM: "job_description",
    handlers.EVIDENCE_SYSTEM: "evidence",
    handlers.KIT_SYSTEM: "interview_kit",
}


class FakeModel:
    def __init__(self) -> None:
        self.answers = {k: list(v) for k, v in answers_by_station(generator.build("en", 7)).items()}
        self.requests: list[dict[str, Any]] = []
        model = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                model.requests.append({"auth": self.headers.get("authorization"), "body": body})
                system = body["messages"][0]["content"]
                station = next(v for k, v in SYSTEMS.items() if system.startswith(k))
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
    model = FakeModel()
    yield model
    model.server.shutdown()
    model.server.server_close()


def config(tmp_path: Path, fake: FakeModel) -> Path:
    path = tmp_path / "magister.models.yaml"
    path.write_text(
        f"providers:\n  fakeai:\n    kind: openai\n    base_url: {fake.url}\n"
        f"    api_key_env: FAKE_KEY\n    model: fake-live\n    max_tokens: 4000\n"
        f"    prices:\n      fake-live: {{input: 1.0, output: 4.0}}\n",
        encoding="utf-8",
    )
    return path


def _rows(db: Path) -> list[dict[str, Any]]:
    conn = sqlite3.connect(db)
    try:
        return [json.loads(r[0]) for r in conn.execute("SELECT record FROM audit ORDER BY seq")]
    finally:
        conn.close()


def test_live_demo_runs_the_round_with_a_real_adapter(
    tmp_path: Path,
    fake: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("FAKE_KEY", KEY)
    out = tmp_path / "run"
    argv = ["--live", "--provider", "fakeai", "--models", str(config(tmp_path, fake))]
    code = demo.main([*argv, "--workdir", str(out), "--persona", "careful"])
    printed = capsys.readouterr().out
    assert code == 0, printed
    assert "real, billed calls" in printed and KEY not in printed
    assert "Run budget: $0.75 (the line's worst case" in printed  # not a simulator-sized cap
    assert _rows(out / "audit.db")[0]["data"]["budget_usd"] == 0.75
    assert KEY.encode() not in (out / "audit.db").read_bytes()
    rows = _rows(out / "audit.db")
    calls = [r for r in rows if r["type"] == "llm.call"]
    assert {c["data"]["provider"] for c in calls} == {"fakeai"}
    assert not any(r["simulated"] for r in rows)  # ADR 0008: real spend is never a rehearsal
    assert rows[0]["data"]["model_simulated"] is False
    assert rows[0]["data"]["people_simulated"] is True
    assert "JSON Schema" in fake.requests[0]["body"]["messages"][0]["content"]
    assert fake.requests[0]["auth"] == f"Bearer {KEY}"
    assert (out / "outbox" / f"{generator.ROUND_ID}.decision.json").exists()


def test_live_budget_stops_before_any_call(
    tmp_path: Path, fake: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_KEY", KEY)
    out = tmp_path / "run"
    argv = ["--live", "--provider", "fakeai", "--models", str(config(tmp_path, fake))]
    assert demo.main([*argv, "--workdir", str(out), "--budget-usd", "0.001"]) == 0
    assert fake.requests == []
    pulled = [r for r in _rows(out / "audit.db") if r["type"] == "andon.pulled"]
    assert pulled and pulled[0]["data"]["reason"] == "budget_exceeded"


def test_live_needs_the_key(
    tmp_path: Path, fake: FakeModel, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = config(tmp_path, fake)
    assert demo.main(["--live", "--provider", "fakeai", "--models", str(cfg)]) == 2
    assert "FAKE_KEY is not set" in capsys.readouterr().err
