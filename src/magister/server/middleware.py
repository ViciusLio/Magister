"""Pure ASGI middleware: host and origin checks, body limit, security headers, telemetry."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from typing import Any
from urllib.parse import urlsplit

from opentelemetry import trace

from .. import __version__
from .config import is_loopback

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

tracer = trace.get_tracer("magister.server", __version__)

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; font-src 'self'; manifest-src 'self'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)
BASE_HEADERS: list[tuple[bytes, bytes]] = [
    (b"content-security-policy", CSP.encode()),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"DENY"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"cross-origin-resource-policy", b"same-origin"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=(), usb=()"),
]


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key == name:
            return bytes(value).decode("latin-1")
    return None


_HOST = re.compile(r"^(?:\[(?P<v6>[0-9a-f:.]+)\]|(?P<name>[a-z0-9.-]+))(?::(?P<port>[0-9]{1,5}))?$")


def _host_name(host_header: str) -> str:
    """`example.org:8443` -> `example.org`; `[::1]:8000` -> `::1`. Anything else (user info,
    a non-numeric or out-of-range port, several colons) -> "" so it is refused."""
    match = _HOST.match(host_header.strip().lower())
    if match is None or (match["port"] is not None and not 0 < int(match["port"]) < 65536):
        return ""
    return match["v6"] or match["name"] or ""


class _Duplicate(Exception):
    pass


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        raise _Duplicate
    return dict(pairs)


def _has_duplicate_keys(body: bytes) -> bool:
    """True if the body is JSON with an object that repeats a key. Anything that is not JSON
    is left to the application (which answers with its own error)."""
    try:
        json.loads(body, object_pairs_hook=_no_duplicates)
    except _Duplicate:
        return True
    except (ValueError, RecursionError):
        return False
    return False


async def _send_error(send: Send, status: int, code: str, message: str) -> None:
    body = json.dumps({"error": {"code": code, "message": message}}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"cache-control", b"no-store"),
                *BASE_HEADERS,
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class SecurityMiddleware:
    """Checks every request before the app sees it and adds security headers to every answer.

    - Host must be a loopback name or the configured public origin (DNS rebinding).
    - State-changing requests must not come from another origin (Origin, Sec-Fetch-Site).
    - Bodies are read up to `max_body` bytes, chunked or not, then replayed to the app.
      `route_caps` gives a path its own cap instead (ADR 0026: the raw-bytes upload route);
      those bodies are not JSON, so they skip the duplicate-key check.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        public_origin: str | None,
        max_body: int,
        hsts: bool,
        route_caps: Mapping[str, int] | None = None,
    ) -> None:
        self.app = app
        self.route_caps = dict(route_caps or {})
        self.public_origin = public_origin
        self.public_host = urlsplit(public_origin).hostname if public_origin else None
        self.max_body = max_body
        self.headers = list(BASE_HEADERS)
        if hsts:
            self.headers.append((b"strict-transport-security", b"max-age=31536000"))

    def _host_allowed(self, host: str) -> bool:
        name = _host_name(host)
        return is_loopback(name) or (self.public_host is not None and name == self.public_host)

    def _own_origin(self, scope: Scope, host: str) -> str:
        if self.public_origin is not None and _host_name(host) == self.public_host:
            return self.public_origin
        return f"{scope.get('scheme', 'http')}://{host}".lower()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        host = _header(scope, b"host") or ""
        if not self._host_allowed(host):
            await _send_error(send, 400, "bad_host", "unexpected Host header")
            return
        method = scope.get("method", "GET")
        if method not in SAFE_METHODS:
            origin = _header(scope, b"origin")
            if origin is not None and origin.lower() != self._own_origin(scope, host):
                await _send_error(send, 403, "cross_origin", "cross-origin request refused")
                return
            site = _header(scope, b"sec-fetch-site")
            if site is not None and site not in ("same-origin", "none"):
                await _send_error(send, 403, "cross_origin", "cross-site request refused")
                return

        path = scope.get("path", "")
        raw_route = path in self.route_caps
        max_body = self.route_caps[path] if raw_route else self.max_body
        declared = _header(scope, b"content-length")
        if declared is not None:
            try:
                too_big = int(declared) > max_body
            except ValueError:
                await _send_error(send, 400, "bad_request", "invalid Content-Length")
                return
            if too_big:
                await _send_error(send, 413, "too_large", "request body too large")
                return
        chunks: list[bytes] = []
        size = 0
        more = True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > max_body:
                await _send_error(send, 413, "too_large", "request body too large")
                return
            chunks.append(chunk)
            more = bool(message.get("more_body", False))
        body = b"".join(chunks)
        if body and method not in SAFE_METHODS and not raw_route and _has_duplicate_keys(body):
            # {"confirm_live": false, "confirm_live": true} must not mean what the last key says
            await _send_error(send, 400, "invalid_request", "duplicate keys in a JSON object")
            return
        sent = False

        async def replay() -> Message:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        is_api = scope.get("path", "").startswith(("/api/", "/metrics", "/healthz"))

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() != b"server" and not (is_api and k.lower() == b"cache-control")
                ]
                headers.extend(self.headers)
                if is_api:
                    headers.append((b"cache-control", b"no-store"))
                message["headers"] = headers
            await send(message)

        await self.app(scope, replay, send_with_headers)


class TelemetryMiddleware:
    """One span per HTTP request: method, route template and status only. Never payloads,
    headers, tokens, query strings or principal ids."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = str(scope.get("method", "GET"))
        with tracer.start_as_current_span(
            f"HTTP {method}",
            kind=trace.SpanKind.SERVER,
            attributes={"http.request.method": method},
        ) as span:
            status = 500

            async def capture(message: Message) -> None:
                nonlocal status
                if message["type"] == "http.response.start":
                    status = int(message["status"])
                await send(message)

            try:
                await self.app(scope, receive, capture)
            finally:
                route = scope.get("route")
                template = getattr(route, "path", None)
                if isinstance(template, str):
                    span.set_attribute("http.route", template)
                    span.update_name(f"{method} {template}")
                span.set_attribute("http.response.status_code", status)
                if status >= 500:
                    span.set_status(trace.StatusCode.ERROR)
