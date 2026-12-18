"""A tiny local receiver for Magister observer hooks (ADR 0029), for demos and tests only.

It listens on 127.0.0.1, checks each notification's Standard Webhooks signature and timestamp,
drops repeats by `webhook-id`, and prints one line per notification. Standard library only.

    MAGISTER_HOOK_SECRET=whsec_... python deploy/hooks/receiver.py --port 8787

Use the same secret the server reads for the hook (see docs/hooks.md). Never expose this
receiver to a network: it is a demo, not a relay.
"""

from __future__ import annotations

import argparse
import base64
import collections
import contextlib
import hashlib
import hmac
import http.server
import json
import os
import sys
import time

TOLERANCE_S = 300  # notifications older or newer than five minutes are refused
MAX_BODY = 8192
MAX_SEEN = 10_000  # remembered delivery ids, oldest forgotten first
_seen: collections.OrderedDict[str, None] = collections.OrderedDict()


def remember(msg_id: str) -> bool:
    """True the first time a delivery id is seen (delivery is at least once)."""
    if msg_id in _seen:
        return False
    _seen[msg_id] = None
    while len(_seen) > MAX_SEEN:
        _seen.popitem(last=False)
    return True


def body_length(header: str | None) -> int | None:
    """The declared body length, or None when it is missing, negative or too large."""
    try:
        length = int(header) if header is not None else -1
    except ValueError:
        return None
    return length if 0 <= length <= MAX_BODY else None


def key_from(secret: str) -> bytes:
    if not secret.startswith("whsec_"):
        raise SystemExit("MAGISTER_HOOK_SECRET must be in the form whsec_<base64>")
    return base64.b64decode(secret[len("whsec_") :], validate=True)


def valid(key: bytes, msg_id: str, timestamp: str, body: bytes, header: str) -> bool:
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - ts) > TOLERANCE_S:
        return False
    digest = hmac.new(key, f"{msg_id}.{ts}.".encode() + body, hashlib.sha256).digest()
    expected = "v1," + base64.b64encode(digest).decode()
    return any(hmac.compare_digest(expected, part) for part in header.split())


def describe(p: dict[str, object]) -> str:
    if "text" in p:  # the Slack-compatible format
        return str(p["text"])
    parts = [str(p.get("event")), f"run={p.get('run_id')}", f"line={p.get('line')}"]
    if p.get("gate"):
        parts.append(f"gate={p.get('gate')}")
    if p.get("status"):
        parts.append(f"status={p.get('status')}")
    if p.get("renotify"):
        parts.append("(again, after a restart)")
    if p.get("url"):
        parts.append(f"open {p.get('url')}")
    return "  ".join(parts)


def make_handler(key: bytes) -> type[http.server.BaseHTTPRequestHandler]:
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = body_length(self.headers.get("Content-Length"))
            if length is None:
                print("REFUSED: missing, negative or too large Content-Length", flush=True)
                self.send_response(411)
                self.end_headers()
                return
            body = self.rfile.read(length)
            msg_id = self.headers.get("webhook-id", "")
            if not valid(
                key,
                msg_id,
                self.headers.get("webhook-timestamp", ""),
                body,
                self.headers.get("webhook-signature", ""),
            ):
                print("REFUSED: bad signature or stale timestamp", flush=True)
                self.send_response(401)
                self.end_headers()
                return
            if remember(msg_id):  # delivery is at least once: drop repeats
                try:
                    print(describe(json.loads(body)), flush=True)
                except ValueError:
                    print("REFUSED: not JSON", flush=True)
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args(argv)
    secret = os.environ.get("MAGISTER_HOOK_SECRET", "")
    key = key_from(secret)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(key))
    print(f"listening on http://127.0.0.1:{args.port}/hook (Ctrl+C to stop)", flush=True)
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
