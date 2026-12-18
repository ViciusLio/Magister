"""A local fake provider: an HTTP server on 127.0.0.1 with scripted replies. No real network."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

KEY = "sk-test-SECRETKEY-0123456789abcdef"


@dataclass
class Reply:
    status: int = 200
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    delay: float = 0.0


def openai_ok(text: str = "hello", tokens_in: int = 100, tokens_out: int = 20) -> Reply:
    body = {
        "id": "x",
        "model": "fake-model-2026",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text}}],
        "usage": {"prompt_tokens": tokens_in, "completion_tokens": tokens_out},
    }
    return Reply(body=json.dumps(body).encode())


def anthropic_ok(text: str = "hello", tokens_in: int = 100, tokens_out: int = 20) -> Reply:
    body = {
        "id": "msg_x",
        "type": "message",
        "model": "claude-fake-2026",
        "content": [{"type": "text", "text": text}],
        "usage": {"input_tokens": tokens_in, "output_tokens": tokens_out},
    }
    return Reply(body=json.dumps(body).encode())


class FakeProvider:
    def __init__(self) -> None:
        self.replies: list[Reply] = []
        self.requests: list[dict[str, Any]] = []
        # optional: writes the whole response itself (slow drips, raw bytes)
        self.handler: Any = None
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("content-length", "0"))
                raw = self.rfile.read(length)
                provider.requests.append(
                    {
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": json.loads(raw or b"{}"),
                    }
                )
                if provider.handler is not None:
                    provider.handler(self)
                    return
                reply = provider.replies.pop(0) if provider.replies else Reply(500, b"{}")
                if reply.delay:
                    time.sleep(reply.delay)
                try:
                    self.send_response(reply.status)
                    for k, v in reply.headers.items():
                        self.send_header(k, v)
                    self.send_header("content-length", str(len(reply.body)))
                    self.end_headers()
                    self.wfile.write(reply.body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake() -> Iterator[FakeProvider]:
    server = FakeProvider()
    yield server
    server.close()


def write_config(path: Path, fake: FakeProvider, extra: str = "", mode: int = 0o600) -> Path:
    path.write_text(
        f"""
version: 1
providers:
  fakeai:
    kind: openai
    base_url: {fake.base_url}/v1
    api_key_env: FAKE_API_KEY
    model: fake-model
    max_tokens: 100
    timeout_s: 2
    max_retries: 2
    prices:
      fake-model: {{input: 1.0, output: 10.0}}
{extra}
  fakeclaude:
    kind: anthropic
    base_url: {fake.base_url}
    api_key_env: FAKE_API_KEY
    model: claude-fake
    max_tokens: 100
    prices:
      claude-fake: {{input: 2.0, output: 10.0}}
""",
        encoding="utf-8",
    )
    path.chmod(mode)
    return path


@pytest.fixture
def env() -> dict[str, str]:
    return {"FAKE_API_KEY": KEY}
