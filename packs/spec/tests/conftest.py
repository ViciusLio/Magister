"""A local fake OpenAI-compatible server for the live path (ADR 0007): no real network, no
real key. It answers like a model would, with the scripted story's answers, choosing the
station from the system prompt."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from magister import When

from magister_spec import handlers
from magister_spec.stories import STORIES

KEY = "sk-test-SPECLIVE-0123456789abcdef"
SYSTEMS = {
    handlers.CLARIFY_SYSTEM: "clarify",
    handlers.SPEC_SYSTEM: "spec",
    handlers.ACCEPTANCE_SYSTEM: "acceptance",
}


def _first(entry: object) -> str:
    if isinstance(entry, When):
        return entry.answer
    if isinstance(entry, tuple):
        return _first(entry[0])
    return str(entry)


class FakeModel:
    def __init__(self, invalid_first: set[str]) -> None:
        self.answers = {
            station: [_first(e) for e in entries]
            for station, entries in STORIES["SHOP-311"].script.items()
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
    model = FakeModel({"clarify"})
    yield model
    model.server.shutdown()
    model.server.server_close()


def models_config(tmp_path: Path, fake: FakeModel, extra: str = "") -> Path:
    path = tmp_path / "magister.models.yaml"
    path.write_text(
        f"providers:\n  fakeai:\n    kind: openai\n    base_url: {fake.url}\n"
        f"    api_key_env: FAKE_KEY\n    model: fake-live\n    max_tokens: 2000\n"
        f"    prices:\n      fake-live: {{input: 1.0, output: 4.0}}\n{extra}",
        encoding="utf-8",
    )
    return path
